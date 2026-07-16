"""Capture Ozon write templates safely and replay them inside the browser."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import SplitResult, urlsplit


class UnexpectedWriteRequest(RuntimeError):
    """A browser request falls outside the verified seller write boundary."""


class ResponseContractMismatch(RuntimeError):
    """Ozon did not acknowledge a replayed request as expected."""


class SubmissionOutcomeUnknown(RuntimeError):
    """The browser lost the response after final submission began."""


@dataclass(frozen=True)
class CapturedBrowserRequest:
    path: str
    method: str
    headers: dict[str, str]
    payload: dict[str, object]

    def with_payload(self, payload: dict[str, object]) -> "CapturedBrowserRequest":
        return replace(self, payload=payload)


@dataclass(frozen=True)
class BrowserResponse:
    ok: bool
    status: int
    body: object

    @classmethod
    def from_mapping(cls, value: object) -> "BrowserResponse":
        if not isinstance(value, dict):
            raise ResponseContractMismatch("browser response is not an object")
        ok = value.get("ok")
        status = value.get("status")
        if not isinstance(ok, bool) or not isinstance(status, int):
            raise ResponseContractMismatch("browser response metadata is invalid")
        return cls(ok=ok, status=status, body=value.get("body"))


@dataclass(frozen=True)
class ReplayResult:
    update_ack: bool
    complete_ack: bool


@dataclass
class CapturedTemplates:
    requests: list[CapturedBrowserRequest] = field(default_factory=list)
    error: UnexpectedWriteRequest | None = None

    @property
    def paths(self) -> tuple[str, ...]:
        return tuple(request.path for request in self.requests)

    def one(self, path: str) -> CapturedBrowserRequest:
        matches = [request for request in self.requests if request.path == path]
        if len(matches) != 1:
            raise UnexpectedWriteRequest(
                f"expected one captured {path} request, found {len(matches)}"
            )
        return matches[0]

    def optional(self, path: str) -> CapturedBrowserRequest | None:
        matches = [request for request in self.requests if request.path == path]
        if len(matches) > 1:
            raise UnexpectedWriteRequest(
                f"expected at most one captured {path} request, found {len(matches)}"
            )
        return matches[0] if matches else None


class BrowserRequestTransport:
    """Keep page-generated writes blocked until their contracts are verified."""

    DRAFT_PATH = "/api/draft_storage/update"
    UPDATE_PATH = "/api/v1/item/update"
    COMPLETE_PATH = "/api/draft_storage/complete"
    ALLOWED_PATHS = (DRAFT_PATH, UPDATE_PATH, COMPLETE_PATH)
    _ROUTE_PATTERN = "**/*"
    _MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
    _SAFE_HEADERS = {
        "content-type",
        "x-o3-company-id",
        "x-o3-language",
        "x-o3-app-name",
    }

    def __init__(
        self,
        page: Any,
        *,
        expected_origin: str = "https://seller.ozon.ru",
    ) -> None:
        self._page = page
        self._expected_origin = expected_origin.rstrip("/")

    @asynccontextmanager
    async def capture_templates(
        self, *, item_id: str
    ) -> AsyncIterator[CapturedTemplates]:
        captured = CapturedTemplates()

        async def handler(route: Any, request: Any) -> None:
            method = str(request.method).upper()
            if method not in self._MUTATING_METHODS:
                await route.continue_()
                return
            request_url = str(request.url)
            parsed_url = urlsplit(request_url)
            origin = self._origin(parsed_url)
            path = parsed_url.path
            if (
                origin != self._expected_origin
                or method != "POST"
                or path not in self.ALLOWED_PATHS
            ):
                captured.error = UnexpectedWriteRequest(
                    f"unapproved seller write request: {method} {origin}{path}"
                )
                await route.fulfill(status=409, json={"error": "blocked"})
                return
            try:
                payload = request.post_data_json
            except Exception:
                payload = None
            if not isinstance(payload, dict):
                captured.error = UnexpectedWriteRequest(
                    f"captured {path} payload is not a JSON object"
                )
                await route.fulfill(status=409, json={"error": "blocked"})
                return
            captured.requests.append(
                CapturedBrowserRequest(
                    path=path,
                    method=method,
                    headers=self._safe_headers(dict(request.headers)),
                    payload=payload,
                )
            )
            acknowledgement: object = (
                [{"item_id": item_id}] if path == self.UPDATE_PATH else {}
            )
            await route.fulfill(status=200, json=acknowledgement)

        await self._page.route(self._ROUTE_PATTERN, handler)
        try:
            try:
                yield captured
            except Exception as error:
                if captured.error is not None:
                    raise captured.error from error
                raise
        finally:
            await self._page.unroute(self._ROUTE_PATTERN, handler)
        if captured.error is not None:
            raise captured.error

    def validate_for_replay(
        self,
        *requests: CapturedBrowserRequest,
        company_id: str,
    ) -> None:
        for request in requests:
            if request.path not in self.ALLOWED_PATHS:
                raise UnexpectedWriteRequest(
                    f"captured path is not approved: {request.path}"
                )
            self._validate_request(request, request.path, company_id)

    async def replay_draft(
        self,
        request: CapturedBrowserRequest,
        *,
        company_id: str,
    ) -> BrowserResponse:
        self._validate_request(request, self.DRAFT_PATH, company_id)
        response = await self._fetch(request)
        if not response.ok:
            raise ResponseContractMismatch(
                f"draft update was rejected with status {response.status}"
            )
        return response

    async def replay_final(
        self,
        update_request: CapturedBrowserRequest,
        complete_request: CapturedBrowserRequest,
        *,
        item_id: str,
        company_id: str,
    ) -> ReplayResult:
        self._validate_request(update_request, self.UPDATE_PATH, company_id)
        self._validate_request(complete_request, self.COMPLETE_PATH, company_id)
        try:
            update_response = await self._fetch(update_request)
        except Exception as error:
            raise SubmissionOutcomeUnknown(
                "item update response was not observed"
            ) from error
        if not update_response.ok or not self._contains_item_id(
            update_response.body, item_id
        ):
            raise ResponseContractMismatch("item id acknowledgement is invalid")
        try:
            complete_response = await self._fetch(complete_request)
        except Exception as error:
            raise SubmissionOutcomeUnknown(
                "draft completion response was not observed"
            ) from error
        if not complete_response.ok or complete_response.body != {}:
            raise ResponseContractMismatch("complete acknowledgement is invalid")
        return ReplayResult(update_ack=True, complete_ack=True)

    def _validate_request(
        self,
        request: CapturedBrowserRequest,
        expected_path: str,
        company_id: str,
    ) -> None:
        page_url = urlsplit(str(self._page.url))
        origin = self._origin(page_url)
        if origin != self._expected_origin:
            raise UnexpectedWriteRequest(f"unexpected browser origin: {origin}")
        if request.method != "POST" or request.path != expected_path:
            raise UnexpectedWriteRequest("captured method or path is not approved")
        if request.headers.get("x-o3-company-id") != company_id:
            raise UnexpectedWriteRequest("captured company id does not match target")
        if request.headers != self._safe_headers(request.headers):
            raise UnexpectedWriteRequest("captured request contains forbidden headers")

    async def _fetch(self, request: CapturedBrowserRequest) -> BrowserResponse:
        result = await self._page.evaluate(
            """async ({path, method, headers, payload}) => {
              const response = await fetch(path, {
                method,
                credentials: 'same-origin',
                headers,
                body: JSON.stringify(payload),
              });
              const text = await response.text();
              let body = null;
              try { body = text ? JSON.parse(text) : null; } catch (_) {}
              return {ok: response.ok, status: response.status, body};
            }""",
            {
                "path": request.path,
                "method": request.method,
                "headers": request.headers,
                "payload": request.payload,
            },
        )
        return BrowserResponse.from_mapping(result)

    @classmethod
    def _safe_headers(cls, headers: dict[str, str]) -> dict[str, str]:
        return {
            key.lower(): value
            for key, value in headers.items()
            if key.lower() in cls._SAFE_HEADERS
        }

    @staticmethod
    def _origin(parsed_url: SplitResult) -> str:
        hostname = parsed_url.hostname or ""
        if ":" in hostname:
            hostname = f"[{hostname}]"
        port = f":{parsed_url.port}" if parsed_url.port is not None else ""
        return f"{parsed_url.scheme}://{hostname}{port}"

    @classmethod
    def _contains_item_id(cls, payload: object, item_id: str) -> bool:
        if isinstance(payload, dict):
            return payload.get("item_id") == item_id or any(
                cls._contains_item_id(value, item_id) for value in payload.values()
            )
        if isinstance(payload, list):
            return any(cls._contains_item_id(value, item_id) for value in payload)
        return False

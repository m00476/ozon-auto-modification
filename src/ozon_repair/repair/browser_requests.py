"""Capture Ozon write templates safely and replay them inside the browser."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import SplitResult, urlsplit

from ozon_repair.repair.contract_evidence import (
    ContractEvidenceError,
    summarize_payload_structure,
)
from ozon_repair.submissions.errors import SubmissionRejected


class UnexpectedWriteRequest(ContractEvidenceError):
    """A browser request falls outside the verified seller write boundary."""


class CaptureDrainTimeout(UnexpectedWriteRequest):
    """Mutating browser activity did not become quiet before the safety limit."""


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
                f"expected one captured {path} request, found {len(matches)}",
                reason_code="capture_count_mismatch",
                evidence={
                    "path": path,
                    "expected_count": 1,
                    "observed_count": len(matches),
                },
            )
        return matches[0]

    def optional(self, path: str) -> CapturedBrowserRequest | None:
        matches = [request for request in self.requests if request.path == path]
        if len(matches) > 1:
            raise UnexpectedWriteRequest(
                f"expected at most one captured {path} request, found {len(matches)}",
                reason_code="capture_count_mismatch",
                evidence={
                    "path": path,
                    "expected_count": 1,
                    "observed_count": len(matches),
                },
            )
        return matches[0] if matches else None


@dataclass
class _CaptureActivity:
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    in_flight: int = 0
    generation: int = 0
    last_activity: float = 0.0

    def body_exited(self, now: float) -> None:
        self._touch(now)

    def request_started(self, now: float) -> None:
        self.in_flight += 1
        self._touch(now)

    def request_finished(self, now: float) -> None:
        self.in_flight -= 1
        self._touch(now)

    def _touch(self, now: float) -> None:
        self.generation += 1
        self.last_activity = now
        self.changed.set()


@dataclass
class _ActiveCapture:
    item_id: str
    templates: CapturedTemplates
    activity: _CaptureActivity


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
        capture_quiet_interval: float = 0.5,
        capture_drain_timeout: float = 5.0,
        api_request: Any | None = None,
    ) -> None:
        if capture_quiet_interval < 0:
            raise ValueError("capture quiet interval cannot be negative")
        if capture_drain_timeout <= 0:
            raise ValueError("capture drain timeout must be positive")
        self._page = page
        self._expected_origin = expected_origin.rstrip("/")
        self._capture_quiet_interval = capture_quiet_interval
        self._capture_drain_timeout = capture_drain_timeout
        self._api_request = api_request if api_request is not None else page.request
        self._guard_installed = False
        self._active_capture: _ActiveCapture | None = None

    @asynccontextmanager
    async def capture_templates(
        self, *, item_id: str
    ) -> AsyncIterator[CapturedTemplates]:
        captured = CapturedTemplates()
        loop = asyncio.get_running_loop()
        activity = _CaptureActivity(last_activity=loop.time())
        active = _ActiveCapture(
            item_id=item_id,
            templates=captured,
            activity=activity,
        )
        await self._ensure_guard()
        if self._active_capture is not None:
            raise UnexpectedWriteRequest("a template capture is already active")
        self._active_capture = active
        body_error: Exception | None = None
        try:
            try:
                yield captured
            except asyncio.CancelledError:
                raise
            except Exception as error:
                body_error = error

            activity.body_exited(loop.time())
            try:
                await self._drain_capture(activity, captured)
            except asyncio.CancelledError:
                raise
            except CaptureDrainTimeout as error:
                if captured.error is not None:
                    raise captured.error from (body_error or error)
                if body_error is not None:
                    raise error from body_error
                raise
            if captured.error is not None:
                if body_error is not None:
                    raise captured.error from body_error
                raise captured.error
            if body_error is not None:
                raise body_error
        finally:
            self._active_capture = None

    async def _ensure_guard(self) -> None:
        if self._guard_installed:
            return
        await self._page.route(self._ROUTE_PATTERN, self._handle_route)
        self._guard_installed = True

    async def _handle_route(self, route: Any, request: Any) -> None:
        method = str(request.method).upper()
        if method not in self._MUTATING_METHODS:
            await route.continue_()
            return
        active = self._active_capture
        if active is None:
            await route.fulfill(status=409, json={"error": "blocked"})
            return

        loop = asyncio.get_running_loop()
        active.activity.request_started(loop.time())
        try:
            request_url = str(request.url)
            parsed_url = urlsplit(request_url)
            origin = self._origin(parsed_url)
            path = parsed_url.path
            if (
                origin != self._expected_origin
                or method != "POST"
                or path not in self.ALLOWED_PATHS
            ):
                active.templates.error = UnexpectedWriteRequest(
                    f"unapproved seller write request: {method} {origin}{path}",
                    reason_code="unexpected_write",
                    evidence={"method": method, "path": path},
                )
                await route.fulfill(status=409, json={"error": "blocked"})
                return
            try:
                payload = request.post_data_json
            except Exception:
                payload = None
            if not isinstance(payload, dict):
                active.templates.error = UnexpectedWriteRequest(
                    f"captured {path} payload is not a JSON object",
                    reason_code="payload_not_object",
                    evidence={
                        "method": method,
                        "path": path,
                        "payload_kind": summarize_payload_structure(payload).kind,
                    },
                )
                await route.fulfill(status=409, json={"error": "blocked"})
                return
            active.templates.requests.append(
                CapturedBrowserRequest(
                    path=path,
                    method=method,
                    headers=self._safe_headers(dict(request.headers)),
                    payload=payload,
                )
            )
            acknowledgement: object = (
                [{"item_id": active.item_id}] if path == self.UPDATE_PATH else {}
            )
            await route.fulfill(status=200, json=acknowledgement)
        finally:
            active.activity.request_finished(loop.time())

    async def _drain_capture(
        self,
        activity: _CaptureActivity,
        captured: CapturedTemplates,
    ) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._capture_drain_timeout
        while True:
            now = loop.time()
            generation = activity.generation
            quiet_remaining = self._capture_quiet_interval - (
                now - activity.last_activity
            )
            if activity.in_flight == 0 and quiet_remaining <= 0:
                return
            remaining = deadline - now
            if remaining <= 0:
                raise CaptureDrainTimeout(
                    "mutating browser requests did not drain before timeout",
                    reason_code="capture_drain_timeout",
                    evidence={
                        "in_flight": activity.in_flight,
                        "observed_count": len(captured.requests),
                    },
                )
            wait_timeout = remaining
            if activity.in_flight == 0:
                wait_timeout = min(wait_timeout, quiet_remaining)
            activity.changed.clear()
            try:
                await asyncio.wait_for(activity.changed.wait(), wait_timeout)
            except TimeoutError:
                now = loop.time()
                if (
                    activity.in_flight == 0
                    and activity.generation == generation
                    and now - activity.last_activity
                    >= self._capture_quiet_interval
                ):
                    return
                if now >= deadline:
                    raise CaptureDrainTimeout(
                        "mutating browser requests did not drain before timeout",
                        reason_code="capture_drain_timeout",
                        evidence={
                            "in_flight": activity.in_flight,
                            "observed_count": len(captured.requests),
                        },
                    ) from None

    def validate_for_replay(
        self,
        *requests: CapturedBrowserRequest,
        company_id: str,
    ) -> None:
        for request in requests:
            if request.path not in self.ALLOWED_PATHS:
                raise UnexpectedWriteRequest(
                    f"captured path is not approved: {request.path}",
                    reason_code="replay_validation_mismatch",
                    evidence={
                        "check": "path_allowlist",
                        "method": request.method,
                        "path": urlsplit(request.path).path,
                    },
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
            raise SubmissionRejected(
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
        if not update_response.ok:
            raise SubmissionRejected(
                f"item update was rejected with status {update_response.status}"
            )
        if not self._contains_item_id(update_response.body, item_id):
            raise ResponseContractMismatch("item id acknowledgement is invalid")
        try:
            complete_response = await self._fetch(complete_request)
        except Exception as error:
            raise SubmissionOutcomeUnknown(
                "draft completion response was not observed"
            ) from error
        if not complete_response.ok:
            raise SubmissionRejected(
                f"draft completion was rejected with status {complete_response.status}"
            )
        if complete_response.body != {}:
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
            raise UnexpectedWriteRequest(
                f"unexpected browser origin: {origin}",
                reason_code="replay_validation_mismatch",
                evidence={
                    "check": "browser_origin",
                    "method": request.method,
                    "path": urlsplit(request.path).path,
                },
            )
        if request.method != "POST" or request.path != expected_path:
            raise UnexpectedWriteRequest(
                "captured method or path is not approved",
                reason_code="replay_validation_mismatch",
                evidence={
                    "check": "method_path",
                    "method": request.method,
                    "path": urlsplit(request.path).path,
                },
            )
        if request.headers.get("x-o3-company-id") != company_id:
            raise UnexpectedWriteRequest(
                "captured company id does not match target",
                reason_code="replay_validation_mismatch",
                evidence={
                    "check": "company_id",
                    "method": request.method,
                    "path": urlsplit(request.path).path,
                },
            )
        if request.headers != self._safe_headers(request.headers):
            raise UnexpectedWriteRequest(
                "captured request contains forbidden headers",
                reason_code="replay_validation_mismatch",
                evidence={
                    "check": "headers",
                    "method": request.method,
                    "path": urlsplit(request.path).path,
                },
            )

    async def _fetch(self, request: CapturedBrowserRequest) -> BrowserResponse:
        response = await self._api_request.fetch(
            f"{self._expected_origin}{request.path}",
            method=request.method,
            headers=self._safe_headers(request.headers),
            data=request.payload,
            fail_on_status_code=False,
            max_redirects=0,
            max_retries=0,
        )
        result: BrowserResponse | None = None
        primary_error: BaseException | None = None
        try:
            text = await response.text()
            try:
                body = json.loads(text) if text else None
            except (json.JSONDecodeError, TypeError):
                body = None
            ok = response.ok
            status = response.status
            if not isinstance(ok, bool) or not isinstance(status, int):
                raise ResponseContractMismatch("browser response metadata is invalid")
            result = BrowserResponse(ok=ok, status=status, body=body)
        except BaseException as error:
            primary_error = error

        dispose_task = asyncio.create_task(response.dispose())
        pending_cancellation: asyncio.CancelledError | None = None
        while not dispose_task.done():
            try:
                await asyncio.shield(dispose_task)
            except asyncio.CancelledError as error:
                if not dispose_task.cancelled() and pending_cancellation is None:
                    pending_cancellation = error
            except BaseException:
                break

        dispose_error: BaseException | None = None
        try:
            dispose_task.result()
        except BaseException as error:
            dispose_error = error

        error_to_raise = primary_error or pending_cancellation
        if error_to_raise is not None:
            if dispose_error is not None:
                error_to_raise.add_note(
                    f"response disposal failed: {dispose_error!r}"
                )
            raise error_to_raise
        if dispose_error is not None:
            raise dispose_error
        if result is None:
            raise AssertionError("response body completed without a result")
        return result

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

"""Capture Ozon write templates safely and replay them inside the browser."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import SplitResult, urlsplit


class UnexpectedWriteRequest(RuntimeError):
    """A browser request falls outside the verified seller write boundary."""


class CaptureDrainTimeout(UnexpectedWriteRequest):
    """Mutating browser activity did not become quiet before the safety limit."""


class CaptureTeardownError(UnexpectedWriteRequest):
    """The capture route could not be removed through the normal safe path."""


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
    ) -> None:
        if capture_quiet_interval < 0:
            raise ValueError("capture quiet interval cannot be negative")
        if capture_drain_timeout <= 0:
            raise ValueError("capture drain timeout must be positive")
        self._page = page
        self._expected_origin = expected_origin.rstrip("/")
        self._capture_quiet_interval = capture_quiet_interval
        self._capture_drain_timeout = capture_drain_timeout

    @asynccontextmanager
    async def capture_templates(
        self, *, item_id: str
    ) -> AsyncIterator[CapturedTemplates]:
        captured = CapturedTemplates()
        loop = asyncio.get_running_loop()
        activity = _CaptureActivity(last_activity=loop.time())

        async def handler(route: Any, request: Any) -> None:
            method = str(request.method).upper()
            if method not in self._MUTATING_METHODS:
                await route.continue_()
                return
            activity.request_started(loop.time())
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
            finally:
                activity.request_finished(loop.time())

        await self._page.route(self._ROUTE_PATTERN, handler)
        body_error: Exception | None = None
        try:
            yield captured
        except asyncio.CancelledError:
            await self._retire_page()
            raise
        except Exception as error:
            body_error = error
        except BaseException:
            await self._retire_page()
            raise

        activity.body_exited(loop.time())
        try:
            await self._drain_capture(activity)
        except asyncio.CancelledError:
            await self._retire_page()
            raise
        except CaptureDrainTimeout as error:
            await self._retire_page()
            if captured.error is not None:
                raise captured.error from (body_error or error)
            if body_error is not None:
                raise error from body_error
            raise

        teardown_error: CaptureTeardownError | None = None
        try:
            await self._page.unroute(self._ROUTE_PATTERN, handler)
        except asyncio.CancelledError as cancellation:
            await self._await_unroute_cleanup(
                handler,
                cancellation=cancellation,
            )
            raise AssertionError("cancelled cleanup returned unexpectedly")
        except Exception as error:
            recovery_error = await self._await_unroute_cleanup(handler)
            message = "capture route teardown failed"
            cause = error
            if recovery_error is not None:
                message = "capture route teardown failed and guard was not restored"
                cause = recovery_error
            teardown_error = CaptureTeardownError(message)
            teardown_error.__cause__ = cause
        if captured.error is not None:
            if teardown_error is not None:
                raise captured.error from teardown_error
            if body_error is not None:
                raise captured.error from body_error
            raise captured.error
        if teardown_error is not None:
            raise teardown_error
        if body_error is not None:
            raise body_error

    async def _drain_capture(self, activity: _CaptureActivity) -> None:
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
                    "mutating browser requests did not drain before timeout"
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
                        "mutating browser requests did not drain before timeout"
                    ) from None

    async def _retire_page(self) -> None:
        try:
            await asyncio.shield(self._page.close())
        except Exception:
            pass

    async def _await_unroute_cleanup(
        self,
        handler: Any,
        *,
        cancellation: asyncio.CancelledError | None = None,
    ) -> Exception | None:
        cleanup_task = asyncio.create_task(
            self._restore_guard_or_retire(handler)
        )
        pending_cancellation = cancellation
        cleanup_error: Exception | None = None
        while True:
            try:
                cleanup_error = await asyncio.shield(cleanup_task)
                break
            except asyncio.CancelledError as error:
                if cleanup_task.done():
                    try:
                        cleanup_error = cleanup_task.result()
                    except asyncio.CancelledError as cleanup_cancellation:
                        if pending_cancellation is None:
                            pending_cancellation = cleanup_cancellation
                    except Exception as cleanup_failure:
                        cleanup_error = cleanup_failure
                    break
                if pending_cancellation is None:
                    pending_cancellation = error
            except Exception as error:
                cleanup_error = error
                break
        if pending_cancellation is not None:
            raise pending_cancellation
        return cleanup_error

    async def _restore_guard_or_retire(self, handler: Any) -> Exception | None:
        guard_restored = False
        last_error: Exception | None = None
        try:
            await self._page.route(self._ROUTE_PATTERN, handler)
            guard_restored = True
        except Exception as error:
            last_error = error

        try:
            await self._page.close()
            return None
        except Exception as error:
            last_error = error

        if guard_restored:
            return None

        try:
            context = self._page.context
        except Exception as error:
            last_error = error
            context = None
        if context is not None:
            try:
                await context.close()
                return None
            except Exception as error:
                last_error = error
            try:
                browser = context.browser
            except Exception as error:
                last_error = error
                browser = None
            if browser is not None:
                try:
                    await browser.close()
                    return None
                except Exception as error:
                    last_error = error
        return last_error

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

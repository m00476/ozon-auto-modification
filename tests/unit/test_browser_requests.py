import asyncio
from dataclasses import dataclass
from typing import Any

import pytest

from ozon_repair.repair.browser_requests import (
    BrowserRequestTransport,
    CapturedBrowserRequest,
    CaptureDrainTimeout,
    CapturedTemplates,
    CaptureTeardownError,
    ResponseContractMismatch,
    UnexpectedWriteRequest,
)


@dataclass
class FakeRequest:
    url: str
    method: str
    headers: dict[str, str]
    post_data_json: object


class FakeRoute:
    def __init__(
        self,
        request: FakeRequest,
        *,
        fulfill_started: asyncio.Event | None = None,
        allow_fulfill: asyncio.Event | None = None,
    ) -> None:
        self.request = request
        self.fulfilled: dict[str, object] | None = None
        self.continued = False
        self._fulfill_started = fulfill_started
        self._allow_fulfill = allow_fulfill

    async def fulfill(self, **kwargs: object) -> None:
        if self._fulfill_started is not None:
            self._fulfill_started.set()
        if self._allow_fulfill is not None:
            await self._allow_fulfill.wait()
        self.fulfilled = dict(kwargs)

    async def continue_(self) -> None:
        self.continued = True


class FakeBrowser:
    def __init__(self) -> None:
        self.close_calls = 0
        self.closed = False
        self.close_error: Exception | None = None

    async def close(self) -> None:
        self.close_calls += 1
        if self.close_error is not None:
            raise self.close_error
        self.closed = True


class FakeContext:
    def __init__(self) -> None:
        self.browser = FakeBrowser()
        self.close_calls = 0
        self.closed = False
        self.close_error: Exception | None = None

    async def close(self) -> None:
        self.close_calls += 1
        if self.close_error is not None:
            raise self.close_error
        self.closed = True


class FakePage:
    def __init__(self) -> None:
        self.url = "https://seller.ozon.ru/app/products/5481494754/edit/general-info"
        self.context = FakeContext()
        self.routes: list[tuple[str, Any]] = []
        self.removed_routes: list[tuple[str, Any]] = []
        self.remote_write_calls: list[str] = []
        self.fulfilled_paths: list[str] = []
        self.block_fulfill = False
        self.fulfill_started = asyncio.Event()
        self.allow_fulfill = asyncio.Event()
        self.close_calls = 0
        self.closed = False
        self.close_error: Exception | None = None
        self.unroute_error_after_remove: Exception | None = None
        self.block_unroute_after_remove = False
        self.unroute_removed = asyncio.Event()
        self.allow_unroute = asyncio.Event()
        self.route_calls = 0
        self.route_error_on_call: int | None = None
        self.block_route_on_call: int | None = None
        self.route_recovery_started = asyncio.Event()
        self.allow_route_recovery = asyncio.Event()
        self.route_recovery_finished = asyncio.Event()
        self.fetch_calls: list[dict[str, object]] = []
        self.fetch_responses: dict[str, dict[str, object]] = {
            "/api/draft_storage/update": {"ok": True, "status": 200, "body": {}},
            "/api/v1/item/update": {
                "ok": True,
                "status": 200,
                "body": [{"item_id": "5481494754"}],
            },
            "/api/draft_storage/complete": {
                "ok": True,
                "status": 200,
                "body": {},
            },
        }

    async def route(self, pattern: str, handler: Any) -> None:
        self.route_calls += 1
        current_call = self.route_calls
        if self.block_route_on_call == current_call:
            self.route_recovery_started.set()
            try:
                await self.allow_route_recovery.wait()
            finally:
                self.route_recovery_finished.set()
        if self.route_error_on_call == current_call:
            raise RuntimeError("route recovery failed")
        self.routes.append((pattern, handler))

    async def unroute(self, pattern: str, handler: Any) -> None:
        self.removed_routes.append((pattern, handler))
        self.routes.remove((pattern, handler))
        self.unroute_removed.set()
        if self.block_unroute_after_remove:
            await self.allow_unroute.wait()
        if self.unroute_error_after_remove is not None:
            raise self.unroute_error_after_remove

    async def close(self) -> None:
        self.close_calls += 1
        if self.close_error is not None:
            raise self.close_error
        self.closed = True

    async def emit_request(
        self,
        method: str,
        path: str,
        payload: object,
        *,
        headers: dict[str, str] | None = None,
    ) -> FakeRoute:
        request = FakeRequest(
            url=path if "://" in path else f"https://seller.ozon.ru{path}",
            method=method,
            headers=headers
            or {
                "content-type": "application/json",
                "x-o3-company-id": "3510821",
                "cookie": "must-not-be-captured",
            },
            post_data_json=payload,
        )
        route = FakeRoute(
            request,
            fulfill_started=self.fulfill_started if self.block_fulfill else None,
            allow_fulfill=self.allow_fulfill if self.block_fulfill else None,
        )
        if self.closed or self.context.closed or self.context.browser.closed:
            return route
        if self.routes:
            await self.routes[-1][1](route, request)
            if route.fulfilled is not None:
                self.fulfilled_paths.append(path)
        else:
            self.remote_write_calls.append(path)
        return route

    async def emit_post(
        self,
        path: str,
        payload: object,
        *,
        headers: dict[str, str] | None = None,
    ) -> FakeRoute:
        return await self.emit_request("POST", path, payload, headers=headers)

    async def evaluate(self, expression: str, arg: object) -> object:
        assert "credentials: 'same-origin'" in expression
        assert isinstance(arg, dict)
        self.fetch_calls.append(arg)
        return self.fetch_responses[str(arg["path"])]


def request(path: str, payload: dict[str, object]) -> CapturedBrowserRequest:
    return CapturedBrowserRequest(
        path=path,
        method="POST",
        headers={
            "content-type": "application/json",
            "x-o3-company-id": "3510821",
        },
        payload=payload,
    )


def test_captured_templates_optional_accepts_zero_or_one_and_rejects_duplicates(
) -> None:
    empty = CapturedTemplates()
    assert empty.optional(BrowserRequestTransport.DRAFT_PATH) is None
    draft = request(BrowserRequestTransport.DRAFT_PATH, {"name": "Original"})
    one = CapturedTemplates([draft])
    assert one.optional(BrowserRequestTransport.DRAFT_PATH) is draft
    with pytest.raises(UnexpectedWriteRequest, match="at most one"):
        CapturedTemplates([draft, draft]).optional(
            BrowserRequestTransport.DRAFT_PATH
        )


@pytest.mark.asyncio
async def test_capture_fulfills_page_write_without_network() -> None:
    page = FakePage()
    transport = BrowserRequestTransport(page)

    async with transport.capture_templates(item_id="5481494754") as captured:
        await page.emit_post(
            "/api/draft_storage/update",
            {"data": {"values": '{"name":"Пеналы"}'}},
        )

    assert captured.paths == ("/api/draft_storage/update",)
    assert page.remote_write_calls == []
    assert page.fulfilled_paths == ["/api/draft_storage/update"]
    assert page.routes == []
    assert captured.requests[0].headers == {
        "content-type": "application/json",
        "x-o3-company-id": "3510821",
    }


@pytest.mark.asyncio
async def test_capture_rejects_unknown_seller_write() -> None:
    page = FakePage()
    transport = BrowserRequestTransport(page)

    with pytest.raises(UnexpectedWriteRequest, match="unknown/write"):
        async with transport.capture_templates(item_id="5481494754"):
            await page.emit_post("/api/unknown/write", {"x": 1})

    assert page.remote_write_calls == []
    assert page.routes == []


@pytest.mark.asyncio
async def test_capture_blocks_same_origin_write_outside_api_routes() -> None:
    page = FakePage()
    transport = BrowserRequestTransport(page)

    with pytest.raises(UnexpectedWriteRequest, match="/graphql"):
        async with transport.capture_templates(item_id="5481494754"):
            route = await page.emit_post("/graphql", {"query": "mutation"})

    assert route.fulfilled == {"status": 409, "json": {"error": "blocked"}}
    assert route.continued is False
    assert page.remote_write_calls == []
    assert page.removed_routes[-1][0] == "**/*"


@pytest.mark.asyncio
async def test_capture_blocks_cross_origin_allowed_path() -> None:
    page = FakePage()
    transport = BrowserRequestTransport(page)

    with pytest.raises(UnexpectedWriteRequest, match="evil.example"):
        async with transport.capture_templates(
            item_id="5481494754"
        ) as captured:
            route = await page.emit_post(
                "https://evil.example/api/v1/item/update",
                {"name": "Original"},
            )

    assert captured.requests == []
    assert route.fulfilled == {"status": 409, "json": {"error": "blocked"}}
    assert route.continued is False
    assert page.remote_write_calls == []
    assert page.fetch_calls == []


@pytest.mark.asyncio
async def test_capture_redacts_rejected_request_diagnostics() -> None:
    page = FakePage()
    transport = BrowserRequestTransport(page)

    with pytest.raises(UnexpectedWriteRequest) as caught:
        async with transport.capture_templates(item_id="5481494754"):
            route = await page.emit_post(
                "https://secret-user:secret-password@evil.example:8443"
                "/api/v1/item/update?token=must-not-leak#secret-fragment",
                {"name": "Original"},
            )

    message = str(caught.value)
    assert "POST" in message
    assert "https://evil.example:8443" in message
    assert BrowserRequestTransport.UPDATE_PATH in message
    assert "must-not-leak" not in message
    assert "token=" not in message
    assert "secret-user" not in message
    assert "secret-password" not in message
    assert "secret-fragment" not in message
    assert "?" not in message
    assert "#" not in message
    assert route.fulfilled == {"status": 409, "json": {"error": "blocked"}}
    assert route.continued is False
    assert page.remote_write_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
async def test_capture_blocks_unapproved_mutating_methods_without_network(
    method: str,
) -> None:
    page = FakePage()
    transport = BrowserRequestTransport(page)

    with pytest.raises(UnexpectedWriteRequest, match=method):
        async with transport.capture_templates(item_id="5481494754"):
            route = await page.emit_request(
                method,
                BrowserRequestTransport.UPDATE_PATH,
                {"name": "Original"},
            )

    assert route.fulfilled == {"status": 409, "json": {"error": "blocked"}}
    assert route.continued is False
    assert page.remote_write_calls == []


@pytest.mark.asyncio
async def test_capture_continues_non_mutating_requests() -> None:
    page = FakePage()
    transport = BrowserRequestTransport(page)

    async with transport.capture_templates(item_id="5481494754") as captured:
        route = await page.emit_request("GET", "/graphql", {})

    assert captured.requests == []
    assert route.fulfilled is None
    assert route.continued is True


@pytest.mark.asyncio
async def test_capture_error_takes_precedence_over_body_exception() -> None:
    page = FakePage()
    transport = BrowserRequestTransport(page)

    with pytest.raises(UnexpectedWriteRequest, match="PATCH") as caught:
        async with transport.capture_templates(item_id="5481494754"):
            route = await page.emit_request(
                "PATCH",
                "/api/unknown/write",
                {"x": 1},
            )
            raise RuntimeError("surrounding click/wait failed")

    assert isinstance(caught.value.__cause__, RuntimeError)
    assert page.routes == []
    assert route.continued is False


@pytest.mark.asyncio
async def test_capture_removes_route_when_action_raises() -> None:
    page = FakePage()
    transport = BrowserRequestTransport(page)

    with pytest.raises(RuntimeError, match="action failed"):
        async with transport.capture_templates(item_id="5481494754"):
            raise RuntimeError("action failed")

    assert page.routes == []
    assert len(page.removed_routes) == 1


@pytest.mark.asyncio
async def test_capture_waits_for_in_flight_mutating_handler_before_unroute() -> None:
    page = FakePage()
    page.block_fulfill = True
    transport = BrowserRequestTransport(
        page,
        capture_quiet_interval=0.01,
        capture_drain_timeout=0.5,
    )
    write_tasks: list[asyncio.Task[FakeRoute]] = []

    async def capture_once() -> None:
        async with transport.capture_templates(item_id="5481494754"):
            write_tasks.append(
                asyncio.create_task(
                    page.emit_post(
                        BrowserRequestTransport.UPDATE_PATH,
                        {"item_id": "5481494754", "name": "Original"},
                    )
                )
            )
            await page.fulfill_started.wait()

    capture_task = asyncio.create_task(capture_once())
    await page.fulfill_started.wait()
    await asyncio.sleep(0)

    assert page.removed_routes == []
    assert capture_task.done() is False

    page.allow_fulfill.set()
    await capture_task
    await write_tasks[0]

    assert len(page.removed_routes) == 1
    assert page.routes == []


@pytest.mark.asyncio
async def test_capture_blocks_tail_unknown_write_inside_quiet_window() -> None:
    page = FakePage()
    transport = BrowserRequestTransport(
        page,
        capture_quiet_interval=0.05,
        capture_drain_timeout=0.5,
    )
    tail_routes: list[FakeRoute] = []

    async def emit_tail_write() -> None:
        await asyncio.sleep(0)
        tail_routes.append(
            await page.emit_post("/api/unknown/tail-write", {"item_id": "5481494754"})
        )

    with pytest.raises(UnexpectedWriteRequest, match="tail-write"):
        async with transport.capture_templates(item_id="5481494754"):
            await page.emit_post(
                BrowserRequestTransport.UPDATE_PATH,
                {"item_id": "5481494754", "name": "Original"},
            )
            await page.emit_post(
                BrowserRequestTransport.COMPLETE_PATH,
                {"guid": "draft-1"},
            )
            tail_task = asyncio.create_task(emit_tail_write())

    await tail_task
    assert tail_routes[0].fulfilled == {
        "status": 409,
        "json": {"error": "blocked"},
    }
    assert page.remote_write_calls == []
    assert page.routes == []


@pytest.mark.asyncio
@pytest.mark.parametrize("close_fails", [False, True])
async def test_capture_drain_timeout_retires_page_or_keeps_guard(
    close_fails: bool,
) -> None:
    page = FakePage()
    page.block_fulfill = True
    if close_fails:
        page.close_error = RuntimeError("close failed")
    transport = BrowserRequestTransport(
        page,
        capture_quiet_interval=0.01,
        capture_drain_timeout=0.02,
    )
    write_tasks: list[asyncio.Task[FakeRoute]] = []

    with pytest.raises(UnexpectedWriteRequest) as caught:
        async with transport.capture_templates(item_id="5481494754"):
            write_tasks.append(
                asyncio.create_task(
                    page.emit_post(
                        BrowserRequestTransport.UPDATE_PATH,
                        {"item_id": "5481494754", "name": "Original"},
                    )
                )
            )
            await page.fulfill_started.wait()

    assert isinstance(caught.value, CaptureDrainTimeout)
    assert page.close_calls == 1
    assert page.closed is not close_fails
    assert page.removed_routes == []
    assert len(page.routes) == 1
    assert page.remote_write_calls == []

    page.allow_fulfill.set()
    await write_tasks[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("close_fails", [False, True])
async def test_capture_cancellation_retires_page_or_keeps_guard(
    close_fails: bool,
) -> None:
    page = FakePage()
    if close_fails:
        page.close_error = RuntimeError("close failed")
    transport = BrowserRequestTransport(
        page,
        capture_quiet_interval=0.01,
        capture_drain_timeout=0.5,
    )
    entered = asyncio.Event()

    async def capture_until_cancelled() -> None:
        async with transport.capture_templates(item_id="5481494754"):
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(capture_until_cancelled())
    await entered.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert page.close_calls == 1
    assert page.closed is not close_fails
    assert page.removed_routes == []
    assert len(page.routes) == 1


@pytest.mark.asyncio
async def test_capture_restores_guard_when_unroute_and_page_close_fail() -> None:
    page = FakePage()
    page.unroute_error_after_remove = RuntimeError("unroute failed after removal")
    page.close_error = RuntimeError("close failed")
    transport = BrowserRequestTransport(
        page,
        capture_quiet_interval=0.01,
        capture_drain_timeout=0.5,
    )

    with pytest.raises(UnexpectedWriteRequest) as caught:
        async with transport.capture_templates(item_id="5481494754"):
            pass

    assert isinstance(caught.value, CaptureTeardownError)
    assert page.close_calls == 1
    assert len(page.routes) == 1

    route = await page.emit_post("/api/unknown/after-unroute", {"x": 1})
    assert route.fulfilled == {"status": 409, "json": {"error": "blocked"}}
    assert page.remote_write_calls == []


@pytest.mark.asyncio
async def test_capture_cancellation_during_unroute_restores_guard() -> None:
    page = FakePage()
    page.block_unroute_after_remove = True
    page.close_error = RuntimeError("close failed")
    transport = BrowserRequestTransport(
        page,
        capture_quiet_interval=0.01,
        capture_drain_timeout=0.5,
    )

    async def capture_once() -> None:
        async with transport.capture_templates(item_id="5481494754"):
            pass

    task = asyncio.create_task(capture_once())
    await page.unroute_removed.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert page.close_calls == 1
    assert len(page.routes) == 1
    route = await page.emit_post("/api/unknown/after-cancel", {"x": 1})
    assert route.fulfilled == {"status": 409, "json": {"error": "blocked"}}
    assert page.remote_write_calls == []


@pytest.mark.asyncio
async def test_captured_error_precedes_unroute_teardown_error() -> None:
    page = FakePage()
    unroute_error = RuntimeError("unroute failed after removal")
    page.unroute_error_after_remove = unroute_error
    page.close_error = RuntimeError("close failed")
    transport = BrowserRequestTransport(
        page,
        capture_quiet_interval=0.01,
        capture_drain_timeout=0.5,
    )

    with pytest.raises(UnexpectedWriteRequest, match="original-unknown") as caught:
        async with transport.capture_templates(item_id="5481494754"):
            await page.emit_post("/api/original-unknown", {"x": 1})

    teardown_error = caught.value.__cause__
    assert teardown_error is not None
    assert isinstance(teardown_error, CaptureTeardownError)
    assert teardown_error.__cause__ is unroute_error
    assert len(page.routes) == 1
    route = await page.emit_post("/api/unknown/after-teardown", {"x": 1})
    assert route.fulfilled == {"status": 409, "json": {"error": "blocked"}}
    assert page.remote_write_calls == []


@pytest.mark.asyncio
async def test_unroute_failure_retires_context_when_guard_and_page_fail() -> None:
    page = FakePage()
    page.unroute_error_after_remove = RuntimeError("unroute failed after removal")
    page.route_error_on_call = 2
    page.close_error = RuntimeError("page close failed")
    transport = BrowserRequestTransport(
        page,
        capture_quiet_interval=0.01,
        capture_drain_timeout=0.5,
    )

    with pytest.raises(CaptureTeardownError):
        async with transport.capture_templates(item_id="5481494754"):
            pass

    assert page.close_calls == 1
    assert page.context.close_calls == 1
    assert page.context.closed is True
    route = await page.emit_post("/api/unknown/after-context-close", {"x": 1})
    assert route.fulfilled is None
    assert page.remote_write_calls == []


@pytest.mark.asyncio
async def test_unroute_failure_retires_browser_when_context_close_fails() -> None:
    page = FakePage()
    page.unroute_error_after_remove = RuntimeError("unroute failed after removal")
    page.route_error_on_call = 2
    page.close_error = RuntimeError("page close failed")
    page.context.close_error = RuntimeError("context close failed")
    transport = BrowserRequestTransport(
        page,
        capture_quiet_interval=0.01,
        capture_drain_timeout=0.5,
    )

    with pytest.raises(CaptureTeardownError):
        async with transport.capture_templates(item_id="5481494754"):
            pass

    assert page.context.close_calls == 1
    assert page.context.browser.close_calls == 1
    assert page.context.browser.closed is True
    route = await page.emit_post("/api/unknown/after-browser-close", {"x": 1})
    assert route.fulfilled is None
    assert page.remote_write_calls == []


@pytest.mark.asyncio
async def test_repeated_cancellation_waits_for_guard_recovery() -> None:
    page = FakePage()
    page.block_unroute_after_remove = True
    page.block_route_on_call = 2
    page.close_error = RuntimeError("page close failed")
    transport = BrowserRequestTransport(
        page,
        capture_quiet_interval=0.01,
        capture_drain_timeout=0.5,
    )
    loop = asyncio.get_running_loop()
    unhandled: list[dict[str, object]] = []
    previous_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda loop, context: unhandled.append(context))

    async def capture_once() -> None:
        async with transport.capture_templates(item_id="5481494754"):
            pass

    try:
        task = asyncio.create_task(capture_once())
        await page.unroute_removed.wait()
        task.cancel("first-cancel")
        await page.route_recovery_started.wait()
        task.cancel("second-cancel")
        await asyncio.sleep(0)
        completed_before_recovery = task.done()
        page.allow_route_recovery.set()
        await page.route_recovery_finished.wait()

        with pytest.raises(asyncio.CancelledError) as caught:
            await task

        assert completed_before_recovery is False
        assert caught.value.args == ("first-cancel",)
        assert len(page.routes) == 1
        route = await page.emit_post("/api/unknown/after-double-cancel", {"x": 1})
        assert route.fulfilled == {"status": 409, "json": {"error": "blocked"}}
        assert page.remote_write_calls == []
        await asyncio.sleep(0)
        assert unhandled == []
    finally:
        page.allow_route_recovery.set()
        loop.set_exception_handler(previous_handler)


@pytest.mark.asyncio
async def test_replay_draft_uses_browser_credentials_and_safe_headers() -> None:
    page = FakePage()
    transport = BrowserRequestTransport(page)
    draft = request(
        "/api/draft_storage/update",
        {"data": {"values": '{"name":"Пеналы"}'}},
    )

    response = await transport.replay_draft(draft, company_id="3510821")

    assert response.ok is True
    assert [call["path"] for call in page.fetch_calls] == [
        "/api/draft_storage/update"
    ]


@pytest.mark.asyncio
async def test_replay_final_stops_before_complete_when_item_ack_is_wrong() -> None:
    page = FakePage()
    page.fetch_responses["/api/v1/item/update"] = {
        "ok": True,
        "status": 200,
        "body": [{"item_id": "other"}],
    }
    transport = BrowserRequestTransport(page)

    with pytest.raises(ResponseContractMismatch, match="item id"):
        await transport.replay_final(
            request(
                "/api/v1/item/update",
                {"item_id": "5481494754", "name": "Пеналы"},
            ),
            request("/api/draft_storage/complete", {"guid": "draft-1"}),
            item_id="5481494754",
            company_id="3510821",
        )

    assert [call["path"] for call in page.fetch_calls] == ["/api/v1/item/update"]


@pytest.mark.asyncio
async def test_replay_final_requires_empty_complete_ack() -> None:
    page = FakePage()
    page.fetch_responses["/api/draft_storage/complete"] = {
        "ok": True,
        "status": 200,
        "body": {"unexpected": True},
    }

    with pytest.raises(ResponseContractMismatch, match="complete"):
        await BrowserRequestTransport(page).replay_final(
            request(
                "/api/v1/item/update",
                {"item_id": "5481494754", "name": "Пеналы"},
            ),
            request("/api/draft_storage/complete", {"guid": "draft-1"}),
            item_id="5481494754",
            company_id="3510821",
        )


@pytest.mark.asyncio
async def test_replay_rejects_wrong_origin_before_fetch() -> None:
    page = FakePage()
    page.url = "https://example.test/app/products"

    with pytest.raises(UnexpectedWriteRequest, match="origin"):
        await BrowserRequestTransport(page).replay_draft(
            request("/api/draft_storage/update", {"name": "Пеналы"}),
            company_id="3510821",
        )

    assert page.fetch_calls == []


@pytest.mark.asyncio
async def test_replay_rejects_wrong_company_before_fetch() -> None:
    page = FakePage()
    bad = CapturedBrowserRequest(
        path="/api/draft_storage/update",
        method="POST",
        headers={
            "content-type": "application/json",
            "x-o3-company-id": "other",
        },
        payload={"name": "Пеналы"},
    )

    with pytest.raises(UnexpectedWriteRequest, match="company"):
        await BrowserRequestTransport(page).replay_draft(
            bad,
            company_id="3510821",
        )

    assert page.fetch_calls == []


def test_validate_for_replay_checks_every_request_before_fetch() -> None:
    page = FakePage()
    transport = BrowserRequestTransport(page)
    bad_complete = CapturedBrowserRequest(
        path=BrowserRequestTransport.COMPLETE_PATH,
        method="POST",
        headers={
            "content-type": "application/json",
            "x-o3-company-id": "other-company",
        },
        payload={"guid": "draft-1"},
    )

    with pytest.raises(UnexpectedWriteRequest, match="company id"):
        transport.validate_for_replay(
            request(BrowserRequestTransport.UPDATE_PATH, {"name": "New"}),
            bad_complete,
            company_id="3510821",
        )

    assert page.fetch_calls == []

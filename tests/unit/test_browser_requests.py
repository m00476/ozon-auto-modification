import asyncio
import json
from dataclasses import dataclass
from typing import Any

import pytest

from ozon_repair.repair.browser_requests import (
    BrowserRequestTransport,
    CapturedBrowserRequest,
    CaptureDrainTimeout,
    CapturedTemplates,
    ResponseContractMismatch,
    UnexpectedWriteRequest,
)
from ozon_repair.submissions.errors import SubmissionRejected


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


class FakeAPIResponse:
    def __init__(
        self,
        *,
        ok: bool,
        status: int,
        text: str,
        text_error: Exception | None = None,
        dispose_error: Exception | None = None,
        text_started: asyncio.Event | None = None,
        text_gate: asyncio.Event | None = None,
        dispose_started: asyncio.Event | None = None,
        dispose_gate: asyncio.Event | None = None,
    ) -> None:
        self.ok = ok
        self.status = status
        self._text = text
        self._text_error = text_error
        self._dispose_error = dispose_error
        self._text_started = text_started
        self._text_gate = text_gate
        self._dispose_started = dispose_started
        self._dispose_gate = dispose_gate
        self.dispose_calls = 0

    async def text(self) -> str:
        if self._text_started is not None:
            self._text_started.set()
        if self._text_gate is not None:
            await self._text_gate.wait()
        if self._text_error is not None:
            raise self._text_error
        return self._text

    async def dispose(self) -> None:
        self.dispose_calls += 1
        if self._dispose_started is not None:
            self._dispose_started.set()
        if self._dispose_gate is not None:
            await self._dispose_gate.wait()
        if self._dispose_error is not None:
            raise self._dispose_error


class FakeAPIRequestContext:
    def __init__(self) -> None:
        self.fetch_calls: list[dict[str, object]] = []
        self.responses: list[FakeAPIResponse] = []
        self.response_override: FakeAPIResponse | None = None
        self.fetch_responses: dict[str, tuple[bool, int, str]] = {
            "/api/draft_storage/update": (True, 200, "{}"),
            "/api/v1/item/update": (
                True,
                200,
                json.dumps([{"item_id": "5481494754"}]),
            ),
            "/api/draft_storage/complete": (True, 200, "{}"),
        }

    async def fetch(self, url: str, **kwargs: object) -> FakeAPIResponse:
        self.fetch_calls.append({"url": url, **kwargs})
        if self.response_override is not None:
            self.responses.append(self.response_override)
            return self.response_override
        path = url.removeprefix("https://seller.ozon.ru")
        ok, status, text = self.fetch_responses[path]
        response = FakeAPIResponse(ok=ok, status=status, text=text)
        self.responses.append(response)
        return response


class TextFailure(RuntimeError):
    pass


class DisposeFailure(RuntimeError):
    pass


class FakePage:
    def __init__(self) -> None:
        self.url = "https://seller.ozon.ru/app/products/5481494754/edit/general-info"
        self.request = FakeAPIRequestContext()
        self.routes: list[tuple[str, Any]] = []
        self.remote_write_calls: list[str] = []
        self.fulfilled_paths: list[str] = []
        self.block_fulfill = False
        self.fulfill_started = asyncio.Event()
        self.allow_fulfill = asyncio.Event()
        self.route_calls = 0
        self.unroute_calls = 0
        self.evaluate_calls: list[tuple[str, object]] = []

    async def route(self, pattern: str, handler: Any) -> None:
        self.route_calls += 1
        self.routes.append((pattern, handler))

    async def unroute(self, pattern: str, handler: Any) -> None:
        self.unroute_calls += 1
        self.routes.remove((pattern, handler))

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
        self.evaluate_calls.append((expression, arg))
        raise AssertionError("replay must not use page.evaluate")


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
    with pytest.raises(UnexpectedWriteRequest, match="at most one") as caught:
        CapturedTemplates([draft, draft]).optional(
            BrowserRequestTransport.DRAFT_PATH
        )
    assert caught.value.reason_code == "capture_count_mismatch"
    assert caught.value.evidence == {
        "reason_code": "capture_count_mismatch",
        "path": BrowserRequestTransport.DRAFT_PATH,
        "expected_count": 1,
        "observed_count": 2,
    }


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
    assert len(page.routes) == 1
    assert page.route_calls == 1
    assert page.unroute_calls == 0
    assert captured.requests[0].headers == {
        "content-type": "application/json",
        "x-o3-company-id": "3510821",
    }


@pytest.mark.asyncio
async def test_capture_rejects_unknown_seller_write() -> None:
    page = FakePage()
    transport = BrowserRequestTransport(page)

    with pytest.raises(UnexpectedWriteRequest, match="unknown/write") as caught:
        async with transport.capture_templates(item_id="5481494754"):
            await page.emit_post(
                "/api/unknown/write?secret=query-value",
                {"name": "Secret title"},
            )

    assert page.remote_write_calls == []
    assert len(page.routes) == 1
    assert page.unroute_calls == 0
    assert caught.value.reason_code == "unexpected_write"
    assert caught.value.evidence == {
        "reason_code": "unexpected_write",
        "method": "POST",
        "path": "/api/unknown/write",
    }
    rendered = json.dumps(caught.value.evidence)
    assert "query-value" not in rendered
    assert "Secret title" not in rendered


@pytest.mark.asyncio
async def test_capture_rejects_non_object_payload_with_kind_only() -> None:
    page = FakePage()
    transport = BrowserRequestTransport(page)

    with pytest.raises(UnexpectedWriteRequest) as caught:
        async with transport.capture_templates(item_id="5481494754"):
            await page.emit_post(
                BrowserRequestTransport.UPDATE_PATH,
                "Secret request body",
            )

    assert caught.value.reason_code == "payload_not_object"
    assert caught.value.evidence == {
        "reason_code": "payload_not_object",
        "method": "POST",
        "path": BrowserRequestTransport.UPDATE_PATH,
        "payload_kind": "unparsed",
    }
    assert "Secret request body" not in json.dumps(caught.value.evidence)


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
    assert len(page.routes) == 1
    assert page.unroute_calls == 0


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
    assert page.request.fetch_calls == []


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
    assert len(page.routes) == 1
    assert page.unroute_calls == 0
    assert route.continued is False


@pytest.mark.asyncio
async def test_capture_keeps_deny_guard_when_action_raises() -> None:
    page = FakePage()
    transport = BrowserRequestTransport(page)

    with pytest.raises(RuntimeError, match="action failed"):
        async with transport.capture_templates(item_id="5481494754"):
            raise RuntimeError("action failed")

    assert len(page.routes) == 1
    assert page.unroute_calls == 0


@pytest.mark.asyncio
async def test_capture_waits_for_in_flight_mutating_handler_before_deny_only() -> None:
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

    assert page.unroute_calls == 0
    assert capture_task.done() is False

    page.allow_fulfill.set()
    await capture_task
    await write_tasks[0]

    assert page.unroute_calls == 0
    assert len(page.routes) == 1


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
    assert len(page.routes) == 1
    assert page.unroute_calls == 0


@pytest.mark.asyncio
async def test_capture_drain_timeout_returns_to_deny_only() -> None:
    page = FakePage()
    page.block_fulfill = True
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
    assert caught.value.reason_code == "capture_drain_timeout"
    assert caught.value.evidence == {
        "reason_code": "capture_drain_timeout",
        "in_flight": 1,
        "observed_count": 1,
    }
    assert len(page.routes) == 1
    assert page.unroute_calls == 0
    assert page.remote_write_calls == []

    page.allow_fulfill.set()
    await write_tasks[0]
    route = await page.emit_post("/api/unknown/after-timeout", {"x": 1})
    assert route.fulfilled == {"status": 409, "json": {"error": "blocked"}}
    assert page.remote_write_calls == []


@pytest.mark.asyncio
async def test_capture_cancellation_returns_to_deny_only() -> None:
    page = FakePage()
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

    assert len(page.routes) == 1
    assert page.unroute_calls == 0
    route = await page.emit_post("/api/unknown/after-cancel", {"x": 1})
    assert route.fulfilled == {"status": 409, "json": {"error": "blocked"}}
    assert page.remote_write_calls == []


@pytest.mark.asyncio
async def test_persistent_guard_denies_every_mutating_write_outside_capture() -> None:
    page = FakePage()
    transport = BrowserRequestTransport(
        page,
        capture_quiet_interval=0.01,
        capture_drain_timeout=0.5,
    )
    async with transport.capture_templates(item_id="5481494754"):
        pass

    for path in ("/api/unknown/after-capture", *transport.ALLOWED_PATHS):
        route = await page.emit_post(path, {"x": 1})
        assert route.fulfilled == {"status": 409, "json": {"error": "blocked"}}
        assert route.continued is False
    for method in ("PUT", "PATCH", "DELETE"):
        route = await page.emit_request(method, transport.UPDATE_PATH, {"x": 1})
        assert route.fulfilled == {"status": 409, "json": {"error": "blocked"}}
    read_route = await page.emit_request("GET", "/api/read-only", {})

    assert page.route_calls == 1
    assert page.unroute_calls == 0
    assert len(page.routes) == 1
    assert page.remote_write_calls == []
    assert read_route.continued is True


@pytest.mark.asyncio
async def test_capture_exit_never_has_zero_routes() -> None:
    page = FakePage()
    transport = BrowserRequestTransport(
        page,
        capture_quiet_interval=0.2,
        capture_drain_timeout=0.5,
    )
    body_exited = asyncio.Event()

    async def capture_once() -> None:
        async with transport.capture_templates(item_id="5481494754"):
            body_exited.set()

    task = asyncio.create_task(capture_once())
    await body_exited.wait()
    await asyncio.sleep(0)
    assert len(page.routes) == 1
    assert page.unroute_calls == 0

    route = await page.emit_post("/api/unknown/during-exit", {"x": 1})
    with pytest.raises(UnexpectedWriteRequest, match="during-exit"):
        await task

    assert route.fulfilled == {"status": 409, "json": {"error": "blocked"}}
    assert len(page.routes) == 1
    assert page.unroute_calls == 0
    assert page.remote_write_calls == []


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
    assert page.request.fetch_calls == [
        {
            "url": "https://seller.ozon.ru/api/draft_storage/update",
            "method": "POST",
            "headers": {
                "content-type": "application/json",
                "x-o3-company-id": "3510821",
            },
            "data": {"data": {"values": '{"name":"Пеналы"}'}},
            "fail_on_status_code": False,
            "max_redirects": 0,
            "max_retries": 0,
        }
    ]
    assert page.request.responses[0].dispose_calls == 1
    assert page.evaluate_calls == []


@pytest.mark.asyncio
async def test_replay_uses_injected_api_request_and_disposes_non_json_response(
) -> None:
    page = FakePage()
    api_request = FakeAPIRequestContext()
    api_request.fetch_responses[BrowserRequestTransport.DRAFT_PATH] = (
        True,
        200,
        "not-json",
    )
    transport = BrowserRequestTransport(page, api_request=api_request)

    response = await transport.replay_draft(
        request(BrowserRequestTransport.DRAFT_PATH, {"name": "Пеналы"}),
        company_id="3510821",
    )

    assert response.body is None
    assert api_request.responses[0].dispose_calls == 1
    assert page.request.fetch_calls == []
    assert page.evaluate_calls == []


@pytest.mark.asyncio
async def test_replay_preserves_text_failure_when_dispose_also_fails() -> None:
    page = FakePage()
    api_request = FakeAPIRequestContext()
    response = FakeAPIResponse(
        ok=True,
        status=200,
        text="",
        text_error=TextFailure("text failed"),
        dispose_error=DisposeFailure("dispose failed"),
    )
    api_request.response_override = response

    with pytest.raises(TextFailure, match="text failed") as caught:
        await BrowserRequestTransport(
            page,
            api_request=api_request,
        ).replay_draft(
            request(BrowserRequestTransport.DRAFT_PATH, {"name": "Пеналы"}),
            company_id="3510821",
        )

    assert response.dispose_calls == 1
    assert any("dispose failed" in note for note in caught.value.__notes__)


@pytest.mark.asyncio
async def test_replay_repeated_cancellation_waits_for_dispose() -> None:
    page = FakePage()
    api_request = FakeAPIRequestContext()
    text_started = asyncio.Event()
    text_gate = asyncio.Event()
    dispose_started = asyncio.Event()
    dispose_gate = asyncio.Event()
    response = FakeAPIResponse(
        ok=True,
        status=200,
        text="{}",
        text_started=text_started,
        text_gate=text_gate,
        dispose_started=dispose_started,
        dispose_gate=dispose_gate,
    )
    api_request.response_override = response
    loop = asyncio.get_running_loop()
    unhandled: list[dict[str, object]] = []
    previous_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda loop, context: unhandled.append(context))

    async def replay() -> None:
        await BrowserRequestTransport(
            page,
            api_request=api_request,
        ).replay_draft(
            request(BrowserRequestTransport.DRAFT_PATH, {"name": "Пеналы"}),
            company_id="3510821",
        )

    try:
        task = asyncio.create_task(replay())
        await text_started.wait()
        task.cancel("first-cancel")
        await dispose_started.wait()
        task.cancel("second-cancel")
        task.cancel("third-cancel")
        await asyncio.sleep(0)
        completed_before_dispose = task.done()
        dispose_gate.set()

        with pytest.raises(asyncio.CancelledError) as caught:
            await task

        assert completed_before_dispose is False
        assert caught.value.args == ("first-cancel",)
        assert response.dispose_calls == 1
        await asyncio.sleep(0)
        assert unhandled == []
    finally:
        dispose_gate.set()
        text_gate.set()
        loop.set_exception_handler(previous_handler)


@pytest.mark.asyncio
async def test_replay_propagates_dispose_failure_when_body_succeeds() -> None:
    page = FakePage()
    api_request = FakeAPIRequestContext()
    response = FakeAPIResponse(
        ok=True,
        status=200,
        text="{}",
        dispose_error=DisposeFailure("dispose failed"),
    )
    api_request.response_override = response

    with pytest.raises(DisposeFailure, match="dispose failed"):
        await BrowserRequestTransport(
            page,
            api_request=api_request,
        ).replay_draft(
            request(BrowserRequestTransport.DRAFT_PATH, {"name": "Пеналы"}),
            company_id="3510821",
        )

    assert response.dispose_calls == 1


@pytest.mark.asyncio
async def test_replay_final_stops_before_complete_when_item_ack_is_wrong() -> None:
    page = FakePage()
    page.request.fetch_responses["/api/v1/item/update"] = (
        True,
        200,
        '[{"item_id":"other"}]',
    )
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

    assert [call["url"] for call in page.request.fetch_calls] == [
        "https://seller.ozon.ru/api/v1/item/update"
    ]
    assert page.request.responses[0].dispose_calls == 1


@pytest.mark.asyncio
async def test_explicit_update_rejection_is_not_contract_drift() -> None:
    page = FakePage()
    page.request.fetch_responses["/api/v1/item/update"] = (False, 422, "{}")

    with pytest.raises(SubmissionRejected, match="status 422"):
        await BrowserRequestTransport(page).replay_final(
            request(
                "/api/v1/item/update",
                {"item_id": "5481494754", "name": "Пеналы"},
            ),
            request("/api/draft_storage/complete", {"guid": "draft-1"}),
            item_id="5481494754",
            company_id="3510821",
        )

    assert [call["url"] for call in page.request.fetch_calls] == [
        "https://seller.ozon.ru/api/v1/item/update"
    ]


@pytest.mark.asyncio
async def test_replay_final_requires_empty_complete_ack() -> None:
    page = FakePage()
    page.request.fetch_responses["/api/draft_storage/complete"] = (
        True,
        200,
        '{"unexpected":true}',
    )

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

    assert page.request.fetch_calls == []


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

    with pytest.raises(UnexpectedWriteRequest, match="company") as caught:
        await BrowserRequestTransport(page).replay_draft(
            bad,
            company_id="3510821",
        )

    assert page.request.fetch_calls == []
    assert caught.value.reason_code == "replay_validation_mismatch"
    assert caught.value.evidence == {
        "reason_code": "replay_validation_mismatch",
        "check": "company_id",
        "method": "POST",
        "path": BrowserRequestTransport.DRAFT_PATH,
    }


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

    assert page.request.fetch_calls == []

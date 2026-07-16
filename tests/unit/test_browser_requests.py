from dataclasses import dataclass
from typing import Any

import pytest

from ozon_repair.repair.browser_requests import (
    BrowserRequestTransport,
    CapturedBrowserRequest,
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
    def __init__(self, request: FakeRequest) -> None:
        self.request = request
        self.fulfilled: dict[str, object] | None = None
        self.continued = False

    async def fulfill(self, **kwargs: object) -> None:
        self.fulfilled = dict(kwargs)

    async def continue_(self) -> None:
        self.continued = True


class FakePage:
    def __init__(self) -> None:
        self.url = "https://seller.ozon.ru/app/products/5481494754/edit/general-info"
        self.routes: list[tuple[str, Any]] = []
        self.removed_routes: list[tuple[str, Any]] = []
        self.remote_write_calls: list[str] = []
        self.fulfilled_paths: list[str] = []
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
        self.routes.append((pattern, handler))

    async def unroute(self, pattern: str, handler: Any) -> None:
        self.removed_routes.append((pattern, handler))
        self.routes.remove((pattern, handler))

    async def emit_post(
        self,
        path: str,
        payload: object,
        *,
        headers: dict[str, str] | None = None,
    ) -> FakeRoute:
        request = FakeRequest(
            url=f"https://seller.ozon.ru{path}",
            method="POST",
            headers=headers
            or {
                "content-type": "application/json",
                "x-o3-company-id": "3510821",
                "cookie": "must-not-be-captured",
            },
            post_data_json=payload,
        )
        route = FakeRoute(request)
        if self.routes:
            await self.routes[-1][1](route, request)
            if route.fulfilled is not None:
                self.fulfilled_paths.append(path)
        else:
            self.remote_write_calls.append(path)
        return route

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
async def test_capture_removes_route_when_action_raises() -> None:
    page = FakePage()
    transport = BrowserRequestTransport(page)

    with pytest.raises(RuntimeError, match="action failed"):
        async with transport.capture_templates(item_id="5481494754"):
            raise RuntimeError("action failed")

    assert page.routes == []
    assert len(page.removed_routes) == 1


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

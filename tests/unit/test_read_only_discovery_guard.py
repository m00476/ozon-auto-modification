import asyncio
from dataclasses import dataclass
from typing import Any

import pytest

from ozon_repair.error_contract.guard import (
    ReadOnlyDiscoveryGuard,
    WriteRequestBlocked,
)


@dataclass
class FakeRequest:
    method: str
    url: str


class FakeRoute:
    def __init__(self, request: FakeRequest) -> None:
        self.request = request
        self.aborted_with: str | None = None
        self.continued = False
        self.fetch_calls: list[dict[str, int]] = []
        self.response = FakeResponse(status=200)
        self.fetch_error: BaseException | None = None
        self.fulfilled_response: FakeResponse | None = None

    async def abort(self, error_code: str) -> None:
        self.aborted_with = error_code

    async def continue_(self) -> None:
        self.continued = True

    async def fetch(self, *, max_redirects: int) -> "FakeResponse":
        self.fetch_calls.append({"max_redirects": max_redirects})
        if self.fetch_error is not None:
            raise self.fetch_error
        return self.response

    async def fulfill(self, *, response: "FakeResponse") -> None:
        self.fulfilled_response = response


@dataclass
class FakeResponse:
    status: int


class FakeCDPSession:
    def __init__(self, events: list[object]) -> None:
        self.events = events
        self.send_error: BaseException | None = None
        self.detach_error: BaseException | None = None

    async def send(self, method: str, params: object | None = None) -> None:
        self.events.append(("cdp", method, params))
        if self.send_error is not None:
            error = self.send_error
            self.send_error = None
            raise error

    async def detach(self) -> None:
        self.events.append(("cdp", "detach"))
        if self.detach_error is not None:
            raise self.detach_error


class FakeContext:
    def __init__(self, events: list[object]) -> None:
        self.events = events
        self.session = FakeCDPSession(events)
        self.new_session_error: BaseException | None = None

    async def new_cdp_session(self, page: object) -> FakeCDPSession:
        self.events.append(("cdp", "new", page))
        if self.new_session_error is not None:
            raise self.new_session_error
        return self.session


class FakePage:
    def __init__(self) -> None:
        self.events: list[object] = []
        self.context = FakeContext(self.events)
        self.routes: list[tuple[str, Any]] = []
        self.route_calls: list[tuple[str, Any]] = []
        self.unroute_calls: list[tuple[str, Any]] = []
        self.unroute_error: Exception | None = None

    async def route(self, pattern: str, handler: Any) -> None:
        self.events.append(("route", pattern))
        self.route_calls.append((pattern, handler))
        self.routes.append((pattern, handler))

    async def unroute(self, pattern: str, handler: Any) -> None:
        self.events.append(("unroute", pattern))
        self.unroute_calls.append((pattern, handler))
        self.routes.remove((pattern, handler))
        if self.unroute_error is not None:
            raise self.unroute_error

    async def emit(self, method: str, url: str) -> FakeRoute:
        request = FakeRequest(method=method, url=url)
        route = FakeRoute(request)
        assert self.routes
        await self.routes[-1][1](route, request)
        return route


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/item/update",
        "/api/draft_storage/update",
        "/api/draft_storage/complete",
        "/api/v1/product/import",
        "/api/v2/import/items",
        "/api/v1/item/attribute-update",
        "/api/v1/item/attribute/update",
        "/api/v1/items/update",
        "/api/v1/product/update",
        "/api/v1/products/update",
    ],
)
async def test_guard_aborts_known_seller_write_paths(path: str) -> None:
    page = FakePage()

    with pytest.raises(WriteRequestBlocked) as caught:
        async with ReadOnlyDiscoveryGuard().protect(page):
            route = await page.emit("POST", f"https://seller.ozon.ru{path}")
            assert route.aborted_with == "blockedbyclient"
            assert route.continued is False

    assert caught.value.diagnostic is not None
    assert (caught.value.diagnostic.method, caught.value.diagnostic.path) == (
        "POST",
        path,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/item/update/batch",
        "/api/draft_storage/update/validate",
        "/api/draft_storage/complete/finalize",
    ],
)
async def test_guard_aborts_descendants_of_exact_write_paths(path: str) -> None:
    page = FakePage()

    with pytest.raises(WriteRequestBlocked) as caught:
        async with ReadOnlyDiscoveryGuard().protect(page):
            route = await page.emit("POST", f"https://seller.ozon.ru{path}")
            assert route.aborted_with == "blockedbyclient"
            assert route.continued is False

    assert caught.value.diagnostic is not None
    assert caught.value.diagnostic.path == path


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/item/update-preview",
        "/api/draft_storage/update_status",
        "/api/draft_storage/complete-later",
    ],
)
async def test_guard_blocks_lookalikes_of_known_write_paths(path: str) -> None:
    page = FakePage()

    with pytest.raises(WriteRequestBlocked) as caught:
        async with ReadOnlyDiscoveryGuard().protect(page):
            route = await page.emit("POST", f"https://seller.ozon.ru{path}")
            assert route.aborted_with == "blockedbyclient"
            assert route.continued is False

    assert caught.value.diagnostic is not None
    assert caught.value.diagnostic.path == path


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/item/%75pdate",
        "/api/v1/item%2Fupdate",
        "/api/v1/item//update",
        "/API/V1/ITEM/UPDATE",
        "/api/v1/item/update/",
        "/api/v1/item/%2575pdate",
    ],
)
async def test_guard_blocks_normalized_write_path_variants(path: str) -> None:
    page = FakePage()

    with pytest.raises(WriteRequestBlocked):
        async with ReadOnlyDiscoveryGuard().protect(page):
            route = await page.emit("POST", f"https://seller.ozon.ru{path}")
            assert route.aborted_with == "blockedbyclient"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/item/update%",
        "/api/v1/item/update%2",
        "/api/v1/item/update%GG",
        "/api/v1/item/%252575pdate",
        "/api/v1/item/../\\update",
        "/api/v1/item/update%00suffix",
        "/api/v1/item/update\x01suffix",
    ],
)
async def test_guard_fails_closed_for_ambiguous_mutating_paths(path: str) -> None:
    page = FakePage()

    with pytest.raises(WriteRequestBlocked) as caught:
        async with ReadOnlyDiscoveryGuard().protect(page):
            route = await page.emit("POST", f"https://seller.ozon.ru{path}")
            assert route.aborted_with == "blockedbyclient"

    assert str(caught.value) == "seller request was blocked"
    assert caught.value.diagnostic is None
    assert path not in str(caught.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/item/update-preview",
        "/api/v1/item/update.preview",
        "/api/v1/item/update_status",
    ],
)
async def test_guard_blocks_normalized_write_path_lookalikes(path: str) -> None:
    page = FakePage()

    with pytest.raises(WriteRequestBlocked) as caught:
        async with ReadOnlyDiscoveryGuard().protect(page):
            route = await page.emit("POST", f"https://seller.ozon.ru{path}")
            assert route.aborted_with == "blockedbyclient"
            assert route.continued is False

    assert caught.value.diagnostic is not None
    assert caught.value.diagnostic.path == path


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/products/list-by-filter",
        "/api/v1/get-item-attribute-model",
    ],
)
async def test_guard_allows_read_only_seller_post_paths(path: str) -> None:
    page = FakePage()

    async with ReadOnlyDiscoveryGuard().protect(page):
        route = await page.emit("POST", f"https://seller.ozon.ru{path}")

    assert route.continued is False
    assert route.aborted_with is None
    assert route.fetch_calls == [{"max_redirects": 0}]
    assert route.fulfilled_response is route.response


@pytest.mark.asyncio
async def test_guard_installs_and_restores_service_worker_bypass() -> None:
    page = FakePage()

    async with ReadOnlyDiscoveryGuard().protect(page):
        assert page.events[:4] == [
            ("cdp", "new", page),
            ("cdp", "Network.enable", None),
            ("cdp", "Network.setBypassServiceWorker", {"bypass": True}),
            ("route", "**/*"),
        ]

    assert page.events[-3:] == [
        ("unroute", "**/*"),
        ("cdp", "Network.setBypassServiceWorker", {"bypass": False}),
        ("cdp", "detach"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_stage", ["new", "send"])
async def test_guard_fails_before_body_when_cdp_bypass_is_unavailable(
    failure_stage: str,
) -> None:
    page = FakePage()
    if failure_stage == "new":
        page.context.new_session_error = RuntimeError("cdp unavailable")
    else:
        page.context.session.send_error = RuntimeError("cdp command failed")
    body_entered = False

    with pytest.raises(WriteRequestBlocked) as caught:
        async with ReadOnlyDiscoveryGuard().protect(page):
            body_entered = True

    assert body_entered is False
    assert page.route_calls == []
    assert caught.value.diagnostic is None


@pytest.mark.asyncio
async def test_guard_preserves_cancellation_during_cdp_setup() -> None:
    page = FakePage()
    page.context.session.send_error = asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        async with ReadOnlyDiscoveryGuard().protect(page):
            pytest.fail("protected body must not run")

    assert page.route_calls == []
    assert page.events[-1] == ("cdp", "detach")


@pytest.mark.asyncio
async def test_guard_preserves_body_cancellation_when_cdp_cleanup_fails() -> None:
    page = FakePage()

    with pytest.raises(asyncio.CancelledError) as caught:
        async with ReadOnlyDiscoveryGuard().protect(page):
            page.context.session.send_error = RuntimeError("restore failed")
            raise asyncio.CancelledError()

    assert any("restore failed" in note for note in caught.value.__notes__)
    assert page.events[-1] == ("cdp", "detach")


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
async def test_guard_blocks_redirect_from_allowlisted_post(status: int) -> None:
    page = FakePage()
    request = FakeRequest(
        method="POST",
        url="https://seller.ozon.ru/api/v1/products/list-by-filter",
    )
    route = FakeRoute(request)
    route.response.status = status

    with pytest.raises(WriteRequestBlocked) as caught:
        async with ReadOnlyDiscoveryGuard().protect(page):
            await page.routes[-1][1](route, request)

    assert route.fetch_calls == [{"max_redirects": 0}]
    assert route.aborted_with == "blockedbyclient"
    assert route.fulfilled_response is None
    assert route.continued is False
    assert caught.value.diagnostic is None


@pytest.mark.asyncio
async def test_guard_fails_closed_when_allowlisted_post_fetch_fails() -> None:
    page = FakePage()
    request = FakeRequest(
        method="POST",
        url="https://seller.ozon.ru/api/v1/products/list-by-filter",
    )
    route = FakeRoute(request)
    route.fetch_error = RuntimeError("fetch failed")

    with pytest.raises(WriteRequestBlocked) as caught:
        async with ReadOnlyDiscoveryGuard().protect(page):
            await page.routes[-1][1](route, request)

    assert route.aborted_with == "blockedbyclient"
    assert route.continued is False
    assert route.fulfilled_response is None
    assert caught.value.diagnostic is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/v1/unknown-read"),
        ("PUT", "/api/v1/products/list-by-filter"),
        ("PATCH", "/api/v1/get-item-attribute-model"),
        ("DELETE", "/api/v1/items/5478628028"),
    ],
)
async def test_guard_blocks_every_non_allowlisted_seller_mutation(
    method: str, path: str
) -> None:
    page = FakePage()

    with pytest.raises(WriteRequestBlocked) as caught:
        async with ReadOnlyDiscoveryGuard().protect(page):
            route = await page.emit(method, f"https://seller.ozon.ru{path}")
            assert route.aborted_with == "blockedbyclient"
            assert route.continued is False

    assert caught.value.diagnostic is not None
    assert (caught.value.diagnostic.method, caught.value.diagnostic.path) == (
        method,
        path,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/products/list-by-filter/preview",
        "/api/v1/products/list-by-filter-lookalike",
        "/api/v1/get-item-attribute-model/child",
        "/api/v1/get-item-attribute-model.preview",
        "/api/v1/products/%6cist-by-filter",
        "/api/v1/products/%256cist-by-filter",
        "/api/v1/products//list-by-filter",
    ],
)
async def test_guard_blocks_allowlist_lookalikes_and_ambiguous_variants(
    path: str,
) -> None:
    page = FakePage()

    with pytest.raises(WriteRequestBlocked):
        async with ReadOnlyDiscoveryGuard().protect(page):
            route = await page.emit("POST", f"https://seller.ozon.ru{path}")
            assert route.aborted_with == "blockedbyclient"
            assert route.continued is False


@pytest.mark.asyncio
async def test_guard_redacts_query_and_preserves_first_violation() -> None:
    page = FakePage()
    first_path = "/api/v1/item/update"
    second_path = "/api/draft_storage/complete"

    with pytest.raises(WriteRequestBlocked) as caught:
        async with ReadOnlyDiscoveryGuard().protect(page):
            first = await page.emit(
                "POST",
                f"https://seller.ozon.ru{first_path}?token=query-secret",
            )
            second = await page.emit(
                "POST",
                f"https://seller.ozon.ru{second_path}?body=payload-secret",
            )

    assert first.aborted_with == "blockedbyclient"
    assert second.aborted_with == "blockedbyclient"
    assert str(caught.value) == "seller request was blocked"
    assert caught.value.diagnostic is not None
    assert (caught.value.diagnostic.method, caught.value.diagnostic.path) == (
        "POST",
        first_path,
    )
    assert "query-secret" not in str(caught.value)
    assert "payload-secret" not in str(caught.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("POST", "https://example.test/api/v1/item/update"),
        ("PUT", "https://example.test/api/v1/item/update"),
        ("PATCH", "https://example.test/api/v1/item/update"),
        ("DELETE", "https://example.test/api/v1/items/5478628028"),
        ("GET", "https://seller.ozon.ru/api/v1/item/update"),
        ("HEAD", "https://seller.ozon.ru/api/v1/item/update"),
        ("OPTIONS", "https://seller.ozon.ru/api/v1/item/update"),
    ],
)
async def test_guard_allows_requests_outside_write_boundary(
    method: str, url: str
) -> None:
    page = FakePage()

    async with ReadOnlyDiscoveryGuard().protect(page):
        route = await page.emit(method, url)

    assert route.continued is True
    assert route.aborted_with is None


@pytest.mark.asyncio
async def test_guard_violation_takes_precedence_over_page_action_error() -> None:
    page = FakePage()
    action_error = RuntimeError("page action swallowed abort")

    with pytest.raises(WriteRequestBlocked) as caught:
        async with ReadOnlyDiscoveryGuard().protect(page):
            await page.emit(
                "PATCH", "https://seller.ozon.ru/api/v1/item/attribute/update"
            )
            raise action_error

    assert caught.value.__cause__ is action_error
    assert caught.value.diagnostic is not None
    assert caught.value.diagnostic.method == "PATCH"


@pytest.mark.asyncio
async def test_guard_propagates_original_error_when_no_violation() -> None:
    page = FakePage()
    action_error = RuntimeError("page action failed")

    with pytest.raises(RuntimeError) as caught:
        async with ReadOnlyDiscoveryGuard().protect(page):
            raise action_error

    assert caught.value is action_error


@pytest.mark.asyncio
async def test_guard_unroutes_same_handler_on_exit() -> None:
    page = FakePage()

    async with ReadOnlyDiscoveryGuard().protect(page):
        assert len(page.routes) == 1

    assert page.routes == []
    assert page.route_calls == page.unroute_calls
    assert page.route_calls[0][0] == "**/*"


@pytest.mark.asyncio
async def test_guard_violation_remains_primary_when_unroute_fails() -> None:
    page = FakePage()
    cleanup_error = RuntimeError("unroute failed")
    page.unroute_error = cleanup_error

    with pytest.raises(WriteRequestBlocked) as caught:
        async with ReadOnlyDiscoveryGuard().protect(page):
            await page.emit(
                "POST", "https://seller.ozon.ru/api/draft_storage/complete"
            )

    assert caught.value.__cause__ is cleanup_error
    assert caught.value.diagnostic is not None
    assert caught.value.diagnostic.path == "/api/draft_storage/complete"

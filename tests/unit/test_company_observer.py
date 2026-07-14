import asyncio
from dataclasses import dataclass

import pytest

from ozon_repair.browser.company_observer import (
    SELLER_ERROR_PRODUCTS_PAGE,
    CompanyObservationFailed,
    ListRequestCompanyObserver,
)


@dataclass
class FakeRequest:
    method: str
    url: str
    post_data_json: object


class PendingRequest:
    def __init__(self, request: FakeRequest) -> None:
        self.value = asyncio.get_running_loop().create_future()
        self._request = request

    async def __aenter__(self) -> "PendingRequest":
        return self

    async def __aexit__(self, *args: object) -> None:
        return None


class FakeObserverPage:
    def __init__(self, request: FakeRequest) -> None:
        self.request = request
        self.visited: list[str] = []
        self.saved_headers: list[str] = []
        self._pending: PendingRequest | None = None

    def expect_request(self, predicate, *, timeout: int):  # type: ignore[no-untyped-def]
        assert timeout == 500
        if not predicate(self.request):
            raise TimeoutError("irrelevant request")
        self._pending = PendingRequest(self.request)
        return self._pending

    async def goto(self, url: str, *, wait_until: str) -> None:
        self.visited.append(url)
        assert wait_until == "domcontentloaded"
        assert self._pending is not None
        self._pending.value.set_result(self.request)


@pytest.mark.asyncio
async def test_observer_reads_company_from_page_generated_list_request() -> None:
    page = FakeObserverPage(
        FakeRequest(
            method="POST",
            url="https://seller.ozon.ru/api/v1/products/list-by-filter",
            post_data_json={"company_id": "3258007", "limit": 100},
        )
    )

    observed = await ListRequestCompanyObserver(timeout_ms=500).observe(page)

    assert observed == "3258007"
    assert page.visited == [SELLER_ERROR_PRODUCTS_PAGE]
    assert page.saved_headers == []


@pytest.mark.asyncio
async def test_observer_fails_closed_when_company_is_missing() -> None:
    page = FakeObserverPage(
        FakeRequest(
            method="POST",
            url="https://seller.ozon.ru/api/v1/products/list-by-filter",
            post_data_json={"limit": 100},
        )
    )

    with pytest.raises(CompanyObservationFailed, match="company"):
        await ListRequestCompanyObserver(timeout_ms=500).observe(page)


@pytest.mark.asyncio
async def test_observer_rejects_same_path_from_non_seller_origin() -> None:
    page = FakeObserverPage(
        FakeRequest(
            method="POST",
            url="https://example.invalid/api/v1/products/list-by-filter",
            post_data_json={"company_id": "3258007"},
        )
    )

    with pytest.raises(CompanyObservationFailed, match="observed"):
        await ListRequestCompanyObserver(timeout_ms=500).observe(page)


@pytest.mark.asyncio
async def test_observer_rejects_non_object_request_json() -> None:
    page = FakeObserverPage(
        FakeRequest(
            method="POST",
            url="https://seller.ozon.ru/api/v1/products/list-by-filter",
            post_data_json=["not", "an", "object"],
        )
    )

    with pytest.raises(CompanyObservationFailed, match="company"):
        await ListRequestCompanyObserver(timeout_ms=500).observe(page)

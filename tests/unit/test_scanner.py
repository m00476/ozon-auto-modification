import pytest

from ozon_repair.ozon.scanner import CompanyMismatch, CursorLoopError, ProductScanner
from ozon_repair.ozon.transport import AuthenticationRequired, PageFetchTransport


@pytest.mark.asyncio
async def test_scanner_follows_cursor_until_empty(fake_transport) -> None:
    fake_transport.queue_fixture("list_by_filter_page_1.json")
    fake_transport.queue_fixture("list_by_filter_page_2.json")

    products = [item async for item in ProductScanner(fake_transport).scan(company_id="shop-1")]

    assert [item.item_id for item in products] == ["item-1", "item-2"]
    assert products[0].offer_id == "offer-1"
    assert products[0].chinese_category == "粉末喷涂设备"
    request = fake_transport.requests[0]
    assert request["visibility"] == "VALIDATION_STATE_FAIL"
    assert request["aggregate"]["parts"] == list(ProductScanner._AGGREGATE_PARTS)
    assert request["filters"] == {"price_color_indexes": [], "search": "", "categories": []}
    assert request["company_id"] == "shop-1"
    assert fake_transport.requests[0]["limit"] == 100
    assert fake_transport.requests[1]["cursor"] == "next-page"


@pytest.mark.asyncio
async def test_scanner_page_limit_stops_before_following_cursor(fake_transport) -> None:
    fake_transport.queue_fixture("list_by_filter_page_1.json")
    fake_transport.queue_fixture("list_by_filter_page_2.json")

    products = [
        item async for item in ProductScanner(fake_transport, max_pages=1).scan(company_id="shop-1")
    ]

    assert [item.item_id for item in products] == ["item-1"]
    assert len(fake_transport.requests) == 1
    assert fake_transport.requests[0]["limit"] == 100


def test_scanner_rejects_non_positive_page_limit(fake_transport) -> None:
    with pytest.raises(ValueError, match="positive"):
        ProductScanner(fake_transport, max_pages=0)
    with pytest.raises(ValueError, match="positive"):
        ProductScanner(fake_transport, max_pages=-1)


@pytest.mark.asyncio
async def test_scanner_uses_the_redacted_real_list_contract(fake_transport) -> None:
    fake_transport.queue_response({"cursor": "", "products": []})

    _ = [item async for item in ProductScanner(fake_transport).scan(company_id="shop-real")]

    assert fake_transport.requests == [
        {
            "aggregate": {
                "parts": list(ProductScanner._AGGREGATE_PARTS),
                "attribute_ids": ["4194", "4195", "8229", "10098", "85", "31"],
                "human_texts": True,
            },
            "filters": {"price_color_indexes": [], "search": "", "categories": []},
            "visibility": "VALIDATION_STATE_FAIL",
            "sort_by": "SORT_BY_CREATED_AT",
            "sort_dir": "SORT_DIRECTION_DESC",
            "company_id": "shop-real",
            "is_sell_services": False,
            "is_super_econom_enabled": False,
            "is_global_seller": True,
            "return_total_items": True,
            "offset": 0,
            "limit": 100,
            "cursor": "",
        }
    ]


@pytest.mark.asyncio
async def test_scanner_stops_on_empty_products_even_with_cursor(fake_transport) -> None:
    fake_transport.queue_fixture("list_by_filter_page_1.json")
    fake_transport.queue_response({"total_items": 2, "cursor": "ignored", "products": []})

    products = [item async for item in ProductScanner(fake_transport).scan(company_id="shop-1")]

    assert [item.item_id for item in products] == ["item-1"]
    assert len(fake_transport.requests) == 2


@pytest.mark.asyncio
async def test_scanner_rejects_repeated_cursor(fake_transport) -> None:
    fake_transport.repeat_cursor("same")

    with pytest.raises(CursorLoopError):
        _ = [item async for item in ProductScanner(fake_transport).scan(company_id="shop-1")]


@pytest.mark.asyncio
async def test_scanner_preserves_each_error_for_one_product(fake_transport) -> None:
    fake_transport.queue_fixture("list_by_filter_title_and_image.json")

    errors = [item async for item in ProductScanner(fake_transport).scan(company_id="shop-1")]

    assert [error.attribute_name for error in errors] == ["名称", "图像"]


@pytest.mark.asyncio
async def test_scanner_stops_when_response_product_belongs_to_another_company(
    fake_transport,
) -> None:
    fake_transport.queue_response(
        {
            "cursor": "",
            "products": [
                {
                    "company_id": "other-shop",
                    "item_id": "item-1",
                    "part_errors": {"errors": []},
                }
            ],
        }
    )

    with pytest.raises(CompanyMismatch):
        _ = [item async for item in ProductScanner(fake_transport).scan(company_id="shop-1")]


class _StatusPage:
    url = "https://seller.ozon.ru/app/products"

    async def evaluate(self, _script: str, _argument: dict) -> dict:
        return {"status": 401, "json": {"message": "redacted fixture"}}


@pytest.mark.asyncio
async def test_transport_classifies_unauthorized_without_exposing_headers() -> None:
    transport = PageFetchTransport(_StatusPage())

    with pytest.raises(AuthenticationRequired):
        await transport.post_list_by_filter({"company_id": "shop-1"}, company_id="shop-1")

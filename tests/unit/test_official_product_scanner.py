import json
from pathlib import Path

import pytest

from ozon_repair.seller_api.scanner import (
    OfficialProductScanner,
    SellerApiScanProtocolError,
)

FIXTURES = Path(__file__).parents[1] / "fixtures"


class FakeClient:
    def __init__(
        self,
        list_responses: list[dict[str, object]],
        info_response: dict[str, object],
    ) -> None:
        self.list_responses = list_responses
        self.info_response = info_response
        self.list_calls: list[tuple[int, str]] = []
        self.info_calls: list[tuple[str, ...]] = []

    async def list_products(self, *, limit: int, last_id: str) -> dict[str, object]:
        self.list_calls.append((limit, last_id))
        return self.list_responses.pop(0)

    async def info_products(self, offer_ids: tuple[str, ...]) -> dict[str, object]:
        self.info_calls.append(offer_ids)
        return self.info_response


def fixture(name: str) -> dict[str, object]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.mark.asyncio
async def test_scanner_normalizes_explicit_errors_and_status_fallback() -> None:
    list_response = fixture("seller_api_product_list.json")
    info_response = fixture("seller_api_product_info.json")
    client = FakeClient([list_response], info_response)

    batch = await OfficialProductScanner(client).scan(limit=2)

    assert [product.offer_id for product in batch.products] == ["offer-1", "offer-2"]
    assert batch.list_item_count == 2
    assert batch.info_item_count == 2
    assert batch.explicit_error_item_count == 1
    assert batch.status_fallback_item_count == 1
    assert batch.total_error_count == 2
    assert batch.has_next_page is True
    assert batch.products[0].product_id == "101"
    assert batch.products[0].error_source == "errors"
    assert [error.code for error in batch.products[0].errors] == [
        "name_error",
        "image_error",
    ]
    assert batch.products[1].error_source == "statuses"
    assert len(batch.products[1].errors) == 1
    assert batch.products[1].errors[0].status == "declined"
    assert client.list_calls == [(2, "")]
    assert client.info_calls == [("offer-1", "offer-2")]
    assert batch.raw_responses == {"list": [list_response], "info": [info_response]}


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [0, 101])
async def test_scanner_rejects_limit_outside_shadow_boundary(limit: int) -> None:
    client = FakeClient([], {"items": []})

    with pytest.raises(ValueError, match="between 1 and 100"):
        await OfficialProductScanner(client).scan(limit=limit)

    assert client.list_calls == []


@pytest.mark.asyncio
async def test_scanner_stops_at_limit_and_marks_remaining_page() -> None:
    first_items = [
        {"product_id": index, "offer_id": f"offer-{index}"}
        for index in range(1, 81)
    ]
    second_items = [
        {"product_id": index, "offer_id": f"offer-{index}"}
        for index in range(81, 121)
    ]
    details = {
        "items": [
            {"offer_id": f"offer-{index}", "name": f"Product {index}", "errors": []}
            for index in range(1, 101)
        ]
    }
    client = FakeClient(
        [
            {"result": {"items": first_items, "last_id": "page-2"}},
            {"result": {"items": second_items, "last_id": "page-3"}},
        ],
        details,
    )

    batch = await OfficialProductScanner(client).scan(limit=100)

    assert len(batch.products) == 100
    assert batch.products[-1].offer_id == "offer-100"
    assert client.list_calls == [(100, ""), (20, "page-2")]
    assert batch.has_next_page is True


@pytest.mark.asyncio
async def test_scanner_rejects_repeated_cursor() -> None:
    client = FakeClient(
        [
            {
                "result": {
                    "items": [{"product_id": 1, "offer_id": "offer-1"}],
                    "last_id": "same",
                }
            },
            {"result": {"items": [], "last_id": "same"}},
        ],
        {"items": []},
    )

    with pytest.raises(SellerApiScanProtocolError, match="cursor"):
        await OfficialProductScanner(client).scan(limit=2)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "items",
    [
        [
            {"product_id": 1, "offer_id": "offer-1"},
            {"product_id": 1, "offer_id": "offer-2"},
        ],
        [
            {"product_id": 1, "offer_id": "offer-1"},
            {"product_id": 2, "offer_id": "offer-1"},
        ],
        [{"product_id": "", "offer_id": "offer-1"}],
        [{"product_id": 1, "offer_id": ""}],
    ],
)
async def test_scanner_rejects_duplicate_or_missing_identifiers(
    items: list[dict[str, object]],
) -> None:
    client = FakeClient([{"result": {"items": items, "last_id": ""}}], {"items": []})

    with pytest.raises(SellerApiScanProtocolError, match="identifier"):
        await OfficialProductScanner(client).scan(limit=2)


@pytest.mark.asyncio
async def test_scanner_rejects_list_detail_offer_mismatch() -> None:
    client = FakeClient(
        [
            {
                "result": {
                    "items": [{"product_id": 1, "offer_id": "offer-1"}],
                    "last_id": "",
                }
            }
        ],
        {"items": [{"offer_id": "other", "name": "Other", "errors": []}]},
    )

    with pytest.raises(SellerApiScanProtocolError, match="offer set"):
        await OfficialProductScanner(client).scan(limit=1)


@pytest.mark.asyncio
async def test_scanner_rejects_missing_list_shape() -> None:
    client = FakeClient([{"result": {}}], {"items": []})

    with pytest.raises(SellerApiScanProtocolError, match="items"):
        await OfficialProductScanner(client).scan(limit=1)

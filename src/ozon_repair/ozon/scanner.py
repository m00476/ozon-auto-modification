"""Cursor-based parsing of Ozon validation failures."""

from collections.abc import AsyncIterator, Mapping
from datetime import datetime, timezone
from typing import Any

from ozon_repair.browser.shop_context import CompanyMismatch
from ozon_repair.domain.models import ProductError
from ozon_repair.ozon.transport import OzonResponse, OzonTransport


class CursorLoopError(RuntimeError):
    """An Ozon response repeated a cursor and would not terminate."""


class ProductScanner:
    _AGGREGATE_PARTS = (
        "PART_AMS_TAGS",
        "PART_ATTRIBUTES",
        "PART_ARCHIVE",
        "PART_AVAILABILITY",
        "PART_BARCODE",
        "PART_CATEGORY",
        "PART_COPY",
        "PART_DIMENSION",
        "PART_DISCOUNT",
        "PART_DISCOUNT_FBO",
        "PART_ERROR",
        "PART_ITEM",
        "PART_MARKETING_PRICE",
        "PART_MODEL_COUNT",
        "PART_PRICE",
        "PART_PRICE_INDEXES",
        "PART_RATING",
        "PART_SOURCE",
        "PART_STATUS",
        "PART_STOCK",
        "PART_TAGS",
        "PART_SHOWCASES",
        "PART_VARIANT",
        "PART_SELLER_MODEL",
        "PART_REPRICER",
        "PART_MISMATCHES",
        "PART_DETAILED_STOCK",
    )

    def __init__(self, transport: OzonTransport, *, max_pages: int | None = None) -> None:
        if max_pages is not None and max_pages < 1:
            raise ValueError("max_pages must be positive")
        self._transport = transport
        self._max_pages = max_pages

    async def scan(self, *, company_id: str) -> AsyncIterator[ProductError]:
        cursor = ""
        seen_cursors: set[str] = set()
        pages_read = 0
        while True:
            response = await self._transport.post_list_by_filter(
                self._request_body(company_id=company_id, cursor=cursor), company_id=company_id
            )
            pages_read += 1
            payload = self._payload(response)
            products = payload.get("products") or []
            if not products:
                return

            for product in products:
                self._verify_product_company(product, company_id)
                for error in self._parse_product(product):
                    yield error

            if self._max_pages is not None and pages_read >= self._max_pages:
                return
            next_cursor = str(payload.get("cursor") or "")
            if not next_cursor:
                return
            if next_cursor in seen_cursors:
                raise CursorLoopError("Ozon product scan returned a repeated cursor")
            seen_cursors.add(next_cursor)
            cursor = next_cursor

    def _request_body(self, *, company_id: str, cursor: str) -> dict[str, Any]:
        return {
            "aggregate": {
                "parts": list(self._AGGREGATE_PARTS),
                "attribute_ids": ["4194", "4195", "8229", "10098", "85", "31"],
                "human_texts": True,
            },
            "filters": {"price_color_indexes": [], "search": "", "categories": []},
            "visibility": "VALIDATION_STATE_FAIL",
            "sort_by": "SORT_BY_CREATED_AT",
            "sort_dir": "SORT_DIRECTION_DESC",
            "company_id": company_id,
            "is_sell_services": False,
            "is_super_econom_enabled": False,
            "is_global_seller": True,
            "return_total_items": True,
            "offset": 0,
            "limit": 100,
            "cursor": cursor,
        }

    @staticmethod
    def _verify_product_company(product: Mapping[str, Any], company_id: str) -> None:
        observed = product.get("company_id")
        if str(observed) != company_id:
            raise CompanyMismatch("Ozon scan product company does not match selected shop")

    @staticmethod
    def _payload(response: OzonResponse | Mapping[str, Any]) -> Mapping[str, Any]:
        if isinstance(response, OzonResponse):
            return response.payload
        return response

    @staticmethod
    def _parse_product(product: Mapping[str, Any]) -> list[ProductError]:
        part_item = product.get("part_item") or {}
        category_texts = (product.get("part_category") or {}).get("texts") or {}
        errors = (product.get("part_errors") or {}).get("errors") or []
        discovered_at = datetime.now(timezone.utc)
        return [
            ProductError(
                shop_id=0,
                item_id=str(product.get("item_id", "")),
                offer_id=str(part_item.get("offer_id", "")),
                current_name=str(part_item.get("name", "")),
                chinese_category=str(category_texts.get("category_name", "")),
                error_code=str(error.get("code", "")),
                attribute_id=(
                    str(error["attribute_id"])
                    if error.get("attribute_id") is not None
                    else None
                ),
                attribute_name=(
                    str((error.get("texts") or {})["attribute_name"])
                    if (error.get("texts") or {}).get("attribute_name") is not None
                    else None
                ),
                description=str((error.get("texts") or {}).get("description", "")),
                discovered_at=discovered_at,
            )
            for error in errors
        ]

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
    _AGGREGATE_PARTS = ("part_item", "part_category", "part_errors")

    def __init__(self, transport: OzonTransport) -> None:
        self._transport = transport

    async def scan(self, *, company_id: str) -> AsyncIterator[ProductError]:
        cursor = ""
        seen_cursors: set[str] = set()
        while True:
            response = await self._transport.post_list_by_filter(
                self._request_body(company_id=company_id, cursor=cursor), company_id=company_id
            )
            payload = self._payload(response)
            products = payload.get("products") or []
            if not products:
                return

            for product in products:
                self._verify_product_company(product, company_id)
                for error in self._parse_product(product):
                    yield error

            next_cursor = str(payload.get("cursor") or "")
            if not next_cursor:
                return
            if next_cursor in seen_cursors:
                raise CursorLoopError("Ozon product scan returned a repeated cursor")
            seen_cursors.add(next_cursor)
            cursor = next_cursor

    def _request_body(self, *, company_id: str, cursor: str) -> dict[str, Any]:
        return {
            "company_id": company_id,
            "filter": {"visibility": "VALIDATION_STATE_FAIL"},
            "limit": 100,
            "cursor": cursor,
            "with": list(self._AGGREGATE_PARTS),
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
                    str(error["attribute_name"])
                    if error.get("attribute_name") is not None
                    else None
                ),
                description=str(error.get("description", "")),
                discovered_at=discovered_at,
            )
            for error in errors
        ]

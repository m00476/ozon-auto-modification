"""Strict normalization for official Seller API product error responses."""

from typing import Protocol

from ozon_repair.seller_api.models import (
    OfficialScanBatch,
    ShadowError,
    ShadowProduct,
)


class SellerApiScanProtocolError(RuntimeError):
    """The list/detail responses cannot be safely reconciled."""


class SellerApiReadClient(Protocol):
    async def list_products(self, *, limit: int, last_id: str) -> dict[str, object]: ...

    async def info_products(self, offer_ids: tuple[str, ...]) -> dict[str, object]: ...


class OfficialProductScanner:
    def __init__(self, client: SellerApiReadClient) -> None:
        self._client = client

    async def scan(self, *, limit: int) -> OfficialScanBatch:
        if not 1 <= limit <= 100:
            raise ValueError("Seller API shadow limit must be between 1 and 100")

        selected: list[tuple[str, str]] = []
        product_ids: set[str] = set()
        offer_ids: set[str] = set()
        list_responses: list[dict[str, object]] = []
        cursor = ""
        seen_cursors: set[str] = set()
        has_next_page = False

        while len(selected) < limit:
            remaining = limit - len(selected)
            response = await self._client.list_products(limit=remaining, last_id=cursor)
            list_responses.append(response)
            items, next_cursor = self._list_page(response)
            page_had_unselected_items = len(items) > remaining
            for item in items:
                product_id = self._identifier(item.get("product_id"))
                offer_id = self._identifier(item.get("offer_id"))
                if product_id in product_ids or offer_id in offer_ids:
                    raise SellerApiScanProtocolError(
                        "Seller API list contains a duplicate product identifier"
                    )
                product_ids.add(product_id)
                offer_ids.add(offer_id)
                if len(selected) < limit:
                    selected.append((product_id, offer_id))

            if len(selected) >= limit:
                has_next_page = bool(next_cursor) or page_had_unselected_items
                break
            if not next_cursor:
                break
            if next_cursor in seen_cursors:
                raise SellerApiScanProtocolError(
                    "Seller API list returned a repeated pagination cursor"
                )
            seen_cursors.add(next_cursor)
            cursor = next_cursor

        requested_offers = tuple(offer_id for _, offer_id in selected)
        info_responses: list[dict[str, object]] = []
        details_by_offer: dict[str, dict[str, object]] = {}
        for start in range(0, len(requested_offers), 100):
            chunk = requested_offers[start : start + 100]
            response = await self._client.info_products(chunk)
            info_responses.append(response)
            for detail in self._detail_items(response):
                offer_id = self._identifier(detail.get("offer_id"))
                if offer_id in details_by_offer:
                    raise SellerApiScanProtocolError(
                        "Seller API details contain a duplicate offer identifier"
                    )
                details_by_offer[offer_id] = detail

        if set(requested_offers) != set(details_by_offer):
            raise SellerApiScanProtocolError(
                "Seller API list and detail offer sets do not match"
            )

        products: list[ShadowProduct] = []
        explicit_error_items = 0
        status_fallback_items = 0
        total_error_count = 0
        for product_id, offer_id in selected:
            detail = details_by_offer[offer_id]
            errors = self._explicit_errors(detail)
            if errors:
                explicit_error_items += 1
                total_error_count += len(errors)
                normalized_errors = tuple(
                    self._normalize_error(error, position)
                    for position, error in enumerate(errors, start=1)
                )
                source = "errors"
            else:
                status_fallback_items += 1
                normalized_errors = (self._normalize_status(detail.get("statuses")),)
                source = "statuses"
            products.append(
                ShadowProduct(
                    product_id=product_id,
                    offer_id=offer_id,
                    name=self._optional_text(detail.get("name")) or "",
                    sku=self._optional_text(detail.get("sku")),
                    description_category_id=self._optional_text(
                        detail.get("description_category_id")
                    ),
                    type_id=self._optional_text(detail.get("type_id")),
                    error_source=source,
                    errors=normalized_errors,
                )
            )

        return OfficialScanBatch(
            products=tuple(products),
            list_item_count=len(selected),
            info_item_count=len(details_by_offer),
            explicit_error_item_count=explicit_error_items,
            status_fallback_item_count=status_fallback_items,
            total_error_count=total_error_count,
            has_next_page=has_next_page,
            raw_responses={"list": list_responses, "info": info_responses},
        )

    @classmethod
    def _list_page(
        cls, response: dict[str, object]
    ) -> tuple[list[dict[str, object]], str]:
        result = response.get("result")
        if not isinstance(result, dict) or not isinstance(result.get("items"), list):
            raise SellerApiScanProtocolError("Seller API list response has no items")
        items = result["items"]
        if not all(isinstance(item, dict) for item in items):
            raise SellerApiScanProtocolError("Seller API list items must be objects")
        return items, cls._optional_text(result.get("last_id")) or ""  # type: ignore[return-value]

    @staticmethod
    def _detail_items(response: dict[str, object]) -> list[dict[str, object]]:
        items = response.get("items")
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise SellerApiScanProtocolError("Seller API detail response has no items")
        return items  # type: ignore[return-value]

    @staticmethod
    def _explicit_errors(detail: dict[str, object]) -> list[dict[str, object]]:
        errors = detail.get("errors", [])
        if not isinstance(errors, list) or not all(isinstance(error, dict) for error in errors):
            raise SellerApiScanProtocolError("Seller API product errors must be objects")
        return errors  # type: ignore[return-value]

    @classmethod
    def _normalize_error(
        cls, error: dict[str, object], position: int
    ) -> ShadowError:
        return ShadowError(
            position=position,
            source="errors",
            code=cls._optional_text(error.get("code")),
            field=cls._optional_text(error.get("field")),
            attribute_id=cls._optional_text(error.get("attribute_id")),
            message=cls._optional_text(error.get("message")),
            short_description=cls._optional_text(error.get("short_description")),
        )

    @classmethod
    def _normalize_status(cls, value: object) -> ShadowError:
        status = value if isinstance(value, dict) else {}
        return ShadowError(
            position=1,
            source="statuses",
            status=cls._optional_text(status.get("status")),
            status_failed=cls._optional_bool(status.get("status_failed")),
            moderate_status=cls._optional_text(status.get("moderate_status")),
            validation_status=cls._optional_text(status.get("validation_status")),
            status_name=cls._optional_text(status.get("status_name")),
            status_description=cls._optional_text(status.get("status_description")),
            status_tooltip=cls._optional_text(status.get("status_tooltip")),
        )

    @staticmethod
    def _identifier(value: object) -> str:
        if value is None or isinstance(value, bool):
            raise SellerApiScanProtocolError(
                "Seller API product identifier is missing"
            )
        normalized = str(value).strip()
        if not normalized:
            raise SellerApiScanProtocolError(
                "Seller API product identifier is missing"
            )
        return normalized

    @staticmethod
    def _optional_text(value: object) -> str | None:
        if value is None or isinstance(value, bool):
            return None
        if not isinstance(value, (str, int, float)):
            return None
        normalized = str(value).strip()
        return normalized or None

    @staticmethod
    def _optional_bool(value: object) -> bool | None:
        if isinstance(value, bool):
            return value
        if value in (0, 1):
            return bool(value)
        return None

"""Immutable records for official Seller API shadow scans."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class SellerApiCredentials:
    client_id: str = field(repr=False)
    api_key: str = field(repr=False)


@dataclass(frozen=True)
class ShadowError:
    position: int
    source: str
    code: str | None = None
    field: str | None = None
    attribute_id: str | None = None
    message: str | None = None
    short_description: str | None = None
    status: str | None = None
    status_failed: bool | None = None
    moderate_status: str | None = None
    validation_status: str | None = None
    status_name: str | None = None
    status_description: str | None = None
    status_tooltip: str | None = None


@dataclass(frozen=True)
class ShadowProduct:
    product_id: str
    offer_id: str
    name: str
    sku: str | None
    description_category_id: str | None
    type_id: str | None
    error_source: str
    errors: tuple[ShadowError, ...]


@dataclass(frozen=True)
class OfficialScanBatch:
    products: tuple[ShadowProduct, ...]
    list_item_count: int
    info_item_count: int
    explicit_error_item_count: int
    status_fallback_item_count: int
    total_error_count: int
    has_next_page: bool
    raw_responses: dict[str, object] = field(repr=False)

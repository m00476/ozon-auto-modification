"""Immutable evidence and evaluation records for Seller error contract discovery."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal


class ComparisonResult(StrEnum):
    MATCHED = "matched"
    MISMATCH = "mismatch"
    PAGE_MISSING = "page_missing"
    RESPONSE_MISSING = "response_missing"


@dataclass(frozen=True)
class ResponseCandidate:
    item_id: str
    offer_id: str
    error_text: str
    response_method: str
    response_path: str
    response_field_path: str
    error_code: str | None = None
    attribute_id: str | None = None
    error_field: str | None = None


@dataclass(frozen=True)
class PageErrorEvidence:
    item_id: str
    offer_id: str
    visible_error_texts: tuple[str, ...]


@dataclass(frozen=True)
class DiscoverySample:
    sample_order: int
    item_id: str
    offer_id: str
    response_method: str
    response_path: str
    response_field_path: str
    interface_error_text: str
    page_error_text: str | None
    comparison_result: ComparisonResult
    error_code: str | None = None
    attribute_id: str | None = None
    error_field: str | None = None


@dataclass(frozen=True)
class ContractEvaluation:
    state: Literal["validated", "rejected", "insufficient_samples"]
    valid_sample_count: int
    matched_count: int
    mismatch_count: int
    missing_count: int
    method: str | None = None
    path: str | None = None
    field_path: str | None = None
    fingerprint_sha256: str | None = None

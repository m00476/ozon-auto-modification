"""Pure evaluation helpers for fail-closed Seller error contract discovery."""

import hashlib
import json
import re
import unicodedata
from collections.abc import Iterable
from typing import Literal

from ozon_repair.error_contract.models import (
    ComparisonResult,
    ContractEvaluation,
    DiscoverySample,
)

_WHITESPACE = re.compile(r"\s+")
_NUMERIC_PATH_SEGMENT = re.compile(r"(?<=/)\d+(?=/|$)")


def normalize_error_text(text: str) -> str:
    """Apply Unicode compatibility normalization and collapse whitespace."""

    return _WHITESPACE.sub(" ", unicodedata.normalize("NFKC", text).strip())


def contains_title_keyword(text: str) -> bool:
    """Return whether the complete normalized error text names title or name."""

    normalized = normalize_error_text(text)
    return "名称" in normalized or "标题" in normalized


def template_response_path(path: str) -> str:
    """Remove query data and template only all-numeric URL path segments."""

    path_without_query = path.split("?", 1)[0].split("#", 1)[0]
    return _NUMERIC_PATH_SEGMENT.sub("{id}", path_without_query)


def template_json_path(path: str) -> str:
    """Template numeric JSON array indexes without changing field names."""

    templated: list[str] = []
    quote: str | None = None
    escaped = False
    index = 0
    while index < len(path):
        character = path[index]
        if quote is not None:
            templated.append(character)
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == quote:
                quote = None
            index += 1
            continue

        if character in ("'", '"'):
            quote = character
            templated.append(character)
            index += 1
            continue

        if character == "[":
            closing = index + 1
            while closing < len(path) and path[closing].isdigit():
                closing += 1
            if closing > index + 1 and closing < len(path) and path[closing] == "]":
                templated.append("[*]")
                index = closing + 1
                continue

        templated.append(character)
        index += 1

    if quote is not None:
        return path
    return "".join(templated)


def _actual_comparison(sample: DiscoverySample) -> tuple[ComparisonResult, str, str]:
    interface_text = normalize_error_text(sample.interface_error_text)
    page_text = normalize_error_text(sample.page_error_text or "")
    if not interface_text:
        result = ComparisonResult.RESPONSE_MISSING
    elif not page_text:
        result = ComparisonResult.PAGE_MISSING
    elif interface_text == page_text:
        result = ComparisonResult.MATCHED
    else:
        result = ComparisonResult.MISMATCH
    return result, interface_text, page_text


def _has_duplicate_or_invalid_identity(samples: tuple[DiscoverySample, ...]) -> bool:
    expected_orders = set(range(1, len(samples) + 1))
    orders = {sample.sample_order for sample in samples}
    if any(
        not value.strip()
        for sample in samples
        for value in (
            sample.item_id,
            sample.offer_id,
            sample.response_method,
            sample.response_path,
            sample.response_field_path,
        )
    ):
        return True
    identities = [
        (sample.item_id.strip(), normalize_error_text(sample.interface_error_text))
        for sample in samples
    ]
    return orders != expected_orders or len(identities) != len(set(identities))


def _fingerprint(
    samples: tuple[DiscoverySample, ...], method: str, path: str, field_path: str
) -> str:
    evidence = []
    for sample in samples:
        _, interface_text, page_text = _actual_comparison(sample)
        evidence.append(
            {
                "attribute_id": sample.attribute_id,
                "error_code": sample.error_code,
                "error_field": sample.error_field,
                "interface_error_text": interface_text,
                "item_id": sample.item_id.strip(),
                "offer_id": sample.offer_id.strip(),
                "page_error_text": page_text,
            }
        )
    evidence.sort(
        key=lambda entry: (
            entry["item_id"],
            entry["offer_id"],
            entry["interface_error_text"],
            entry["page_error_text"],
            entry["error_code"] or "",
            entry["attribute_id"] or "",
            entry["error_field"] or "",
        )
    )
    canonical = json.dumps(
        {
            "contract": {"field_path": field_path, "method": method, "path": path},
            "evidence": evidence,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def evaluate_contract(
    samples: Iterable[DiscoverySample], requested_samples: int
) -> ContractEvaluation:
    """Recompute evidence comparisons and evaluate a strict 30-sample contract."""

    sample_tuple = tuple(samples)
    comparisons = [_actual_comparison(sample) for sample in sample_tuple]
    matched_count = sum(result is ComparisonResult.MATCHED for result, _, _ in comparisons)
    mismatch_count = sum(result is ComparisonResult.MISMATCH for result, _, _ in comparisons)
    missing_count = sum(
        result in (ComparisonResult.PAGE_MISSING, ComparisonResult.RESPONSE_MISSING)
        for result, _, _ in comparisons
    )

    methods = {sample.response_method.strip().upper() for sample in sample_tuple}
    paths = {template_response_path(sample.response_path.strip()) for sample in sample_tuple}
    field_paths = {
        template_json_path(sample.response_field_path.strip()) for sample in sample_tuple
    }
    consistent_contract = not sample_tuple or (
        len(methods) == len(paths) == len(field_paths) == 1
        and "" not in methods
        and "" not in paths
        and "" not in field_paths
    )
    method = next(iter(methods)) if len(methods) == 1 else None
    path = next(iter(paths)) if len(paths) == 1 else None
    field_path = next(iter(field_paths)) if len(field_paths) == 1 else None

    invalid_count = (
        requested_samples != 30
        or len(sample_tuple) > requested_samples
        or len(sample_tuple) > 30
    )
    semantic_anomaly = any(
        result is not ComparisonResult.MATCHED or not contains_title_keyword(interface_text)
        for result, interface_text, _ in comparisons
    )
    rejected = (
        invalid_count
        or _has_duplicate_or_invalid_identity(sample_tuple)
        or semantic_anomaly
        or not consistent_contract
    )

    state: Literal["validated", "rejected", "insufficient_samples"]
    fingerprint_sha256 = None
    if rejected:
        state = "rejected"
    elif requested_samples == 30 and len(sample_tuple) == 30:
        state = "validated"
        assert method is not None and path is not None and field_path is not None
        fingerprint_sha256 = _fingerprint(sample_tuple, method, path, field_path)
    else:
        state = "insufficient_samples"

    return ContractEvaluation(
        state=state,
        valid_sample_count=matched_count + mismatch_count,
        matched_count=matched_count,
        mismatch_count=mismatch_count,
        missing_count=missing_count,
        method=method,
        path=path,
        field_path=field_path,
        fingerprint_sha256=fingerprint_sha256,
    )

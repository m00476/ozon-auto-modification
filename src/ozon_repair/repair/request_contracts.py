"""Fail-closed parsing for Ozon page-generated title requests."""

import copy
import json
from dataclasses import dataclass
from typing import Any

from ozon_repair.repair.contract_evidence import (
    ContractEvidenceError,
    summarize_payload_structure,
)


class ContractMismatch(ContractEvidenceError):
    """The captured request cannot be proven to be a name-only edit."""


@dataclass(frozen=True)
class PatchedRequest:
    payload: dict[str, Any]
    changed_paths: tuple[str, ...]


def _title_mismatch(
    message: str,
    payload: object,
    *,
    expected_count: int | None = None,
    observed_count: int | None = None,
) -> ContractMismatch:
    evidence = summarize_payload_structure(payload).to_evidence()
    if expected_count is not None:
        evidence["expected_count"] = expected_count
    if observed_count is not None:
        evidence["observed_count"] = observed_count
    return ContractMismatch(
        message,
        reason_code="title_structure_mismatch",
        evidence=evidence,
    )


def validate_title_request(payload: object, *, expected: str) -> tuple[str, ...]:
    """Return the path of one exact ``name`` value or fail closed."""
    if not isinstance(payload, dict):
        raise _title_mismatch("request payload is not an object", payload)
    matches: list[str] = []

    def visit(value: object, path: str) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                child = f"{path}.{key}" if path else str(key)
                if child == "data.values":
                    if not isinstance(item, str):
                        raise _title_mismatch(
                            "data.values is not serialized JSON", payload
                        )
                    try:
                        decoded = json.loads(item)
                    except json.JSONDecodeError as error:
                        raise _title_mismatch(
                            "data.values is invalid JSON", payload
                        ) from error
                    visit(decoded, "data.values.$json")
                elif key == "name" and item == expected:
                    matches.append(child)
                else:
                    visit(item, child)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                visit(item, f"{path}[{index}]")

    visit(payload, "")
    if len(matches) != 1:
        raise _title_mismatch(
            f"expected one title value, found {len(matches)}",
            payload,
            expected_count=1,
            observed_count=len(matches),
        )
    return tuple(matches)


def patch_title_request(
    payload: object,
    *,
    expected: str,
    proposed: str,
) -> PatchedRequest:
    """Return a deep-copied payload with exactly one matching ``name`` changed."""
    if not isinstance(payload, dict):
        raise _title_mismatch("request payload is not an object", payload)
    if not proposed.strip():
        raise _title_mismatch("proposed title is blank", payload)

    matches: list[str] = []

    def patch(value: object, path: str) -> object:
        if isinstance(value, dict):
            result: dict[str, object] = {}
            for key, item in value.items():
                child = f"{path}.{key}" if path else str(key)
                if child == "data.values":
                    if not isinstance(item, str):
                        raise _title_mismatch(
                            "data.values is not serialized JSON", payload
                        )
                    try:
                        decoded = json.loads(item)
                    except json.JSONDecodeError as error:
                        raise _title_mismatch(
                            "data.values is invalid JSON", payload
                        ) from error
                    patched_json = patch(decoded, "data.values.$json")
                    result[key] = json.dumps(
                        patched_json,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                elif key == "name" and item == expected:
                    matches.append(child)
                    result[key] = proposed
                else:
                    result[key] = patch(item, child)
            return result
        if isinstance(value, list):
            return [
                patch(item, f"{path}[{index}]")
                for index, item in enumerate(value)
            ]
        return copy.deepcopy(value)

    patched = patch(payload, "")
    if len(matches) != 1:
        raise _title_mismatch(
            f"expected one original name, found {len(matches)}",
            payload,
            expected_count=1,
            observed_count=len(matches),
        )
    if not isinstance(patched, dict):  # pragma: no cover - guarded above
        raise _title_mismatch("request payload changed type", payload)
    return PatchedRequest(patched, tuple(matches))

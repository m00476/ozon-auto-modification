"""Fail-closed parsing for Ozon page-generated title requests."""

import copy
import json
from dataclasses import dataclass
from typing import Any


class ContractMismatch(RuntimeError):
    """The captured request cannot be proven to be a name-only edit."""


@dataclass(frozen=True)
class PatchedRequest:
    payload: dict[str, Any]
    changed_paths: tuple[str, ...]


def validate_title_request(payload: object, *, expected: str) -> tuple[str, ...]:
    """Return the path of one exact ``name`` value or fail closed."""
    if not isinstance(payload, dict):
        raise ContractMismatch("request payload is not an object")
    matches: list[str] = []

    def visit(value: object, path: str) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                child = f"{path}.{key}" if path else str(key)
                if child == "data.values":
                    if not isinstance(item, str):
                        raise ContractMismatch("data.values is not serialized JSON")
                    try:
                        decoded = json.loads(item)
                    except json.JSONDecodeError as error:
                        raise ContractMismatch("data.values is invalid JSON") from error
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
        raise ContractMismatch(f"expected one title value, found {len(matches)}")
    return tuple(matches)


def patch_title_request(
    payload: object,
    *,
    expected: str,
    proposed: str,
) -> PatchedRequest:
    """Return a deep-copied payload with exactly one matching ``name`` changed."""
    if not isinstance(payload, dict):
        raise ContractMismatch("request payload is not an object")
    if not proposed.strip():
        raise ContractMismatch("proposed title is blank")

    matches: list[str] = []

    def patch(value: object, path: str) -> object:
        if isinstance(value, dict):
            result: dict[str, object] = {}
            for key, item in value.items():
                child = f"{path}.{key}" if path else str(key)
                if child == "data.values":
                    if not isinstance(item, str):
                        raise ContractMismatch("data.values is not serialized JSON")
                    try:
                        decoded = json.loads(item)
                    except json.JSONDecodeError as error:
                        raise ContractMismatch("data.values is invalid JSON") from error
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
        raise ContractMismatch(f"expected one original name, found {len(matches)}")
    if not isinstance(patched, dict):  # pragma: no cover - guarded above
        raise ContractMismatch("request payload changed type")
    return PatchedRequest(patched, tuple(matches))

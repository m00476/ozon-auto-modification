"""Value-free evidence for Seller request contract failures."""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass

_BANNED_KEY_PARTS = ("cookie", "authorization", "token", "csrf", "password")


@dataclass(frozen=True)
class PayloadStructureSummary:
    """A deterministic request shape that cannot reproduce scalar values."""

    kind: str
    keys: tuple[str, ...]
    title_paths: tuple[str, ...]
    structure_sha256: str

    def to_evidence(self) -> dict[str, object]:
        return {
            "payload_kind": self.kind,
            "payload_keys": list(self.keys),
            "title_paths": list(self.title_paths),
            "structure_sha256": self.structure_sha256,
        }


class ContractEvidenceError(RuntimeError):
    """A contract error with fixed, value-free diagnostic evidence."""

    def __init__(
        self,
        message: str,
        *,
        reason_code: str = "contract_mismatch",
        evidence: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.evidence = {**dict(evidence or {}), "reason_code": reason_code}


def is_sensitive_key(key: object) -> bool:
    normalized = str(key).casefold()
    return any(part in normalized for part in _BANNED_KEY_PARTS)


def summarize_payload_structure(payload: object) -> PayloadStructureSummary:
    """Describe keys, title paths, and scalar types without retaining values."""

    keys: set[str] = set()
    title_paths: set[str] = set()

    def shape(value: object, path: str) -> object:
        if isinstance(value, dict):
            fields: dict[str, object] = {}
            for raw_key in sorted(value, key=lambda item: str(item)):
                key = str(raw_key)
                if is_sensitive_key(key):
                    continue
                item = value[raw_key]
                keys.add(key)
                child = f"{path}.{key}" if path else key
                if child == "data.values" and isinstance(item, str):
                    try:
                        decoded = json.loads(item)
                    except json.JSONDecodeError:
                        fields[key] = "string"
                    else:
                        fields[key] = {
                            "type": "serialized_json",
                            "value": shape(decoded, "data.values.$json"),
                        }
                else:
                    if key.casefold() in {"name", "title"} and isinstance(item, str):
                        title_paths.add(child)
                    fields[key] = shape(item, child)
            return {"type": "object", "fields": fields}
        if isinstance(value, list):
            return {
                "type": "list",
                "items": [shape(item, f"{path}[{index}]") for index, item in enumerate(value)],
            }
        if value is None:
            return "null"
        if isinstance(value, bool):
            return "boolean"
        if isinstance(value, int):
            return "integer"
        if isinstance(value, float):
            return "number"
        if isinstance(value, str):
            return "string"
        return "unknown"

    structure = shape(payload, "")
    canonical = json.dumps(
        structure,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    if isinstance(payload, dict):
        kind = "object"
    elif isinstance(payload, list):
        kind = "list"
    else:
        kind = "unparsed"
    return PayloadStructureSummary(
        kind=kind,
        keys=tuple(sorted(keys)),
        title_paths=tuple(sorted(title_paths)),
        structure_sha256=hashlib.sha256(canonical).hexdigest(),
    )

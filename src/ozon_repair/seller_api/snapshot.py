"""Canonical, recursively redacted storage for Seller API response evidence."""

import hashlib
import json
import re
from collections.abc import Iterable

from ozon_repair.security.redaction import redact

_SENSITIVE_KEY_PARTS = (
    "apikey",
    "authorization",
    "cookie",
    "token",
    "password",
    "secret",
    "email",
)


def sanitize_snapshot(
    value: object, *, known_secrets: Iterable[str] = ()
) -> tuple[object, str, str]:
    """Return safe JSON data, canonical JSON text, and its SHA-256 digest."""

    safe = _sanitize(value, tuple(known_secrets))
    canonical_json = json.dumps(
        safe,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    digest = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()
    return safe, canonical_json, digest


def _sanitize(value: object, known_secrets: tuple[str, ...]) -> object:
    if isinstance(value, dict):
        result: dict[str, object] = {}
        for key, item in value.items():
            text_key = str(key)
            normalized_key = re.sub(r"[^a-z0-9]", "", text_key.casefold())
            if any(part in normalized_key for part in _SENSITIVE_KEY_PARTS):
                continue
            result[text_key] = _sanitize(item, known_secrets)
        return result
    if isinstance(value, (list, tuple)):
        return [_sanitize(item, known_secrets) for item in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(redact(str(value), known_secrets=known_secrets))

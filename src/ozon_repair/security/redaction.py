"""Redact credential-bearing values before any local presentation or logging."""

import re
from collections.abc import Iterable

_REDACTED = "[REDACTED]"
_PATTERNS = (
    re.compile(r"(?i)(cookie\s*:\s*)[^\r\n]+"),
    re.compile(r"(?i)(authorization\s*:\s*)[^\r\n]+"),
    re.compile(r"(?i)((?:__secure-)?(?:access|refresh)-token\s*[=:]\s*)[^\s;,&]+"),
    re.compile(r"(?i)((?:api[_-]?key|x-api-key)\s*[=:]\s*)[^\s;,&]+"),
)
_EMAIL = re.compile(r"\b([A-Za-z0-9._%+-]+)@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")


def redact(value: object, *, known_secrets: Iterable[str] = ()) -> object:
    """Return a safe representation without credentials or email local parts."""
    if isinstance(value, dict):
        return {key: redact(item, known_secrets=known_secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item, known_secrets=known_secrets) for item in value]
    cleaned = str(value)
    for secret in known_secrets:
        if secret:
            cleaned = cleaned.replace(secret, _REDACTED)
    for pattern in _PATTERNS:
        cleaned = pattern.sub(r"\1" + _REDACTED, cleaned)
    return _EMAIL.sub(lambda match: f"{_REDACTED}@{match.group(2)}", cleaned)

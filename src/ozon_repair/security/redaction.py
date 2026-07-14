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


def redact(value: str, *, known_secrets: Iterable[str] = ()) -> str:
    """Return a safe representation without credentials or email local parts."""
    cleaned = value
    for secret in known_secrets:
        if secret:
            cleaned = cleaned.replace(secret, _REDACTED)
    for pattern in _PATTERNS:
        cleaned = pattern.sub(r"\1" + _REDACTED, cleaned)
    return _EMAIL.sub(lambda match: f"{_REDACTED}@{match.group(2)}", cleaned)

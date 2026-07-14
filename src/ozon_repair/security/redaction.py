"""Redact credential-bearing values before any local presentation or logging."""

import logging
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


class Redactor:
    """One injected redaction policy for logs and local responses."""

    def __init__(self, known_secrets: Iterable[str] = ()) -> None:
        self._known_secrets = tuple(known_secrets)

    def redact(self, value: object) -> object:
        return redact(value, known_secrets=self._known_secrets)


class RedactingFilter(logging.Filter):
    def __init__(self, redactor: Redactor) -> None:
        super().__init__()
        self._redactor = redactor

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = self._redactor.redact(record.getMessage())
        record.args = ()
        return True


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

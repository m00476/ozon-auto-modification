"""Bounded extraction of complete title-error evidence from Seller JSON."""

import base64
import binascii
import json
import re
from dataclasses import dataclass

from ozon_repair.error_contract.evaluator import (
    contains_title_keyword,
    normalize_error_text,
)
from ozon_repair.error_contract.models import ResponseCandidate

_IDENTIFIER_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_KEY_SEPARATOR = re.compile(r"[^a-z0-9]+")
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_BEARER_CREDENTIAL = re.compile(r"(?:^|\s)bearer\s+\S+", re.IGNORECASE)
_JWT_CANDIDATE = re.compile(
    r"(?<![A-Za-z0-9_-])([A-Za-z0-9_-]{8,})\.([A-Za-z0-9_-]{8,})\."
    r"([A-Za-z0-9_-]{8,})"
    r"(?![A-Za-z0-9_-])"
)
_SK_CREDENTIAL = re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{8,}", re.IGNORECASE)
_API_KEY_CREDENTIAL = re.compile(r"\bapi[\s_-]*key\s*[:=]\s*\S+", re.IGNORECASE)

_ITEM_ALIASES = ("item_id", "itemId", "product_id", "productId")
_OFFER_ALIASES = ("offer_id", "offerId", "offer_id_display")
_ERROR_CODE_ALIASES = ("code",)
_ATTRIBUTE_ALIASES = ("attribute_id", "attributeId")
_ERROR_FIELD_ALIASES = ("field", "error_field")
_ERROR_TEXT_KEYS = frozenset(
    {
        "description",
        "issue",
        "message",
        "reason",
        "short_description",
        "text",
        "tooltip",
    }
)
_IDENTITY_KEYS = frozenset((*_ITEM_ALIASES, *_OFFER_ALIASES))
_METADATA_KEYS = frozenset(
    (*_ERROR_CODE_ALIASES, *_ATTRIBUTE_ALIASES, *_ERROR_FIELD_ALIASES)
)
_NON_TEXT_KEYS = _IDENTITY_KEYS | _METADATA_KEYS
_ERROR_SCOPE_WORDS = frozenset(
    {
        "error",
        "errors",
        "issue",
        "issues",
        "mismatch",
        "mismatches",
        "validation",
        "validations",
        "violation",
        "violations",
    }
)
_SENSITIVE_KEYS = frozenset(
    {
        "cookie",
        "authorization",
        "accesstoken",
        "refreshtoken",
        "csrf",
        "apikey",
        "securetoken",
        "password",
        "passwd",
        "clientsecret",
        "idtoken",
        "sessiontoken",
        "email",
        "phone",
    }
)
_SENSITIVE_KEY_WORDS = frozenset(
    {"apikey", "authorization", "cookie", "csrf", "passwd", "password", "secret"}
)
_SENSITIVE_KEY_PAIRS = frozenset(
    {
        ("access", "token"),
        ("api", "key"),
        ("id", "token"),
        ("refresh", "token"),
        ("secure", "token"),
        ("session", "token"),
    }
)
_ERROR_CONTAINER_END_WORDS = frozenset(
    {
        "error",
        "errors",
        "issue",
        "issues",
        "mismatch",
        "mismatches",
        "validation",
        "violation",
        "violations",
    }
)


class EvidenceExtractionError(RuntimeError):
    """Raised when evidence cannot be extracted within safe bounds."""


@dataclass(frozen=True)
class _Metadata:
    error_code: str | None = None
    attribute_id: str | None = None
    error_field: str | None = None


class TitleErrorEvidenceExtractor:
    """Extract title-related error strings without retaining the source payload."""

    def __init__(self, max_depth: int = 20, max_nodes: int = 50_000) -> None:
        self._max_depth = max_depth
        self._max_nodes = max_nodes

    def extract(
        self, payload: object, *, method: str, path: str
    ) -> tuple[ResponseCandidate, ...]:
        """Return deterministic, deduplicated title-error evidence."""

        response_method = method.strip().upper()
        response_path = path.strip()
        if not response_method or not response_path:
            raise EvidenceExtractionError("Response method and path must be non-empty")

        candidates: list[ResponseCandidate] = []
        seen: set[tuple[str, str]] = set()
        visited_nodes = 0

        def walk(
            value: object,
            *,
            depth: int,
            field_path: str,
            scope: tuple[str, str] | None,
            metadata: _Metadata,
            source_key: str | None,
            in_error_scope: bool,
        ) -> None:
            nonlocal visited_nodes
            if depth > self._max_depth:
                raise EvidenceExtractionError("Evidence traversal depth limit exceeded")
            visited_nodes += 1
            if visited_nodes > self._max_nodes:
                raise EvidenceExtractionError("Evidence traversal node limit exceeded")

            if isinstance(value, dict):
                current_scope = _scope_for_dict(value, scope)
                current_in_error_scope = in_error_scope or _is_structured_error_object(
                    value
                )
                current_metadata = (
                    _metadata_for_dict(value, metadata)
                    if current_in_error_scope
                    else metadata
                )
                keys = sorted(key for key in value if isinstance(key, str))
                for key in keys:
                    if _is_sensitive_key(key):
                        continue
                    walk(
                        value[key],
                        depth=depth + 1,
                        field_path=_append_key(field_path, key),
                        scope=current_scope,
                        metadata=current_metadata,
                        source_key=key,
                        in_error_scope=current_in_error_scope or _is_error_scope_key(key),
                    )
                return

            if isinstance(value, list):
                for index, child in enumerate(value):
                    walk(
                        child,
                        depth=depth + 1,
                        field_path=f"{field_path}[{index}]",
                        scope=scope,
                        metadata=metadata,
                        source_key=None,
                        in_error_scope=in_error_scope,
                    )
                return

            if (
                not in_error_scope
                or not isinstance(value, str)
                or source_key in _NON_TEXT_KEYS
                or scope is None
            ):
                return

            error_text = normalize_error_text(value)
            if (
                not error_text
                or _is_sensitive_candidate_text(error_text)
                or not contains_title_keyword(error_text)
            ):
                return
            item_id, offer_id = scope
            deduplication_key = (item_id, error_text)
            if deduplication_key in seen:
                return
            seen.add(deduplication_key)
            candidates.append(
                ResponseCandidate(
                    item_id=item_id,
                    offer_id=offer_id,
                    error_text=error_text,
                    response_method=response_method,
                    response_path=response_path,
                    response_field_path=field_path,
                    error_code=metadata.error_code,
                    attribute_id=metadata.attribute_id,
                    error_field=metadata.error_field,
                )
            )

        walk(
            payload,
            depth=0,
            field_path="$",
            scope=None,
            metadata=_Metadata(),
            source_key=None,
            in_error_scope=False,
        )
        candidates.sort(
            key=lambda candidate: (
                candidate.item_id,
                candidate.response_field_path,
                normalize_error_text(candidate.error_text),
            )
        )
        return tuple(candidates)


def _safe_scalar(value: object) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    normalized = str(value).strip()
    return normalized or None


def _first_safe_value(payload: dict[object, object], aliases: tuple[str, ...]) -> str | None:
    for alias in aliases:
        if alias in payload:
            value = _safe_scalar(payload[alias])
            if value is not None:
                return value
    return None


def _scope_for_dict(
    payload: dict[object, object], inherited: tuple[str, str] | None
) -> tuple[str, str] | None:
    if not any(key in payload for key in _IDENTITY_KEYS):
        return inherited
    item_id = _first_safe_value(payload, _ITEM_ALIASES)
    offer_id = _first_safe_value(payload, _OFFER_ALIASES)
    if item_id is None or offer_id is None:
        return None
    return item_id, offer_id


def _metadata_for_dict(payload: dict[object, object], inherited: _Metadata) -> _Metadata:
    if not any(key in payload for key in _METADATA_KEYS):
        return inherited
    return _Metadata(
        error_code=_first_safe_value(payload, _ERROR_CODE_ALIASES),
        attribute_id=_first_safe_value(payload, _ATTRIBUTE_ALIASES),
        error_field=_first_safe_value(payload, _ERROR_FIELD_ALIASES),
    )


def _is_structured_error_object(payload: dict[object, object]) -> bool:
    has_safe_metadata = any(
        _first_safe_value(payload, aliases) is not None
        for aliases in (
            _ERROR_CODE_ALIASES,
            _ATTRIBUTE_ALIASES,
            _ERROR_FIELD_ALIASES,
        )
    )
    has_controlled_text = any(
        key in payload and isinstance(payload[key], str) and bool(payload[key].strip())
        for key in _ERROR_TEXT_KEYS
    )
    return has_safe_metadata and has_controlled_text


def _is_sensitive_key(key: str) -> bool:
    normalized = _KEY_SEPARATOR.sub("", key.lower())
    words = _key_words(key)
    if words and words[-1] in _ERROR_CONTAINER_END_WORDS:
        return False
    adjacent_pairs = set(zip(words, words[1:], strict=False))
    return (
        normalized in _SENSITIVE_KEYS
        or any(word in _SENSITIVE_KEY_WORDS for word in words)
        or bool(adjacent_pairs & _SENSITIVE_KEY_PAIRS)
    )


def _is_error_scope_key(key: str) -> bool:
    return any(word in _ERROR_SCOPE_WORDS for word in _key_words(key))


def _key_words(key: str) -> tuple[str, ...]:
    separated = _CAMEL_BOUNDARY.sub("_", key)
    return tuple(
        word.lower() for word in re.split(r"[^A-Za-z0-9]+", separated) if word
    )


def _is_sensitive_candidate_text(value: str) -> bool:
    obvious_non_jwt_credential = any(
        pattern.search(value)
        for pattern in (
            _BEARER_CREDENTIAL,
            _SK_CREDENTIAL,
            _API_KEY_CREDENTIAL,
        )
    )
    return obvious_non_jwt_credential or _contains_valid_jwt(value)


def _contains_valid_jwt(value: str) -> bool:
    for match in _JWT_CANDIDATE.finditer(value):
        header = _decode_jwt_json_object(match.group(1))
        payload = _decode_jwt_json_object(match.group(2))
        if header is not None and "alg" in header and payload is not None:
            return True
    return False


def _decode_jwt_json_object(segment: str) -> dict[str, object] | None:
    padding = "=" * (-len(segment) % 4)
    try:
        decoded = base64.urlsafe_b64decode(segment + padding).decode("utf-8")
        value = json.loads(decoded)
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _append_key(path: str, key: str) -> str:
    if _IDENTIFIER_KEY.fullmatch(key):
        return f"{path}.{key}"
    quoted_key = json.dumps(key, ensure_ascii=False)
    return f"{path}[{quoted_key}]"

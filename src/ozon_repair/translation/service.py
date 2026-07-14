"""Validated Chinese-category to Russian-title translation pipeline."""

import math
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from ozon_repair.translation.providers import TranslationProvider

_CJK_PATTERN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_CONTROL_PATTERN = re.compile(r"[\x00-\x1f\x7f-\x9f]")


class TranslationRejected(ValueError):
    """A translation cannot safely be used as an Ozon title candidate."""


@dataclass(frozen=True)
class TranslationResult:
    text: str
    provider: str
    approval_state: str
    vocabulary_version: str | None


@dataclass(frozen=True)
class TranslationEntry:
    normalized_chinese: str
    russian_text: str
    provider: str
    approval_state: str
    vocabulary_version: str | None
    created_at: datetime


class TranslationCache(Protocol):
    def get_vocabulary(self, normalized_chinese: str) -> TranslationEntry | None: ...

    def get_cache(self, normalized_chinese: str) -> TranslationEntry | None: ...

    def store(self, record: TranslationEntry) -> None: ...

    def count_unique(self) -> int: ...

    def count_created_on(self, day: str) -> int: ...


def normalize_chinese(value: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", value)).strip()


def validate_russian(value: str) -> str:
    normalized = " ".join(value.split())
    if not normalized:
        raise TranslationRejected("empty")
    if _CJK_PATTERN.search(normalized):
        raise TranslationRejected("contains_chinese")
    if _CONTROL_PATTERN.search(value):
        raise TranslationRejected("contains_control_character")
    return normalized


class TranslationService:
    def __init__(
        self,
        *,
        repository: TranslationCache,
        primary: TranslationProvider,
        backup: TranslationProvider,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._repository = repository
        self._primary = primary
        self._backup = backup
        self._now = now or (lambda: datetime.now(UTC))

    async def translate(self, chinese_category: str) -> TranslationResult:
        normalized = normalize_chinese(chinese_category)
        if not normalized:
            raise TranslationRejected("empty_source")

        vocabulary = self._repository.get_vocabulary(normalized)
        if vocabulary is not None:
            return self._result(vocabulary)
        cached = self._repository.get_cache(normalized)
        if cached is not None:
            return self._result(cached)

        translated, provider = await self._translate_with_fallback(normalized)
        text = validate_russian(translated)
        current_time = self._now()
        approval_state = self._approval_state(current_time)
        entry = TranslationEntry(
            normalized_chinese=normalized,
            russian_text=text,
            provider=provider,
            approval_state=approval_state,
            vocabulary_version=None,
            created_at=current_time,
        )
        self._repository.store(entry)
        return self._result(entry)

    async def _translate_with_fallback(self, text: str) -> tuple[str, str]:
        try:
            return await self._primary.translate(text, "ZH", "RU"), self._primary.name
        except TranslationRejected:
            raise
        except Exception:
            try:
                return await self._backup.translate(text, "zh-CN", "ru"), self._backup.name
            except Exception as error:
                raise TranslationRejected("providers_unavailable") from error

    def _approval_state(self, current_time: datetime) -> str:
        existing_unique = self._repository.count_unique()
        if existing_unique < 30:
            return "pending_review"
        daily_existing = self._repository.count_created_on(current_time.date().isoformat())
        if daily_existing < 5:
            return "pending_review"
        current_required = max(5, math.ceil((daily_existing + 1) * 0.05))
        previous_required = max(5, math.ceil(daily_existing * 0.05))
        return "pending_review" if current_required > previous_required else "auto_approved"

    @staticmethod
    def _result(entry: TranslationEntry) -> TranslationResult:
        return TranslationResult(
            text=validate_russian(entry.russian_text),
            provider=entry.provider,
            approval_state=entry.approval_state,
            vocabulary_version=entry.vocabulary_version,
        )

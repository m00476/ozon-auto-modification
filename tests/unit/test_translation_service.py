import sqlite3
from datetime import UTC, datetime

import pytest

from ozon_repair.db import migrate
from ozon_repair.repositories.translations import StoredTranslation, TranslationRepository
from ozon_repair.translation.service import TranslationRejected, TranslationService


@pytest.mark.asyncio
async def test_approved_vocabulary_wins_without_api_call(translation_deps) -> None:
    translation_deps.repository.approve(
        "粉末喷涂设备", "Оборудование для порошковой окраски", vocabulary_version="v1"
    )

    result = await TranslationService(**translation_deps).translate("粉末喷涂设备")

    assert result.text == "Оборудование для порошковой окраски"
    assert result.provider == "vocabulary"
    assert translation_deps.primary.calls == 0
    assert translation_deps.backup.calls == 0


@pytest.mark.asyncio
async def test_normalized_valid_cache_wins_without_provider_call(translation_deps) -> None:
    translation_deps.repository.cache(
        "粉末 喷涂设备",
        "Оборудование",
        provider="deepl",
        approval_state="approved",
        vocabulary_version="v1",
    )

    result = await TranslationService(**translation_deps).translate("  粉末\u3000喷涂设备  ")

    assert result.text == "Оборудование"
    assert result.provider == "deepl"
    assert translation_deps.primary.calls == 0


@pytest.mark.asyncio
async def test_uses_google_when_deepl_is_unavailable(translation_deps) -> None:
    translation_deps.primary.error = TimeoutError("timed out")
    translation_deps.backup.return_value = "Порошковое оборудование"

    result = await TranslationService(**translation_deps).translate("粉末喷涂设备")

    assert result.text == "Порошковое оборудование"
    assert result.provider == "google"
    assert translation_deps.primary.calls == 1
    assert translation_deps.backup.calls == 1
    assert translation_deps.repository.records[0].approval_state == "pending_review"


@pytest.mark.asyncio
async def test_chinese_output_is_rejected(translation_deps) -> None:
    translation_deps.primary.return_value = "粉末喷涂设备"

    with pytest.raises(TranslationRejected, match="contains_chinese"):
        await TranslationService(**translation_deps).translate("粉末喷涂设备")


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["", "\n\t", "Название\x00"])
async def test_empty_or_control_character_output_is_rejected(translation_deps, value: str) -> None:
    translation_deps.primary.return_value = value

    with pytest.raises(TranslationRejected):
        await TranslationService(**translation_deps).translate("粉末喷涂设备")


@pytest.mark.asyncio
async def test_first_thirty_unique_translations_are_marked_for_review(translation_deps) -> None:
    service = TranslationService(**translation_deps)
    for number in range(30):
        await service.translate(f"分类 {number}")

    assert all(
        record.approval_state == "pending_review" for record in translation_deps.repository.records
    )


@pytest.mark.asyncio
async def test_sampling_marks_first_five_daily_new_terms_after_initial_gate(
    translation_deps,
) -> None:
    translation_deps.repository.unique_terms_seen = 30
    service = TranslationService(**translation_deps, now=lambda: datetime(2026, 7, 14, tzinfo=UTC))
    for number in range(5):
        await service.translate(f"分类 {number}")

    assert all(
        record.approval_state == "pending_review" for record in translation_deps.repository.records
    )


def test_sqlite_repository_persists_a_valid_cache_entry() -> None:
    connection = sqlite3.connect(":memory:")
    migrate(connection)
    repository = TranslationRepository(lambda: connection)
    entry = StoredTranslation(
        normalized_chinese="粉末喷涂设备",
        russian_text="Оборудование",
        provider="deepl",
        approval_state="pending_review",
        vocabulary_version=None,
        created_at=datetime(2026, 7, 14, tzinfo=UTC),
    )

    repository.store(entry)

    assert repository.get_cache("粉末喷涂设备") == entry


def test_sqlite_repository_returns_approved_vocabulary_entry() -> None:
    connection = sqlite3.connect(":memory:")
    migrate(connection)
    repository = TranslationRepository(lambda: connection)

    repository.approve("粉末喷涂设备", "Оборудование", vocabulary_version="v1")

    assert repository.get_vocabulary("粉末喷涂设备").provider == "vocabulary"

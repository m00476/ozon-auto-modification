import sqlite3
from datetime import UTC, datetime

import pytest

from ozon_repair.db import migrate
from ozon_repair.repositories.translations import (
    StoredTranslation,
    TranslationRepository,
    VocabularyConflict,
)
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


def test_strict_batch_inserts_vocabulary_and_returns_ids() -> None:
    connection = sqlite3.connect(":memory:")
    migrate(connection)
    repository = TranslationRepository(lambda: connection)

    ids = repository.approve_batch_strict(
        {"钱包": "Кошелек", "手机壳": "Чехол для телефона"},
        vocabulary_version="manual-v1",
        connection=connection,
    )

    rows = connection.execute(
        """SELECT id, normalized_chinese, russian_text, source, approval_state,
                  vocabulary_version, created_at, approved_at
           FROM translations ORDER BY normalized_chinese"""
    ).fetchall()
    assert ids == {row[1]: row[0] for row in rows}
    assert [(row[1], row[2], row[3], row[4], row[5]) for row in rows] == [
        ("手机壳", "Чехол для телефона", "vocabulary", "approved", "manual-v1"),
        ("钱包", "Кошелек", "vocabulary", "approved", "manual-v1"),
    ]
    assert rows[0][6] == rows[0][7] == rows[1][6] == rows[1][7]


def test_strict_batch_reuses_exact_matches_without_growing_count() -> None:
    connection = sqlite3.connect(":memory:")
    migrate(connection)
    repository = TranslationRepository(lambda: connection)
    entries = {"钱包": "Кошелек"}

    first_ids = repository.approve_batch_strict(
        entries, vocabulary_version="manual-v1", connection=connection
    )
    second_ids = repository.approve_batch_strict(
        entries, vocabulary_version="manual-v1", connection=connection
    )

    assert second_ids == first_ids
    assert connection.execute("SELECT count(*) FROM translations").fetchone()[0] == 1


def test_strict_batch_returns_mixed_existing_and_new_ids_in_key_order() -> None:
    connection = sqlite3.connect(":memory:")
    migrate(connection)
    repository = TranslationRepository(lambda: connection)
    repository.approve_batch_strict(
        {"钱包": "Кошелек"}, vocabulary_version="manual-v1", connection=connection
    )

    ids = repository.approve_batch_strict(
        {"安卓": "Android", "钱包": "Кошелек"},
        vocabulary_version="manual-v1",
        connection=connection,
    )

    assert list(ids) == ["安卓", "钱包"]


def test_strict_batch_russian_conflict_leaves_whole_batch_unchanged() -> None:
    connection = sqlite3.connect(":memory:")
    migrate(connection)
    repository = TranslationRepository(lambda: connection)
    repository.approve("钱包", "Сумка", vocabulary_version="manual-v1")

    with pytest.raises(VocabularyConflict, match="钱包"):
        repository.approve_batch_strict(
            {"安卓": "Android", "钱包": "Кошелек"},
            vocabulary_version="manual-v1",
            connection=connection,
        )

    assert connection.execute("SELECT count(*) FROM translations").fetchone()[0] == 1
    assert (
        connection.execute(
            "SELECT count(*) FROM translations WHERE normalized_chinese = '安卓'"
        ).fetchone()[0]
        == 0
    )


@pytest.mark.parametrize(
    ("source", "approval_state", "existing_version"),
    [
        ("deepl", "approved", "manual-v1"),
        ("vocabulary", "pending_review", "manual-v1"),
        ("vocabulary", "approved", "manual-v0"),
    ],
)
def test_strict_batch_rejects_metadata_conflicts(
    source: str, approval_state: str, existing_version: str
) -> None:
    connection = sqlite3.connect(":memory:")
    migrate(connection)
    repository = TranslationRepository(lambda: connection)
    connection.execute(
        """INSERT INTO translations
           (normalized_chinese, russian_text, source, approval_state,
            vocabulary_version, created_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        ("钱包", "Кошелек", source, approval_state, existing_version, "2026-07-15"),
    )

    with pytest.raises(VocabularyConflict, match="钱包"):
        repository.approve_batch_strict(
            {"钱包": "Кошелек"},
            vocabulary_version="manual-v1",
            connection=connection,
        )


def test_strict_batch_leaves_transaction_control_to_caller() -> None:
    connection = sqlite3.connect(":memory:")
    migrate(connection)
    repository = TranslationRepository(lambda: connection)
    connection.execute("BEGIN")

    repository.approve_batch_strict(
        {"钱包": "Кошелек"}, vocabulary_version="manual-v1", connection=connection
    )
    connection.rollback()

    assert connection.execute("SELECT count(*) FROM translations").fetchone()[0] == 0


def test_strict_batch_empty_mapping_does_not_write() -> None:
    connection = sqlite3.connect(":memory:")
    migrate(connection)
    repository = TranslationRepository(lambda: connection)
    changes_before = connection.total_changes

    assert (
        repository.approve_batch_strict(
            {}, vocabulary_version="manual-v1", connection=connection
        )
        == {}
    )
    assert connection.total_changes == changes_before
    assert not connection.in_transaction


def test_strict_batch_conflict_type_is_value_error() -> None:
    assert issubclass(VocabularyConflict, ValueError)

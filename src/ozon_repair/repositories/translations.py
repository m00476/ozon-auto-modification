"""Translation vocabulary persistence boundary."""

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime


@dataclass(frozen=True)
class StoredTranslation:
    normalized_chinese: str
    russian_text: str
    provider: str
    approval_state: str
    vocabulary_version: str | None
    created_at: datetime


class VocabularyConflict(ValueError):
    """Raised when an existing translation differs from strict vocabulary input."""


class TranslationRepository:
    def __init__(self, connection_factory: Callable[[], sqlite3.Connection]) -> None:
        self._connection_factory = connection_factory

    def get_vocabulary(self, normalized_chinese: str) -> StoredTranslation | None:
        return self._get_one(
            normalized_chinese,
            "source = 'vocabulary' AND approval_state = 'approved'",
        )

    def get_cache(self, normalized_chinese: str) -> StoredTranslation | None:
        return self._get_one(
            normalized_chinese,
            "approval_state NOT IN ('rejected', 'disabled')",
        )

    def store(self, record: StoredTranslation) -> None:
        connection = self._connection_factory()
        connection.execute(
            """INSERT INTO translations
            (normalized_chinese, russian_text, source, approval_state,
             vocabulary_version, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(normalized_chinese) DO NOTHING""",
            (
                record.normalized_chinese,
                record.russian_text,
                record.provider,
                record.approval_state,
                record.vocabulary_version,
                record.created_at.isoformat(),
            ),
        )
        connection.commit()

    def approve(self, chinese: str, russian: str, *, vocabulary_version: str) -> None:
        connection = self._connection_factory()
        connection.execute(
            """INSERT INTO translations
            (normalized_chinese, russian_text, source, approval_state,
             vocabulary_version, created_at, approved_at)
            VALUES (?, ?, 'vocabulary', 'approved', ?, ?, ?)
            ON CONFLICT(normalized_chinese) DO UPDATE SET
                russian_text = excluded.russian_text,
                source = excluded.source,
                approval_state = excluded.approval_state,
                vocabulary_version = excluded.vocabulary_version,
                approved_at = excluded.approved_at""",
            (
                chinese,
                russian,
                vocabulary_version,
                datetime.now(UTC).isoformat(),
                datetime.now(UTC).isoformat(),
            ),
        )
        connection.commit()

    def approve_batch_strict(
        self,
        entries: Mapping[str, str],
        *,
        vocabulary_version: str,
        connection: sqlite3.Connection,
    ) -> dict[str, int]:
        if not entries:
            return {}

        sorted_entries = sorted(entries.items())
        existing_rows = {
            normalized_chinese: connection.execute(
                """SELECT id, russian_text, source, approval_state, vocabulary_version
                   FROM translations WHERE normalized_chinese = ?""",
                (normalized_chinese,),
            ).fetchone()
            for normalized_chinese, _ in sorted_entries
        }

        translation_ids: dict[str, int] = {}
        for normalized_chinese, russian_text in sorted_entries:
            row = existing_rows[normalized_chinese]
            if row is None:
                continue
            if (row[1], row[2], row[3], row[4]) != (
                russian_text,
                "vocabulary",
                "approved",
                vocabulary_version,
            ):
                raise VocabularyConflict(f"Vocabulary conflict for {normalized_chinese}")
            translation_ids[normalized_chinese] = int(row[0])

        timestamp = datetime.now(UTC).isoformat()
        for normalized_chinese, russian_text in sorted_entries:
            if existing_rows[normalized_chinese] is not None:
                continue
            cursor = connection.execute(
                """INSERT INTO translations
                   (normalized_chinese, russian_text, source, approval_state,
                    vocabulary_version, created_at, approved_at)
                   VALUES (?, ?, 'vocabulary', 'approved', ?, ?, ?)""",
                (
                    normalized_chinese,
                    russian_text,
                    vocabulary_version,
                    timestamp,
                    timestamp,
                ),
            )
            translation_ids[normalized_chinese] = int(cursor.lastrowid)

        return {
            normalized_chinese: translation_ids[normalized_chinese]
            for normalized_chinese, _ in sorted_entries
        }

    def count_unique(self) -> int:
        connection = self._connection_factory()
        return int(connection.execute("SELECT count(*) FROM translations").fetchone()[0])

    def count_created_on(self, day: str) -> int:
        connection = self._connection_factory()
        return int(
            connection.execute(
                "SELECT count(*) FROM translations WHERE substr(created_at, 1, 10) = ?", (day,)
            ).fetchone()[0]
        )

    def _get_one(self, normalized_chinese: str, condition: str) -> StoredTranslation | None:
        connection = self._connection_factory()
        row = connection.execute(
            f"""SELECT normalized_chinese, russian_text, source, approval_state, vocabulary_version,
                       created_at
                FROM translations WHERE normalized_chinese = ? AND {condition}""",
            (normalized_chinese,),
        ).fetchone()
        if row is None:
            return None
        return StoredTranslation(
            normalized_chinese=row[0],
            russian_text=row[1],
            provider=row[2],
            approval_state=row[3],
            vocabulary_version=row[4],
            created_at=datetime.fromisoformat(row[5]),
        )

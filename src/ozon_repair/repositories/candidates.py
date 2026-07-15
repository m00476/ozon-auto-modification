"""Atomic persistence for local Ozon title candidates."""

import sqlite3
from collections import Counter
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime

from ozon_repair.candidates.service import (
    CandidateGenerationConflict,
    CandidateGenerationResult,
)
from ozon_repair.domain.models import ScanTarget, TaskStatus
from ozon_repair.repair.state_machine import transition
from ozon_repair.repositories.translations import TranslationRepository, VocabularyConflict
from ozon_repair.translation.service import (
    TranslationRejected,
    normalize_chinese,
    validate_russian,
)


@dataclass(frozen=True)
class _TaskCandidate:
    task_id: int
    item_id: str
    status: TaskStatus
    current_name: str
    chinese_category: str
    proposed_name: str
    proposed_name_before: str | None
    translation_id_before: int | None


class CandidateRepository:
    def __init__(self, connection_factory: Callable[[], sqlite3.Connection]) -> None:
        self._connection_factory = connection_factory

    def generate(
        self,
        target: ScanTarget,
        vocabulary: Mapping[str, str],
        *,
        vocabulary_version: str,
    ) -> CandidateGenerationResult:
        with closing(self._connection_factory()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            self._validate_target(connection, target)
            normalized_vocabulary = self._normalize_vocabulary(vocabulary)
            task_rows = connection.execute(
                """SELECT id, item_id, status, proposed_name, translation_id
                   FROM repair_tasks
                   WHERE shop_id = ? AND status IN (?, ?)
                   ORDER BY id""",
                (
                    target.shop_id,
                    TaskStatus.DISCOVERED,
                    TaskStatus.AWAITING_TRANSLATION,
                ),
            ).fetchall()
            if not task_rows:
                raise CandidateGenerationConflict("No eligible repair tasks")

            candidates = [
                self._candidate_for_task(
                    connection,
                    target.shop_id,
                    row,
                    normalized_vocabulary,
                )
                for row in task_rows
            ]
            used_vocabulary = {
                candidate.chinese_category: candidate.proposed_name for candidate in candidates
            }
            existing_translations = self._precheck_translations(
                connection,
                used_vocabulary,
                vocabulary_version,
            )
            self._precheck_task_candidates(candidates, existing_translations)

            try:
                translation_ids = TranslationRepository(
                    self._connection_factory
                ).approve_batch_strict(
                    used_vocabulary,
                    vocabulary_version=vocabulary_version,
                    connection=connection,
                )
            except VocabularyConflict as error:
                raise CandidateGenerationConflict(str(error)) from error

            created = 0
            reused = 0
            now = datetime.now(UTC).isoformat()
            for candidate in candidates:
                translation_id = translation_ids[candidate.chinese_category]
                if candidate.status is TaskStatus.AWAITING_TRANSLATION:
                    reused += 1
                    continue
                next_status = transition(
                    TaskStatus.DISCOVERED,
                    TaskStatus.AWAITING_TRANSLATION,
                )
                connection.execute(
                    """UPDATE repair_tasks
                       SET proposed_name = ?, translation_id = ?, status = ?, updated_at = ?
                       WHERE id = ?""",
                    (
                        candidate.proposed_name,
                        translation_id,
                        next_status,
                        now,
                        candidate.task_id,
                    ),
                )
                created += 1

            return CandidateGenerationResult(
                categories=len(used_vocabulary),
                tasks=len(candidates),
                created=created,
                reused=reused,
            )

    def preview(self, target: ScanTarget) -> dict[str, object]:
        with closing(self._connection_factory()) as connection, connection:
            connection.execute("BEGIN")
            self._validate_target(connection, target)
            rows = connection.execute(
                """SELECT task.id, task.item_id, task.proposed_name, task.translation_id,
                          task.status,
                          translation.normalized_chinese, translation.russian_text,
                          translation.source, translation.approval_state,
                          translation.vocabulary_version
                   FROM repair_tasks AS task
                   LEFT JOIN translations AS translation ON translation.id = task.translation_id
                   WHERE task.shop_id = ? AND task.status = ?
                   ORDER BY task.id""",
                (target.shop_id, TaskStatus.AWAITING_TRANSLATION),
            ).fetchall()
            tasks: list[dict[str, object]] = []
            versions: set[str] = set()
            for row in rows:
                if not row[2] or row[3] is None or row[5] is None:
                    raise CandidateGenerationConflict(
                        f"Invalid preview translation for task {row[0]}"
                    )
                current_name, chinese_category = self._snapshot_for_task(
                    connection,
                    target.shop_id,
                    row[1],
                )
                if (
                    chinese_category != row[5]
                    or row[2] != row[6]
                    or row[7] != "vocabulary"
                    or row[8] != "approved"
                    or not row[9]
                ):
                    raise CandidateGenerationConflict(
                        f"Invalid preview translation for task {row[0]}"
                    )
                tasks.append(
                    {
                        "task_id": row[0],
                        "item_id": row[1],
                        "current_name": current_name,
                        "chinese_category": chinese_category,
                        "proposed_name": row[2],
                        "status": row[4],
                    }
                )
                versions.add(row[9])

            if len(versions) > 1:
                raise CandidateGenerationConflict("Mixed preview vocabulary versions")

            counts = Counter((task["chinese_category"], task["proposed_name"]) for task in tasks)
            summary = [
                {
                    "chinese_category": category,
                    "proposed_name": proposed_name,
                    "task_count": count,
                }
                for (category, proposed_name), count in sorted(
                    counts.items(), key=lambda item: (-item[1], item[0][0], item[0][1])
                )
            ]
            return {
                "notice": "尚未批准提交",
                "vocabulary_version": next(iter(versions)) if len(versions) == 1 else None,
                "summary": summary,
                "tasks": tasks,
            }

    @staticmethod
    def _validate_target(connection: sqlite3.Connection, target: ScanTarget) -> None:
        account = connection.execute(
            "SELECT enabled FROM accounts WHERE id = ?",
            (target.account_id,),
        ).fetchone()
        if account is None or not account[0]:
            raise CandidateGenerationConflict("Account is missing or disabled")
        shop = connection.execute(
            "SELECT account_id, enabled FROM shops WHERE id = ?",
            (target.shop_id,),
        ).fetchone()
        if shop is None or not shop[1] or shop[0] != target.account_id:
            raise CandidateGenerationConflict(
                "Shop is missing, disabled, or owned by another account"
            )

    @staticmethod
    def _normalize_vocabulary(vocabulary: Mapping[str, str]) -> dict[str, str]:
        normalized: dict[str, str] = {}
        for chinese, russian in vocabulary.items():
            category = normalize_chinese(chinese)
            if not category or category in normalized:
                raise CandidateGenerationConflict("Vocabulary has an invalid normalized key")
            try:
                proposed_name = validate_russian(russian)
            except TranslationRejected as error:
                raise CandidateGenerationConflict(f"Invalid vocabulary for {category}") from error
            if not any("\u0400" <= character <= "\u04ff" for character in proposed_name):
                raise CandidateGenerationConflict(f"Vocabulary lacks Cyrillic for {category}")
            normalized[category] = proposed_name
        return normalized

    def _candidate_for_task(
        self,
        connection: sqlite3.Connection,
        shop_id: int,
        row: sqlite3.Row | tuple,
        vocabulary: Mapping[str, str],
    ) -> _TaskCandidate:
        current_name, category = self._snapshot_for_task(connection, shop_id, row[1])
        proposed_name = vocabulary.get(category)
        if proposed_name is None:
            raise CandidateGenerationConflict(f"Missing vocabulary for {category}")
        return _TaskCandidate(
            task_id=row[0],
            item_id=row[1],
            status=TaskStatus(row[2]),
            current_name=current_name,
            chinese_category=category,
            proposed_name=proposed_name,
            proposed_name_before=row[3],
            translation_id_before=row[4],
        )

    @staticmethod
    def _snapshot_for_task(
        connection: sqlite3.Connection,
        shop_id: int,
        item_id: str,
    ) -> tuple[str, str]:
        rows = connection.execute(
            """SELECT current_name, chinese_category FROM product_errors
               WHERE shop_id = ? AND item_id = ? ORDER BY id""",
            (shop_id, item_id),
        ).fetchall()
        if not rows:
            raise CandidateGenerationConflict(f"Missing product snapshot for {item_id}")
        snapshots = {(row[0], normalize_chinese(row[1])) for row in rows}
        if len(snapshots) != 1:
            raise CandidateGenerationConflict(f"Inconsistent product snapshots for {item_id}")
        current_name, category = snapshots.pop()
        if not current_name or not category:
            raise CandidateGenerationConflict(f"Empty product snapshot for {item_id}")
        return current_name, category

    @staticmethod
    def _precheck_translations(
        connection: sqlite3.Connection,
        vocabulary: Mapping[str, str],
        vocabulary_version: str,
    ) -> dict[str, int]:
        existing: dict[str, int] = {}
        for category, proposed_name in vocabulary.items():
            row = connection.execute(
                """SELECT id, russian_text, source, approval_state, vocabulary_version
                   FROM translations WHERE normalized_chinese = ?""",
                (category,),
            ).fetchone()
            if row is None:
                continue
            if (row[1], row[2], row[3], row[4]) != (
                proposed_name,
                "vocabulary",
                "approved",
                vocabulary_version,
            ):
                raise CandidateGenerationConflict(f"Translation conflict for {category}")
            existing[category] = row[0]
        return existing

    @staticmethod
    def _precheck_task_candidates(
        candidates: list[_TaskCandidate],
        existing_translations: Mapping[str, int],
    ) -> None:
        for candidate in candidates:
            if candidate.status is TaskStatus.DISCOVERED:
                if (
                    candidate.proposed_name_before is not None
                    or candidate.translation_id_before is not None
                ):
                    raise CandidateGenerationConflict(
                        f"Discovered task {candidate.task_id} already has a candidate"
                    )
                continue
            expected_id = existing_translations.get(candidate.chinese_category)
            if (
                expected_id is None
                or candidate.proposed_name_before != candidate.proposed_name
                or candidate.translation_id_before != expected_id
            ):
                raise CandidateGenerationConflict(
                    f"Awaiting task {candidate.task_id} has a conflicting candidate"
                )

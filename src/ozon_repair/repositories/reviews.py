"""Atomic persistence for deterministic local candidate review batches."""

import hashlib
import json
import sqlite3
from collections import defaultdict
from collections.abc import Callable
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import UTC, datetime

from ozon_repair.domain.models import ScanTarget, TaskStatus
from ozon_repair.reviews.service import (
    SAMPLE_POLICY_VERSION,
    CandidateReviewConflict,
    PreparedReview,
    ReviewSample,
)
from ozon_repair.translation.service import normalize_chinese


@dataclass(frozen=True)
class _ReviewCandidate:
    task_id: int
    item_id: str
    current_name: str
    chinese_category: str
    proposed_name: str
    translation_id: int
    vocabulary_version: str


class CandidateReviewRepository:
    def __init__(
        self,
        connection_factory: Callable[[], sqlite3.Connection],
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._connection_factory = connection_factory
        self._clock = clock or (lambda: datetime.now(UTC))

    def prepare(self, target: ScanTarget) -> PreparedReview:
        with closing(self._connection_factory()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                self._validate_target(connection, target)
                candidates, vocabulary_version = self._audit_candidates(connection, target)
                digest = self._digest(candidates)
                row = connection.execute(
                    """SELECT id FROM candidate_review_batches
                       WHERE shop_id = ? AND candidate_digest = ?
                         AND sample_policy_version = ?""",
                    (target.shop_id, digest, SAMPLE_POLICY_VERSION),
                ).fetchone()
                if row is None:
                    cursor = connection.execute(
                        """INSERT INTO candidate_review_batches
                           (account_id, shop_id, vocabulary_version,
                            sample_policy_version, task_count, candidate_digest,
                            status, created_at)
                           VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)""",
                        (
                            target.account_id,
                            target.shop_id,
                            vocabulary_version,
                            SAMPLE_POLICY_VERSION,
                            len(candidates),
                            digest,
                            self._clock().isoformat(),
                        ),
                    )
                    batch_id = int(cursor.lastrowid)
                    for sample_order, candidate in enumerate(
                        self._select_samples(candidates), start=1
                    ):
                        connection.execute(
                            """INSERT INTO candidate_review_samples
                               (batch_id, task_id, sample_order, chinese_category,
                                current_name, proposed_name)
                               VALUES (?, ?, ?, ?, ?, ?)""",
                            (
                                batch_id,
                                candidate.task_id,
                                sample_order,
                                candidate.chinese_category,
                                candidate.current_name,
                                candidate.proposed_name,
                            ),
                        )
                else:
                    batch_id = int(row[0])
                prepared = self._load_prepared(connection, target, batch_id)
                connection.commit()
                return prepared
            except Exception:
                connection.rollback()
                raise

    def get(self, target: ScanTarget, batch_id: int) -> PreparedReview:
        with closing(self._connection_factory()) as connection:
            connection.execute("BEGIN")
            self._validate_target(connection, target)
            return self._load_prepared(connection, target, batch_id)

    @staticmethod
    def _validate_target(connection: sqlite3.Connection, target: ScanTarget) -> None:
        account = connection.execute(
            "SELECT enabled FROM accounts WHERE id = ?", (target.account_id,)
        ).fetchone()
        if account is None or not account[0]:
            raise CandidateReviewConflict("Account is missing or disabled")
        shop = connection.execute(
            "SELECT account_id, enabled FROM shops WHERE id = ?", (target.shop_id,)
        ).fetchone()
        if shop is None or not shop[1] or shop[0] != target.account_id:
            raise CandidateReviewConflict(
                "Shop is missing, disabled, or owned by another account"
            )

    def _audit_candidates(
        self, connection: sqlite3.Connection, target: ScanTarget
    ) -> tuple[list[_ReviewCandidate], str]:
        rows = connection.execute(
            """SELECT id, item_id, proposed_name, translation_id
               FROM repair_tasks
               WHERE shop_id = ? AND status = ?
               ORDER BY id""",
            (target.shop_id, TaskStatus.AWAITING_TRANSLATION),
        ).fetchall()
        if not rows:
            raise CandidateReviewConflict("No reviewable candidate tasks")

        candidates: list[_ReviewCandidate] = []
        versions: set[str] = set()
        for row in rows:
            task_id, item_id, proposed_name, translation_id = row
            if not proposed_name or translation_id is None:
                raise CandidateReviewConflict(
                    f"Invalid candidate translation for task {task_id}"
                )
            translation = connection.execute(
                """SELECT normalized_chinese, russian_text, source,
                          approval_state, vocabulary_version
                   FROM translations WHERE id = ?""",
                (translation_id,),
            ).fetchone()
            if translation is None:
                raise CandidateReviewConflict(
                    f"Invalid candidate translation for task {task_id}"
                )
            category = normalize_chinese(translation[0])
            version = translation[4]
            if (
                not category
                or proposed_name != translation[1]
                or translation[2] != "vocabulary"
                or translation[3] != "approved"
                or not version
            ):
                raise CandidateReviewConflict(
                    f"Invalid candidate translation for task {task_id}"
                )
            current_name, snapshot_category = self._snapshot_for_task(
                connection, target.shop_id, item_id
            )
            if snapshot_category != category:
                raise CandidateReviewConflict(
                    f"Invalid candidate translation for task {task_id}"
                )
            versions.add(version)
            candidates.append(
                _ReviewCandidate(
                    task_id=int(task_id),
                    item_id=item_id,
                    current_name=current_name,
                    chinese_category=category,
                    proposed_name=proposed_name,
                    translation_id=int(translation_id),
                    vocabulary_version=version,
                )
            )
        if len(versions) != 1:
            raise CandidateReviewConflict("Mixed candidate vocabulary versions")
        return candidates, versions.pop()

    @staticmethod
    def _snapshot_for_task(
        connection: sqlite3.Connection, shop_id: int, item_id: str
    ) -> tuple[str, str]:
        rows = connection.execute(
            """SELECT current_name, chinese_category FROM product_errors
               WHERE shop_id = ? AND item_id = ? ORDER BY id""",
            (shop_id, item_id),
        ).fetchall()
        if not rows:
            raise CandidateReviewConflict(f"Missing product snapshot for {item_id}")
        snapshots = {(row[0], normalize_chinese(row[1])) for row in rows}
        if len(snapshots) != 1:
            raise CandidateReviewConflict(f"Inconsistent product snapshots for {item_id}")
        current_name, category = snapshots.pop()
        if not current_name or not category:
            raise CandidateReviewConflict(f"Empty product snapshot for {item_id}")
        return current_name, category

    @staticmethod
    def _digest(candidates: list[_ReviewCandidate]) -> str:
        payload = json.dumps(
            [asdict(candidate) for candidate in candidates],
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    @staticmethod
    def _select_samples(candidates: list[_ReviewCandidate]) -> list[_ReviewCandidate]:
        groups: dict[str, list[_ReviewCandidate]] = defaultdict(list)
        for candidate in candidates:
            groups[candidate.chinese_category].append(candidate)

        selected: list[_ReviewCandidate] = []
        for category in sorted(groups):
            group = sorted(groups[category], key=lambda candidate: candidate.task_id)
            indexes = [0]
            if category == "圣诞装饰品":
                indexes.extend([(len(group) - 1) // 2, len(group) - 1])
            seen: set[int] = set()
            for index in indexes:
                candidate = group[index]
                if candidate.task_id not in seen:
                    selected.append(candidate)
                    seen.add(candidate.task_id)
        return selected

    @staticmethod
    def _load_prepared(
        connection: sqlite3.Connection, target: ScanTarget, batch_id: int
    ) -> PreparedReview:
        row = connection.execute(
            """SELECT id, status, task_count, vocabulary_version,
                      sample_policy_version, candidate_digest, reviewer_name, approved_at
               FROM candidate_review_batches
               WHERE id = ? AND account_id = ? AND shop_id = ?""",
            (batch_id, target.account_id, target.shop_id),
        ).fetchone()
        if row is None:
            raise CandidateReviewConflict("Review batch was not found for target")
        sample_rows = connection.execute(
            """SELECT sample.task_id, task.item_id, sample.current_name,
                      sample.chinese_category, sample.proposed_name,
                      sample.sample_order, sample.confirmed_at
               FROM candidate_review_samples AS sample
               JOIN repair_tasks AS task ON task.id = sample.task_id
               WHERE sample.batch_id = ? ORDER BY sample.sample_order""",
            (batch_id,),
        ).fetchall()
        return PreparedReview(
            batch_id=int(row[0]),
            status=row[1],
            task_count=int(row[2]),
            vocabulary_version=row[3],
            sample_policy_version=row[4],
            candidate_digest=row[5],
            reviewer_name=row[6],
            approved_at=row[7],
            samples=tuple(
                ReviewSample(
                    task_id=int(sample[0]),
                    item_id=sample[1],
                    current_name=sample[2],
                    chinese_category=sample[3],
                    proposed_name=sample[4],
                    sample_order=int(sample[5]),
                    confirmed_at=sample[6],
                )
                for sample in sample_rows
            ),
        )

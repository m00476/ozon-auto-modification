"""Atomic persistence for fail-closed Ozon submission runs."""

import hashlib
import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime

from ozon_repair.domain.models import ScanTarget, TaskStatus
from ozon_repair.repair.diagnostic_acceptance import contract_acknowledgements
from ozon_repair.submissions.models import (
    SubmissionBatchPreview,
    SubmissionCandidate,
    SubmissionDiagnosticPreview,
    SubmissionItem,
    SubmissionItemState,
    SubmissionPhase,
    SubmissionRun,
    SubmissionRunDetail,
    SubmissionState,
)
from ozon_repair.translation.service import normalize_chinese


class SubmissionConflict(RuntimeError):
    """The approved snapshot or persistent submission state is no longer safe."""


class SubmissionRepository:
    def __init__(
        self,
        connection_factory: Callable[[], sqlite3.Connection],
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._connection_factory = connection_factory
        self._clock = clock or (lambda: datetime.now(UTC))

    def preview_batch(
        self,
        target: ScanTarget,
        review_batch_id: int,
        *,
        limit: int,
    ) -> SubmissionBatchPreview:
        with closing(self._connection_factory()) as connection:
            connection.execute("BEGIN")
            return self._preview_batch_in_transaction(
                connection, target, review_batch_id, limit=limit
            )

    def preview_three_item_pilot(
        self,
        target: ScanTarget,
        review_batch_id: int,
    ) -> SubmissionBatchPreview:
        with closing(self._connection_factory()) as connection:
            connection.execute("BEGIN")
            return self._preview_fixed_batch_in_transaction(
                connection,
                target,
                review_batch_id,
                exact_limit=3,
            )

    def preview_single_diagnostic(
        self,
        target: ScanTarget,
        review_batch_id: int,
    ) -> SubmissionDiagnosticPreview:
        with closing(self._connection_factory()) as connection:
            connection.execute("BEGIN")
            return self._preview_single_diagnostic_in_transaction(
                connection, target, review_batch_id
            )

    def _preview_single_diagnostic_in_transaction(
        self,
        connection: sqlite3.Connection,
        target: ScanTarget,
        review_batch_id: int,
    ) -> SubmissionDiagnosticPreview:
        self._validate_target(connection, target)
        batch = self._approved_batch(connection, target, review_batch_id)
        canonical = self._canonical_approved_candidates(
            connection, target, review_batch_id, batch
        )
        candidate = next(
            (candidate for candidate in canonical if candidate["eligible"]),
            None,
        )
        if candidate is None:
            raise SubmissionConflict("No approved ready task remains")
        selected = SubmissionCandidate(
            position=1,
            task_id=int(candidate["task_id"]),
            item_id=str(candidate["item_id"]),
            offer_id=str(candidate["offer_id"]),
            original_name=str(candidate["current_name"]),
            proposed_name=str(candidate["proposed_name"]),
        )
        return SubmissionDiagnosticPreview(
            account_id=target.account_id,
            shop_id=target.shop_id,
            review_batch_id=review_batch_id,
            approved_digest=str(batch[4]),
            selection_digest=self._selection_digest((selected,)),
            candidate=selected,
        )

    def _preview_batch_in_transaction(
        self,
        connection: sqlite3.Connection,
        target: ScanTarget,
        review_batch_id: int,
        *,
        limit: int,
    ) -> SubmissionBatchPreview:
        if limit != 10:
            raise SubmissionConflict("Live batch limit must be exactly 10")
        return self._preview_fixed_batch_in_transaction(
            connection,
            target,
            review_batch_id,
            exact_limit=10,
        )

    def _preview_fixed_batch_in_transaction(
        self,
        connection: sqlite3.Connection,
        target: ScanTarget,
        review_batch_id: int,
        *,
        exact_limit: int,
    ) -> SubmissionBatchPreview:
        self._validate_target(connection, target)
        batch = self._approved_batch(connection, target, review_batch_id)
        canonical = self._canonical_approved_candidates(
            connection, target, review_batch_id, batch
        )
        eligible = [candidate for candidate in canonical if candidate["eligible"]]
        if len(eligible) < exact_limit:
            raise SubmissionConflict(
                f"Fewer than {exact_limit} approved ready tasks remain"
            )
        items = tuple(
            SubmissionCandidate(
                position=position,
                task_id=int(candidate["task_id"]),
                item_id=str(candidate["item_id"]),
                offer_id=str(candidate["offer_id"]),
                original_name=str(candidate["current_name"]),
                proposed_name=str(candidate["proposed_name"]),
            )
            for position, candidate in enumerate(eligible[:exact_limit], start=1)
        )
        return SubmissionBatchPreview(
            account_id=target.account_id,
            shop_id=target.shop_id,
            review_batch_id=review_batch_id,
            limit=exact_limit,
            approved_digest=str(batch[4]),
            selection_digest=self._selection_digest(items),
            items=items,
        )

    @staticmethod
    def _approved_batch(
        connection: sqlite3.Connection,
        target: ScanTarget,
        review_batch_id: int,
    ) -> sqlite3.Row:
        batch = connection.execute(
            """SELECT account_id, shop_id, vocabulary_version, task_count,
                      candidate_digest, status, reviewer_name, approved_at
               FROM candidate_review_batches WHERE id=?""",
            (review_batch_id,),
        ).fetchone()
        if (
            batch is None
            or batch[0] != target.account_id
            or batch[1] != target.shop_id
            or batch[5] != "approved"
            or not batch[6]
            or not batch[7]
        ):
            raise SubmissionConflict("Review batch is not approved for this target")
        return batch

    def _canonical_approved_candidates(
        self,
        connection: sqlite3.Connection,
        target: ScanTarget,
        review_batch_id: int,
        batch: sqlite3.Row,
    ) -> list[dict[str, object]]:
        run = connection.execute(
            """SELECT id, candidate_digest,
                      (SELECT count(*) FROM submission_run_items WHERE run_id=sr.id)
               FROM submission_runs AS sr
               WHERE review_batch_id=? ORDER BY id LIMIT 1""",
            (review_batch_id,),
        ).fetchone()
        if run is None:
            candidates = self._audit_ready_candidates(
                connection, target, vocabulary_version=str(batch[2])
            )
            if len(candidates) != batch[3] or self._digest(candidates) != batch[4]:
                raise SubmissionConflict("Approved candidate batch changed before submission")
            return [{**candidate, "eligible": True} for candidate in candidates]
        if run[1] != batch[4] or run[2] != batch[3]:
            raise SubmissionConflict("Canonical approved snapshot is invalid")

        rows = connection.execute(
            """SELECT sri.task_id, sri.item_id, sri.offer_id, sri.original_name,
                      sri.proposed_name, rt.status, rt.attempts, rt.submitted_at,
                      rt.shop_id, rt.item_id, rt.original_name, rt.proposed_name,
                      rt.translation_id
               FROM submission_run_items AS sri
               JOIN repair_tasks AS rt ON rt.id=sri.task_id
               WHERE sri.run_id=? ORDER BY sri.position""",
            (run[0],),
        ).fetchall()
        candidates: list[dict[str, object]] = []
        for row in rows:
            (
                task_id,
                item_id,
                offer_id,
                original_name,
                proposed_name,
                status,
                attempts,
                submitted_at,
                shop_id,
                task_item_id,
                task_original_name,
                task_proposed_name,
                translation_id,
            ) = row
            if (
                shop_id != target.shop_id
                or task_item_id != item_id
                or task_original_name != original_name
                or task_proposed_name != proposed_name
                or translation_id is None
            ):
                raise SubmissionConflict("Canonical approved snapshot changed")
            translation = connection.execute(
                """SELECT normalized_chinese, russian_text, source, approval_state,
                          vocabulary_version FROM translations WHERE id=?""",
                (translation_id,),
            ).fetchone()
            if (
                translation is None
                or translation[1] != proposed_name
                or translation[2] != "vocabulary"
                or translation[3] != "approved"
                or translation[4] != batch[2]
            ):
                raise SubmissionConflict("Canonical approved snapshot changed")
            snapshots = {
                (snapshot[0], normalize_chinese(snapshot[1]), snapshot[2])
                for snapshot in connection.execute(
                    """SELECT current_name, chinese_category, offer_id
                       FROM product_errors WHERE shop_id=? AND item_id=? ORDER BY id""",
                    (target.shop_id, item_id),
                ).fetchall()
            }
            if len(snapshots) != 1:
                raise SubmissionConflict("Canonical approved snapshot changed")
            current_name, chinese_category, current_offer_id = snapshots.pop()
            if (
                current_name != original_name
                or current_offer_id != offer_id
                or normalize_chinese(translation[0]) != chinese_category
            ):
                raise SubmissionConflict("Canonical approved snapshot changed")
            candidates.append(
                {
                    "task_id": int(task_id),
                    "item_id": str(item_id),
                    "offer_id": str(offer_id),
                    "current_name": str(original_name),
                    "proposed_name": str(proposed_name),
                    "eligible": (
                        status == TaskStatus.READY
                        and attempts == 0
                        and submitted_at is None
                    ),
                }
            )
        return candidates

    @staticmethod
    def _selection_digest(items: tuple[SubmissionCandidate, ...]) -> str:
        payload = json.dumps(
            [
                {
                    "position": item.position,
                    "task_id": item.task_id,
                    "item_id": item.item_id,
                    "offer_id": item.offer_id,
                    "original_name": item.original_name,
                    "proposed_name": item.proposed_name,
                }
                for item in items
            ],
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def create_batch(
        self,
        target: ScanTarget,
        review_batch_id: int,
        *,
        limit: int,
        reviewer_name: str,
        expected_selection_digest: str,
    ) -> SubmissionRun:
        if limit != 10:
            raise SubmissionConflict("Live batch limit must be exactly 10")
        return self._create_fixed_batch(
            target,
            review_batch_id,
            exact_limit=10,
            reviewer_name=reviewer_name,
            expected_selection_digest=expected_selection_digest,
        )

    def create_three_item_pilot(
        self,
        target: ScanTarget,
        review_batch_id: int,
        *,
        reviewer_name: str,
        expected_selection_digest: str,
    ) -> SubmissionRun:
        return self._create_fixed_batch(
            target,
            review_batch_id,
            exact_limit=3,
            reviewer_name=reviewer_name,
            expected_selection_digest=expected_selection_digest,
        )

    def _create_fixed_batch(
        self,
        target: ScanTarget,
        review_batch_id: int,
        *,
        exact_limit: int,
        reviewer_name: str,
        expected_selection_digest: str,
    ) -> SubmissionRun:
        reviewer = " ".join(reviewer_name.split())
        if not reviewer or len(reviewer) > 128:
            raise SubmissionConflict("Batch confirmation reviewer is invalid")
        with closing(self._connection_factory()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                preview = self._preview_fixed_batch_in_transaction(
                    connection,
                    target,
                    review_batch_id,
                    exact_limit=exact_limit,
                )
                if preview.selection_digest != expected_selection_digest:
                    raise SubmissionConflict(
                        "Approved batch selection changed before start"
                    )
                now = self._clock().isoformat()
                cursor = connection.execute(
                    """INSERT INTO submission_runs
                       (review_batch_id, account_id, shop_id, candidate_digest,
                        state, canary_task_id, stop_requested, confirmed_by,
                        created_at, updated_at, canary_confirmed_at)
                       VALUES (?, ?, ?, ?, ?, NULL, 0, ?, ?, ?, ?)""",
                    (
                        review_batch_id,
                        target.account_id,
                        target.shop_id,
                        preview.selection_digest,
                        SubmissionState.RUNNING,
                        reviewer,
                        now,
                        now,
                        now,
                    ),
                )
                run_id = int(cursor.lastrowid)
                for item in preview.items:
                    connection.execute(
                        """INSERT INTO submission_run_items
                           (run_id, task_id, position, item_id, offer_id,
                            original_name, proposed_name, state)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            run_id,
                            item.task_id,
                            item.position,
                            item.item_id,
                            item.offer_id,
                            item.original_name,
                            item.proposed_name,
                            SubmissionItemState.PENDING,
                        ),
                    )
                connection.commit()
                return self._load_run(connection, run_id)
            except sqlite3.IntegrityError as error:
                connection.rollback()
                raise SubmissionConflict(
                    "A submission run already exists for this shop"
                ) from error
            except Exception:
                connection.rollback()
                raise

    def create_single_diagnostic(
        self,
        target: ScanTarget,
        review_batch_id: int,
        *,
        expected_task_id: int,
        expected_item_id: str,
        expected_selection_digest: str,
    ) -> SubmissionRun:
        with closing(self._connection_factory()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                preview = self._preview_single_diagnostic_in_transaction(
                    connection, target, review_batch_id
                )
                if (
                    preview.candidate.task_id != expected_task_id
                    or preview.candidate.item_id != expected_item_id
                    or preview.selection_digest != expected_selection_digest
                ):
                    raise SubmissionConflict(
                        "Approved diagnostic selection changed before start"
                    )
                now = self._clock().isoformat()
                cursor = connection.execute(
                    """INSERT INTO submission_runs
                       (review_batch_id, account_id, shop_id, candidate_digest,
                        state, canary_task_id, stop_requested,
                        created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)""",
                    (
                        review_batch_id,
                        target.account_id,
                        target.shop_id,
                        preview.selection_digest,
                        SubmissionState.CANARY_RUNNING,
                        preview.candidate.task_id,
                        now,
                        now,
                    ),
                )
                run_id = int(cursor.lastrowid)
                candidate = preview.candidate
                connection.execute(
                    """INSERT INTO submission_run_items
                       (run_id, task_id, position, item_id, offer_id,
                        original_name, proposed_name, state)
                       VALUES (?, ?, 1, ?, ?, ?, ?, ?)""",
                    (
                        run_id,
                        candidate.task_id,
                        candidate.item_id,
                        candidate.offer_id,
                        candidate.original_name,
                        candidate.proposed_name,
                        SubmissionItemState.PENDING,
                    ),
                )
                connection.commit()
                return self._load_run(connection, run_id)
            except sqlite3.IntegrityError as error:
                connection.rollback()
                raise SubmissionConflict(
                    "A submission run already exists for this shop"
                ) from error
            except Exception:
                connection.rollback()
                raise

    def create(self, target: ScanTarget, review_batch_id: int) -> SubmissionRun:
        with closing(self._connection_factory()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                self._validate_target(connection, target)
                batch = connection.execute(
                    """SELECT account_id, shop_id, vocabulary_version, task_count,
                              candidate_digest, status, reviewer_name, approved_at
                       FROM candidate_review_batches WHERE id=?""",
                    (review_batch_id,),
                ).fetchone()
                if (
                    batch is None
                    or batch[0] != target.account_id
                    or batch[1] != target.shop_id
                    or batch[5] != "approved"
                    or not batch[6]
                    or not batch[7]
                ):
                    raise SubmissionConflict("Review batch is not approved for this target")

                candidates = self._audit_ready_candidates(
                    connection, target, vocabulary_version=batch[2]
                )
                digest = self._digest(candidates)
                if len(candidates) != batch[3] or digest != batch[4]:
                    raise SubmissionConflict("Approved candidate batch changed before submission")

                now = self._clock().isoformat()
                try:
                    cursor = connection.execute(
                        """INSERT INTO submission_runs
                           (review_batch_id, account_id, shop_id, candidate_digest,
                            state, created_at, updated_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        (
                            review_batch_id,
                            target.account_id,
                            target.shop_id,
                            digest,
                            SubmissionState.CANARY_RUNNING,
                            now,
                            now,
                        ),
                    )
                except sqlite3.IntegrityError as error:
                    raise SubmissionConflict(
                        "A submission run already exists for this batch or shop"
                    ) from error
                run_id = int(cursor.lastrowid)
                for position, candidate in enumerate(candidates, start=1):
                    connection.execute(
                        """INSERT INTO submission_run_items
                           (run_id, task_id, position, item_id, offer_id,
                            original_name, proposed_name, state)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            run_id,
                            candidate["task_id"],
                            position,
                            candidate["item_id"],
                            candidate["offer_id"],
                            candidate["current_name"],
                            candidate["proposed_name"],
                            SubmissionItemState.PENDING,
                        ),
                    )
                connection.execute(
                    "UPDATE submission_runs SET canary_task_id=? WHERE id=?",
                    (candidates[0]["task_id"], run_id),
                )
                connection.commit()
                return self._load_run(connection, run_id)
            except Exception:
                connection.rollback()
                raise

    def claim_canary(self, run_id: int) -> SubmissionItem:
        return self._claim(run_id, canary=True)

    def claim_next(self, run_id: int) -> SubmissionItem | None:
        return self._claim(run_id, canary=False)

    def _claim(self, run_id: int, *, canary: bool) -> SubmissionItem | None:
        with closing(self._connection_factory()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                run = connection.execute(
                    "SELECT state, stop_requested FROM submission_runs WHERE id=?",
                    (run_id,),
                ).fetchone()
                expected = (
                    SubmissionState.CANARY_RUNNING if canary else SubmissionState.RUNNING
                )
                if run is None or run[0] != expected or run[1]:
                    raise SubmissionConflict("Submission run cannot claim another item")
                item = connection.execute(
                    """SELECT task_id FROM submission_run_items
                       WHERE run_id=? AND state=? AND position=?"""
                    if canary
                    else """SELECT task_id FROM submission_run_items
                             WHERE run_id=? AND state=? ORDER BY position LIMIT 1""",
                    (run_id, SubmissionItemState.PENDING, 1)
                    if canary
                    else (run_id, SubmissionItemState.PENDING),
                ).fetchone()
                if item is None:
                    if canary:
                        raise SubmissionConflict("Canary item is not available")
                    now = self._clock().isoformat()
                    connection.execute(
                        """UPDATE submission_runs
                           SET state=?, completed_at=?, updated_at=? WHERE id=?""",
                        (
                            self._completion_state(connection, run_id),
                            now,
                            now,
                            run_id,
                        ),
                    )
                    connection.commit()
                    return None

                now = self._clock().isoformat()
                task_id = int(item[0])
                cursor = connection.execute(
                    """UPDATE repair_tasks
                       SET status=?, attempts=attempts+1, updated_at=?
                       WHERE id=? AND status=? AND attempts=0
                         AND submitted_at IS NULL""",
                    (
                        TaskStatus.PROCESSING,
                        now,
                        task_id,
                        TaskStatus.READY,
                    ),
                )
                if cursor.rowcount != 1:
                    raise SubmissionConflict("Submission task is no longer claimable")
                cursor = connection.execute(
                    """UPDATE submission_run_items
                       SET state=?, phase=?, started_at=?
                       WHERE run_id=? AND task_id=? AND state=?""",
                    (
                        SubmissionItemState.PROCESSING,
                        SubmissionPhase.PREFLIGHT,
                        now,
                        run_id,
                        task_id,
                        SubmissionItemState.PENDING,
                    ),
                )
                if cursor.rowcount != 1:
                    raise SubmissionConflict("Submission item changed during claim")
                connection.commit()
                return self._load_item(connection, run_id, task_id)
            except Exception:
                connection.rollback()
                raise

    def record_draft_saved(
        self,
        run_id: int,
        task_id: int,
        evidence: dict[str, object],
    ) -> None:
        self._transition_phase(
            run_id,
            task_id,
            expected=SubmissionPhase.PREFLIGHT,
            target=SubmissionPhase.DRAFT_SAVED,
            timestamp_column="draft_saved_at",
            evidence_key="draft",
            evidence=evidence,
        )

    def record_submission_started(
        self,
        run_id: int,
        task_id: int,
        evidence: dict[str, object],
    ) -> None:
        self._transition_phase(
            run_id,
            task_id,
            expected=(SubmissionPhase.PREFLIGHT, SubmissionPhase.DRAFT_SAVED),
            target=SubmissionPhase.SUBMITTING,
            timestamp_column="submission_started_at",
            evidence_key="submission",
            evidence=evidence,
        )

    def record_diagnostic_evidence(
        self,
        run_id: int,
        task_id: int,
        evidence: dict[str, object],
    ) -> None:
        self._validate_evidence(evidence)
        with closing(self._connection_factory()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    """SELECT evidence_json FROM submission_run_items
                       WHERE run_id=? AND task_id=? AND state=? AND phase=?""",
                    (
                        run_id,
                        task_id,
                        SubmissionItemState.PROCESSING,
                        SubmissionPhase.SUBMITTING,
                    ),
                ).fetchone()
                if row is None:
                    raise SubmissionConflict(
                        "Submission diagnostic checkpoint is not available"
                    )
                merged = json.loads(row[0])
                if not isinstance(merged, dict):
                    raise SubmissionConflict("Submission evidence is invalid")
                merged["diagnostic"] = evidence
                cursor = connection.execute(
                    """UPDATE submission_run_items SET evidence_json=?
                       WHERE run_id=? AND task_id=? AND state=? AND phase=?""",
                    (
                        json.dumps(
                            merged,
                            ensure_ascii=False,
                            separators=(",", ":"),
                            sort_keys=True,
                        ),
                        run_id,
                        task_id,
                        SubmissionItemState.PROCESSING,
                        SubmissionPhase.SUBMITTING,
                    ),
                )
                if cursor.rowcount != 1:
                    raise SubmissionConflict(
                        "Submission diagnostic checkpoint changed"
                    )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def _transition_phase(
        self,
        run_id: int,
        task_id: int,
        *,
        expected: SubmissionPhase | tuple[SubmissionPhase, ...],
        target: SubmissionPhase,
        timestamp_column: str,
        evidence_key: str,
        evidence: dict[str, object],
    ) -> None:
        self._validate_evidence(evidence)
        if timestamp_column not in {"draft_saved_at", "submission_started_at"}:
            raise ValueError("unsupported submission timestamp")
        expected_phases = expected if isinstance(expected, tuple) else (expected,)
        if not expected_phases:
            raise ValueError("expected submission phases cannot be empty")
        phase_placeholders = ", ".join("?" for _ in expected_phases)
        with closing(self._connection_factory()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    f"""SELECT evidence_json FROM submission_run_items
                       WHERE run_id=? AND task_id=? AND state=?
                         AND phase IN ({phase_placeholders})""",
                    (
                        run_id,
                        task_id,
                        SubmissionItemState.PROCESSING,
                        *expected_phases,
                    ),
                ).fetchone()
                if row is None:
                    raise SubmissionConflict("Submission phase changed before checkpoint")
                merged = json.loads(row[0])
                if not isinstance(merged, dict):
                    raise SubmissionConflict("Submission evidence is invalid")
                merged[evidence_key] = evidence
                now = self._clock().isoformat()
                cursor = connection.execute(
                    f"""UPDATE submission_run_items
                         SET phase=?, {timestamp_column}=?, evidence_json=?
                         WHERE run_id=? AND task_id=? AND state=?
                           AND phase IN ({phase_placeholders})""",
                    (
                        target,
                        now,
                        json.dumps(
                            merged,
                            ensure_ascii=False,
                            separators=(",", ":"),
                            sort_keys=True,
                        ),
                        run_id,
                        task_id,
                        SubmissionItemState.PROCESSING,
                        *expected_phases,
                    ),
                )
                if cursor.rowcount != 1:
                    raise SubmissionConflict("Submission phase changed before checkpoint")
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    @classmethod
    def _validate_evidence(cls, evidence: object) -> None:
        banned = {"cookie", "token", "authorization", "csrf", "password"}

        def visit(value: object) -> None:
            if isinstance(value, dict):
                for key, item in value.items():
                    normalized = str(key).casefold()
                    if any(word in normalized for word in banned):
                        raise ValueError("sensitive submission evidence is forbidden")
                    visit(item)
            elif isinstance(value, list):
                for item in value:
                    visit(item)
            elif isinstance(value, str):
                normalized = value.strip().casefold()
                if normalized.startswith(("bearer ", "p8.", "sc1.")):
                    raise ValueError("sensitive submission evidence is forbidden")

        if not isinstance(evidence, dict):
            raise ValueError("submission evidence must be an object")
        visit(evidence)

    def rearm_verified_safe_canary(
        self,
        *,
        run_id: int,
        task_id: int,
        item_id: str,
        offer_id: str,
        expected_original_name: str,
        observed_remote_title: str,
        confirmed_by: str,
    ) -> None:
        reviewer = " ".join(confirmed_by.split())
        if not reviewer or len(reviewer) > 128:
            raise SubmissionConflict("Safe canary recovery reviewer is invalid")
        if observed_remote_title != expected_original_name:
            raise SubmissionConflict("Remote title does not match the approved snapshot")
        with closing(self._connection_factory()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    """SELECT sr.state, sr.shop_id, sri.state, sri.phase,
                              sri.submission_started_at, sri.item_id, sri.offer_id,
                              sri.original_name, sri.evidence_json,
                              rt.status, rt.attempts, rt.submitted_at
                       FROM submission_runs AS sr
                       JOIN submission_run_items AS sri ON sri.run_id=sr.id
                       JOIN repair_tasks AS rt ON rt.id=sri.task_id
                       WHERE sr.id=? AND sri.task_id=?""",
                    (run_id, task_id),
                ).fetchone()
                if row is None:
                    raise SubmissionConflict("Safe canary recovery target is missing")
                safe_failure = (
                    row[0] == SubmissionState.STOPPED
                    and row[2] == SubmissionItemState.FAILED
                    and row[3] == SubmissionPhase.FAILED_SAFE
                    and row[4] is None
                    and row[5] == item_id
                    and row[6] == offer_id
                    and row[7] == expected_original_name
                    and row[9] == TaskStatus.PAGE_CHANGED
                    and row[10] == 1
                    and row[11] is None
                )
                if not safe_failure:
                    raise SubmissionConflict(
                        "Submission item is not a verified safe failure"
                    )
                active = connection.execute(
                    """SELECT 1 FROM submission_runs
                       WHERE shop_id=? AND id<>? AND state IN (?, ?, ?, ?)""",
                    (
                        row[1],
                        run_id,
                        SubmissionState.CANARY_RUNNING,
                        SubmissionState.AWAITING_CANARY_CONFIRMATION,
                        SubmissionState.RUNNING,
                        SubmissionState.STOP_REQUESTED,
                    ),
                ).fetchone()
                if active is not None:
                    raise SubmissionConflict(
                        "Another submission run is active for this shop"
                    )
                evidence = json.loads(row[8])
                if not isinstance(evidence, dict):
                    raise SubmissionConflict("Submission evidence is invalid")
                now = self._clock().isoformat()
                evidence["manual_remote_readback"] = {
                    "confirmed_by": reviewer,
                    "confirmed_at": now,
                    "remote_title": observed_remote_title,
                    "outcome": "safe_failure",
                }
                self._validate_evidence(evidence)
                item_cursor = connection.execute(
                    """UPDATE submission_run_items SET evidence_json=?
                       WHERE run_id=? AND task_id=? AND state=? AND phase=?
                         AND submission_started_at IS NULL""",
                    (
                        json.dumps(
                            evidence,
                            ensure_ascii=False,
                            separators=(",", ":"),
                            sort_keys=True,
                        ),
                        run_id,
                        task_id,
                        SubmissionItemState.FAILED,
                        SubmissionPhase.FAILED_SAFE,
                    ),
                )
                task_cursor = connection.execute(
                    """UPDATE repair_tasks
                       SET status=?, attempts=0, last_error_type=NULL,
                           last_error_message=NULL, updated_at=?
                       WHERE id=? AND item_id=? AND status=? AND attempts=1
                         AND submitted_at IS NULL""",
                    (
                        TaskStatus.READY,
                        now,
                        task_id,
                        item_id,
                        TaskStatus.PAGE_CHANGED,
                    ),
                )
                if item_cursor.rowcount != 1 or task_cursor.rowcount != 1:
                    raise SubmissionConflict("Safe canary recovery target changed")
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def reconcile_verified_canary_success(
        self,
        *,
        run_id: int,
        task_id: int,
        item_id: str,
        offer_id: str,
        observed_remote_title: str,
        confirmed_by: str,
        title_error_absent: bool,
        remote_status_note: str,
    ) -> SubmissionRun:
        reviewer = " ".join(confirmed_by.split())
        status_note = " ".join(remote_status_note.split())
        if not reviewer or len(reviewer) > 128:
            raise SubmissionConflict("Canary reconciliation reviewer is invalid")
        if not status_note or len(status_note) > 256:
            raise SubmissionConflict("Canary reconciliation status note is invalid")
        if not title_error_absent:
            raise SubmissionConflict("Canary title error is still present")

        with closing(self._connection_factory()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    """SELECT sr.state, sr.shop_id, sr.canary_task_id,
                              sr.stop_requested, sr.confirmed_by,
                              sr.canary_confirmed_at,
                              sri.state, sri.phase, sri.item_id, sri.offer_id,
                              sri.proposed_name, sri.evidence_json,
                              sri.submission_started_at, sri.update_ack,
                              sri.draft_ack,
                              rt.status, rt.attempts, rt.submitted_at
                       FROM submission_runs AS sr
                       JOIN submission_run_items AS sri ON sri.run_id=sr.id
                       JOIN repair_tasks AS rt ON rt.id=sri.task_id
                       WHERE sr.id=? AND sri.task_id=?""",
                    (run_id, task_id),
                ).fetchone()
                if row is None:
                    raise SubmissionConflict("Canary reconciliation target is missing")
                expected_state = (
                    row[0] == SubmissionState.STOPPED_UNCERTAIN
                    and row[2] == task_id
                    and row[3] == 1
                    and row[4] is None
                    and row[5] is None
                    and row[6] == SubmissionItemState.UNCERTAIN
                    and row[7] == SubmissionPhase.MANUAL_REVIEW_REQUIRED
                    and row[8] == item_id
                    and row[9] == offer_id
                    and row[12] is not None
                    and row[13] is None
                    and row[14] is None
                    and row[15] == TaskStatus.SUBMISSION_FAILED
                    and row[16] == 1
                    and row[17] is None
                )
                if not expected_state:
                    raise SubmissionConflict(
                        "Submission item is not a reconcilable uncertain canary"
                    )
                proposed_name = str(row[10])
                if observed_remote_title != proposed_name:
                    raise SubmissionConflict(
                        "Remote title does not match the approved candidate"
                    )

                active = connection.execute(
                    """SELECT 1 FROM submission_runs
                       WHERE shop_id=? AND id<>? AND state IN (?, ?, ?, ?)""",
                    (
                        row[1],
                        run_id,
                        SubmissionState.CANARY_RUNNING,
                        SubmissionState.AWAITING_CANARY_CONFIRMATION,
                        SubmissionState.RUNNING,
                        SubmissionState.STOP_REQUESTED,
                    ),
                ).fetchone()
                if active is not None:
                    raise SubmissionConflict(
                        "Another submission run is active for this shop"
                    )

                changed_other_items = connection.execute(
                    """SELECT count(*)
                       FROM submission_run_items AS sri
                       JOIN repair_tasks AS rt ON rt.id=sri.task_id
                       WHERE sri.run_id=? AND sri.task_id<>? AND NOT (
                           sri.state=? AND sri.started_at IS NULL
                           AND sri.finished_at IS NULL
                           AND sri.draft_saved_at IS NULL
                           AND sri.submission_started_at IS NULL
                           AND sri.update_ack IS NULL AND sri.draft_ack IS NULL
                           AND rt.status=? AND rt.attempts=0
                           AND rt.submitted_at IS NULL
                       )""",
                    (
                        run_id,
                        task_id,
                        SubmissionItemState.PENDING,
                        TaskStatus.READY,
                    ),
                ).fetchone()[0]
                if changed_other_items:
                    raise SubmissionConflict(
                        "Another item in the canary run has already started"
                    )

                evidence = json.loads(row[11])
                if not isinstance(evidence, dict):
                    raise SubmissionConflict("Submission evidence is invalid")
                diagnostic = evidence.get("diagnostic")
                if not isinstance(diagnostic, dict):
                    raise SubmissionConflict("Diagnostic evidence is missing")
                if diagnostic.get("click_count") != 1:
                    raise SubmissionConflict("Diagnostic click proof is invalid")

                input_evidence = diagnostic.get("preclick_input")
                if not isinstance(input_evidence, dict):
                    raise SubmissionConflict("Input stability evidence is missing")
                samples = input_evidence.get("samples")
                required = input_evidence.get("required_consecutive_matches")
                if (
                    input_evidence.get("submit_clicked") is not True
                    or not isinstance(required, int)
                    or required < 1
                    or not isinstance(samples, list)
                    or not samples
                    or not isinstance(samples[-1], dict)
                    or samples[-1].get("equals_candidate") is not True
                    or samples[-1].get("consecutive_matches") != required
                ):
                    raise SubmissionConflict("Input stability proof is invalid")

                verification = diagnostic.get("verification")
                if not isinstance(verification, dict):
                    raise SubmissionConflict("Remote verification evidence is missing")
                before = verification.get("before")
                after = verification.get("after")
                if not isinstance(before, dict) or not isinstance(after, dict):
                    raise SubmissionConflict("Remote snapshots are invalid")
                if (
                    before.get("item_id") != item_id
                    or after.get("item_id") != item_id
                    or before.get("offer_id") != offer_id
                    or after.get("offer_id") != offer_id
                    or after.get("title") != proposed_name
                    or verification.get("changed_fields") != ["title"]
                ):
                    raise SubmissionConflict("Remote title proof is invalid")
                protected_fields = (
                    "offer_id",
                    "category",
                    "price",
                    "original_price",
                    "length",
                    "width",
                    "height",
                    "weight",
                )
                if any(before.get(name) != after.get(name) for name in protected_fields):
                    raise SubmissionConflict("Protected product fields changed")

                contract = diagnostic.get("contract")
                events = contract.get("events") if isinstance(contract, dict) else None
                if not isinstance(events, list):
                    raise SubmissionConflict("Submission contract evidence is missing")
                acknowledgements = contract_acknowledgements(events, item_id=item_id)
                if not acknowledgements.accepted:
                    raise SubmissionConflict(
                        "Required submission acknowledgements are incomplete"
                    )

                now = self._clock().isoformat()
                evidence["manual_success_reconciliation"] = {
                    "confirmed_by": reviewer,
                    "confirmed_at": now,
                    "remote_title": observed_remote_title,
                    "title_error_absent": True,
                    "remote_status_note": status_note,
                    "outcome": "verified_success",
                }
                self._validate_evidence(evidence)
                encoded_evidence = json.dumps(
                    evidence,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    sort_keys=True,
                )

                item_cursor = connection.execute(
                    """UPDATE submission_run_items
                       SET state=?, phase=?, update_ack=1, draft_ack=1,
                           finished_at=?, error_type=NULL, error_message=NULL,
                           evidence_json=?
                       WHERE run_id=? AND task_id=? AND state=? AND phase=?
                         AND update_ack IS NULL AND draft_ack IS NULL""",
                    (
                        SubmissionItemState.SUBMITTED,
                        SubmissionPhase.SUBMITTED,
                        now,
                        encoded_evidence,
                        run_id,
                        task_id,
                        SubmissionItemState.UNCERTAIN,
                        SubmissionPhase.MANUAL_REVIEW_REQUIRED,
                    ),
                )
                task_cursor = connection.execute(
                    """UPDATE repair_tasks
                       SET status=?, submitted_at=?, last_error_type=NULL,
                           last_error_message=NULL, updated_at=?
                       WHERE id=? AND item_id=? AND status=? AND attempts=1
                         AND submitted_at IS NULL""",
                    (
                        TaskStatus.SUBMITTED,
                        now,
                        now,
                        task_id,
                        item_id,
                        TaskStatus.SUBMISSION_FAILED,
                    ),
                )
                run_cursor = connection.execute(
                    """UPDATE submission_runs
                       SET state=?, stop_requested=0, updated_at=?,
                           completed_at=NULL, last_error_type=NULL,
                           last_error_message=NULL
                       WHERE id=? AND state=? AND canary_task_id=?
                         AND stop_requested=1 AND confirmed_by IS NULL
                         AND canary_confirmed_at IS NULL""",
                    (
                        SubmissionState.AWAITING_CANARY_CONFIRMATION,
                        now,
                        run_id,
                        SubmissionState.STOPPED_UNCERTAIN,
                        task_id,
                    ),
                )
                if (
                    item_cursor.rowcount != 1
                    or task_cursor.rowcount != 1
                    or run_cursor.rowcount != 1
                ):
                    raise SubmissionConflict("Canary reconciliation target changed")
                connection.commit()
                return self._load_run(connection, run_id)
            except Exception:
                connection.rollback()
                raise

    def reconcile_verified_pilot_success(
        self,
        *,
        run_id: int,
        expected_task_ids: tuple[int, ...],
        confirmed_by: str,
        remote_status_note: str,
    ) -> SubmissionRun:
        reviewer = " ".join(confirmed_by.split())
        status_note = " ".join(remote_status_note.split())
        if not reviewer or len(reviewer) > 128:
            raise SubmissionConflict("Pilot reconciliation reviewer is invalid")
        if not status_note or len(status_note) > 256:
            raise SubmissionConflict("Pilot reconciliation status note is invalid")
        if len(expected_task_ids) != 3 or len(set(expected_task_ids)) != 3:
            raise SubmissionConflict("Pilot reconciliation requires exactly three tasks")

        with closing(self._connection_factory()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                run = connection.execute(
                    """SELECT state, shop_id, canary_task_id, stop_requested,
                              confirmed_by, canary_confirmed_at
                       FROM submission_runs WHERE id=?""",
                    (run_id,),
                ).fetchone()
                if run is None:
                    raise SubmissionConflict("Pilot reconciliation run is missing")
                if not (
                    run[0] == SubmissionState.STOPPED_UNCERTAIN
                    and run[2] is None
                    and run[3] == 1
                    and run[4]
                    and run[5] is not None
                ):
                    raise SubmissionConflict(
                        "Submission run is not a reconcilable uncertain pilot"
                    )
                active = connection.execute(
                    """SELECT 1 FROM submission_runs
                       WHERE shop_id=? AND id<>? AND state IN (?, ?, ?, ?)""",
                    (
                        run[1],
                        run_id,
                        SubmissionState.CANARY_RUNNING,
                        SubmissionState.AWAITING_CANARY_CONFIRMATION,
                        SubmissionState.RUNNING,
                        SubmissionState.STOP_REQUESTED,
                    ),
                ).fetchone()
                if active is not None:
                    raise SubmissionConflict(
                        "Another submission run is active for this shop"
                    )

                rows = connection.execute(
                    """SELECT sri.task_id, sri.item_id, sri.offer_id,
                              sri.proposed_name, sri.state, sri.phase,
                              sri.submission_started_at, sri.update_ack,
                              sri.draft_ack, sri.evidence_json,
                              rt.status, rt.attempts, rt.submitted_at
                       FROM submission_run_items AS sri
                       JOIN repair_tasks AS rt ON rt.id=sri.task_id
                       WHERE sri.run_id=? ORDER BY sri.position""",
                    (run_id,),
                ).fetchall()
                if (
                    len(rows) != 3
                    or tuple(row[0] for row in rows) != expected_task_ids
                ):
                    raise SubmissionConflict("Pilot reconciliation tasks changed")

                now = self._clock().isoformat()
                encoded_evidence: dict[int, str] = {}
                protected_fields = (
                    "offer_id",
                    "category",
                    "price",
                    "original_price",
                    "length",
                    "width",
                    "height",
                    "weight",
                )
                for row in rows:
                    (
                        task_id,
                        item_id,
                        offer_id,
                        proposed_name,
                        item_state,
                        phase,
                        submission_started_at,
                        update_ack,
                        draft_ack,
                        evidence_json,
                        task_status,
                        attempts,
                        submitted_at,
                    ) = row
                    if not (
                        item_state == SubmissionItemState.UNCERTAIN
                        and phase == SubmissionPhase.MANUAL_REVIEW_REQUIRED
                        and submission_started_at is not None
                        and update_ack is None
                        and draft_ack is None
                        and task_status == TaskStatus.SUBMISSION_FAILED
                        and attempts == 1
                        and submitted_at is None
                    ):
                        raise SubmissionConflict(
                            "Pilot reconciliation item is not safely recoverable"
                        )
                    evidence = json.loads(evidence_json)
                    if not isinstance(evidence, dict):
                        raise SubmissionConflict("Submission evidence is invalid")
                    diagnostic = evidence.get("diagnostic")
                    if not isinstance(diagnostic, dict):
                        raise SubmissionConflict("Diagnostic evidence is missing")
                    target = diagnostic.get("target")
                    if not isinstance(target, dict) or (
                        target.get("item_id") != item_id
                        or target.get("offer_id") != offer_id
                    ):
                        raise SubmissionConflict("Diagnostic target proof is invalid")
                    if diagnostic.get("click_count") != 1:
                        raise SubmissionConflict("Diagnostic click proof is invalid")
                    input_evidence = diagnostic.get("preclick_input")
                    if not isinstance(input_evidence, dict):
                        raise SubmissionConflict("Input stability evidence is missing")
                    samples = input_evidence.get("samples")
                    required = input_evidence.get("required_consecutive_matches")
                    if (
                        input_evidence.get("submit_clicked") is not True
                        or not isinstance(required, int)
                        or required < 1
                        or not isinstance(samples, list)
                        or not samples
                        or not isinstance(samples[-1], dict)
                        or samples[-1].get("equals_candidate") is not True
                        or samples[-1].get("consecutive_matches") != required
                    ):
                        raise SubmissionConflict("Input stability proof is invalid")
                    verification = diagnostic.get("verification")
                    if not isinstance(verification, dict):
                        raise SubmissionConflict("Remote verification evidence is missing")
                    before = verification.get("before")
                    after = verification.get("after")
                    if not isinstance(before, dict) or not isinstance(after, dict):
                        raise SubmissionConflict("Remote snapshots are invalid")
                    if (
                        before.get("item_id") != item_id
                        or after.get("item_id") != item_id
                        or before.get("offer_id") != offer_id
                        or after.get("offer_id") != offer_id
                        or after.get("title") != proposed_name
                        or verification.get("changed_fields") != ["title"]
                    ):
                        raise SubmissionConflict("Remote title proof is invalid")
                    if any(
                        before.get(name) != after.get(name)
                        for name in protected_fields
                    ):
                        raise SubmissionConflict("Protected product fields changed")
                    contract = diagnostic.get("contract")
                    events = contract.get("events") if isinstance(contract, dict) else None
                    if not isinstance(events, list):
                        raise SubmissionConflict(
                            "Submission contract evidence is missing"
                        )
                    if not contract_acknowledgements(
                        events, item_id=item_id
                    ).accepted:
                        raise SubmissionConflict(
                            "Required submission acknowledgements are incomplete"
                        )
                    evidence["manual_success_reconciliation"] = {
                        "confirmed_by": reviewer,
                        "confirmed_at": now,
                        "remote_status_note": status_note,
                        "outcome": "verified_success",
                    }
                    self._validate_evidence(evidence)
                    encoded_evidence[task_id] = json.dumps(
                        evidence,
                        ensure_ascii=False,
                        separators=(",", ":"),
                        sort_keys=True,
                    )

                for row in rows:
                    task_id, item_id = row[0], row[1]
                    item_cursor = connection.execute(
                        """UPDATE submission_run_items
                           SET state=?, phase=?, update_ack=1, draft_ack=1,
                               finished_at=?, error_type=NULL, error_message=NULL,
                               evidence_json=?
                           WHERE run_id=? AND task_id=? AND state=? AND phase=?
                             AND update_ack IS NULL AND draft_ack IS NULL""",
                        (
                            SubmissionItemState.SUBMITTED,
                            SubmissionPhase.SUBMITTED,
                            now,
                            encoded_evidence[task_id],
                            run_id,
                            task_id,
                            SubmissionItemState.UNCERTAIN,
                            SubmissionPhase.MANUAL_REVIEW_REQUIRED,
                        ),
                    )
                    task_cursor = connection.execute(
                        """UPDATE repair_tasks
                           SET status=?, submitted_at=?, last_error_type=NULL,
                               last_error_message=NULL, updated_at=?
                           WHERE id=? AND item_id=? AND status=? AND attempts=1
                             AND submitted_at IS NULL""",
                        (
                            TaskStatus.SUBMITTED,
                            now,
                            now,
                            task_id,
                            item_id,
                            TaskStatus.SUBMISSION_FAILED,
                        ),
                    )
                    if item_cursor.rowcount != 1 or task_cursor.rowcount != 1:
                        raise SubmissionConflict(
                            "Pilot reconciliation target changed"
                        )

                run_cursor = connection.execute(
                    """UPDATE submission_runs
                       SET state=?, stop_requested=0, updated_at=?, completed_at=?,
                           last_error_type=NULL, last_error_message=NULL
                       WHERE id=? AND state=? AND canary_task_id IS NULL
                         AND stop_requested=1""",
                    (
                        SubmissionState.COMPLETED,
                        now,
                        now,
                        run_id,
                        SubmissionState.STOPPED_UNCERTAIN,
                    ),
                )
                if run_cursor.rowcount != 1:
                    raise SubmissionConflict("Pilot reconciliation run changed")
                connection.commit()
                return self._load_run(connection, run_id)
            except Exception:
                connection.rollback()
                raise

    def record_submitted(self, run_id: int, task_id: int) -> SubmissionRun:
        with closing(self._connection_factory()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                run = connection.execute(
                    "SELECT state, canary_task_id, stop_requested FROM submission_runs WHERE id=?",
                    (run_id,),
                ).fetchone()
                if run is None or run[0] not in {
                    SubmissionState.CANARY_RUNNING,
                    SubmissionState.RUNNING,
                    SubmissionState.STOP_REQUESTED,
                }:
                    raise SubmissionConflict("Submission run cannot accept a result")
                now = self._clock().isoformat()
                self._finish_task(
                    connection,
                    task_id,
                    TaskStatus.SUBMITTED,
                    now,
                    submitted_at=now,
                )
                cursor = connection.execute(
                    """UPDATE submission_run_items
                       SET state=?, phase=?, update_ack=1, draft_ack=1, finished_at=?
                       WHERE run_id=? AND task_id=? AND state=?""",
                    (
                        SubmissionItemState.SUBMITTED,
                        SubmissionPhase.SUBMITTED,
                        now,
                        run_id,
                        task_id,
                        SubmissionItemState.PROCESSING,
                    ),
                )
                if cursor.rowcount != 1:
                    raise SubmissionConflict("Submission item changed before result")

                if task_id == run[1] and run[0] == SubmissionState.CANARY_RUNNING:
                    state = SubmissionState.AWAITING_CANARY_CONFIRMATION
                    completed_at = None
                elif run[2] or run[0] == SubmissionState.STOP_REQUESTED:
                    state = SubmissionState.STOPPED
                    completed_at = now
                else:
                    pending = connection.execute(
                        """SELECT count(*) FROM submission_run_items
                           WHERE run_id=? AND state=?""",
                        (run_id, SubmissionItemState.PENDING),
                    ).fetchone()[0]
                    state = (
                        SubmissionState.RUNNING
                        if pending
                        else self._completion_state(connection, run_id)
                    )
                    completed_at = None if pending else now
                connection.execute(
                    """UPDATE submission_runs
                       SET state=?, updated_at=?, completed_at=? WHERE id=?""",
                    (state, now, completed_at, run_id),
                )
                connection.commit()
                return self._load_run(connection, run_id)
            except Exception:
                connection.rollback()
                raise

    def record_failure(
        self,
        run_id: int,
        task_id: int,
        *,
        uncertain: bool,
        error_type: str,
        error_message: str,
        task_status: TaskStatus = TaskStatus.SUBMISSION_FAILED,
        update_ack: bool | None = None,
        draft_ack: bool | None = None,
        evidence: dict[str, object] | None = None,
        continue_run: bool = False,
    ) -> SubmissionRun:
        if task_status not in {TaskStatus.PAGE_CHANGED, TaskStatus.SUBMISSION_FAILED}:
            raise ValueError("unsupported submission failure task status")
        if evidence is not None:
            self._validate_evidence(evidence)
        with closing(self._connection_factory()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                now = self._clock().isoformat()
                self._finish_task(
                    connection,
                    task_id,
                    task_status,
                    now,
                    error_type=error_type,
                    error_message=error_message,
                )
                current_phase_row = connection.execute(
                    """SELECT phase, evidence_json FROM submission_run_items
                       WHERE run_id=? AND task_id=? AND state=?""",
                    (run_id, task_id, SubmissionItemState.PROCESSING),
                ).fetchone()
                if current_phase_row is None:
                    raise SubmissionConflict("Submission item changed before failure")
                current_phase = SubmissionPhase(current_phase_row[0])
                merged_evidence = json.loads(current_phase_row[1])
                if not isinstance(merged_evidence, dict):
                    raise SubmissionConflict("Submission evidence is invalid")
                if evidence is not None:
                    merged_evidence.update(evidence)
                manual_review = uncertain or current_phase is SubmissionPhase.SUBMITTING
                failure_phase = (
                    SubmissionPhase.MANUAL_REVIEW_REQUIRED
                    if manual_review
                    else SubmissionPhase.DRAFT_SAVED_NOT_SUBMITTED
                    if current_phase is SubmissionPhase.DRAFT_SAVED
                    else SubmissionPhase.FAILED_SAFE
                )
                item_state = (
                    SubmissionItemState.UNCERTAIN
                    if manual_review
                    else SubmissionItemState.FAILED
                )
                cursor = connection.execute(
                    """UPDATE submission_run_items
                       SET state=?, phase=?, update_ack=?, draft_ack=?, finished_at=?,
                           error_type=?, error_message=?, evidence_json=?
                       WHERE run_id=? AND task_id=? AND state=?""",
                    (
                        item_state,
                        failure_phase,
                        update_ack,
                        draft_ack,
                        now,
                        error_type,
                        error_message,
                        json.dumps(
                            merged_evidence,
                            ensure_ascii=False,
                            separators=(",", ":"),
                            sort_keys=True,
                        ),
                        run_id,
                        task_id,
                        SubmissionItemState.PROCESSING,
                    ),
                )
                if cursor.rowcount != 1:
                    raise SubmissionConflict("Submission item changed before failure")
                pending = connection.execute(
                    """SELECT count(*) FROM submission_run_items
                       WHERE run_id=? AND state=?""",
                    (run_id, SubmissionItemState.PENDING),
                ).fetchone()[0]
                run_row = connection.execute(
                    """SELECT state, stop_requested, canary_task_id, completed_at
                       FROM submission_runs WHERE id=?""",
                    (run_id,),
                ).fetchone()
                if run_row is None:
                    raise SubmissionConflict("Submission run changed before failure")
                may_continue = (
                    continue_run
                    and run_row[0] == SubmissionState.RUNNING
                    and not run_row[1]
                    and run_row[2] is None
                    and run_row[3] is None
                    and current_phase is not SubmissionPhase.SUBMITTING
                )
                if may_continue and pending:
                    state = SubmissionState.RUNNING
                    stop_requested = 0
                    completed_at = None
                elif may_continue:
                    state = self._completion_state(connection, run_id)
                    stop_requested = 0
                    completed_at = now
                else:
                    state = (
                        SubmissionState.STOPPED_UNCERTAIN
                        if manual_review
                        else SubmissionState.STOPPED
                    )
                    stop_requested = 1
                    completed_at = now
                connection.execute(
                    """UPDATE submission_runs
                       SET state=?, stop_requested=?, updated_at=?, completed_at=?,
                           last_error_type=?, last_error_message=?
                       WHERE id=?""",
                    (
                        state,
                        stop_requested,
                        now,
                        completed_at,
                        error_type,
                        error_message,
                        run_id,
                    ),
                )
                connection.commit()
                return self._load_run(connection, run_id)
            except Exception:
                connection.rollback()
                raise

    def confirm_canary(self, run_id: int, reviewer_name: str) -> SubmissionRun:
        reviewer = " ".join(reviewer_name.split())
        if not reviewer or len(reviewer) > 128:
            raise SubmissionConflict("Canary confirmation reviewer is invalid")
        with closing(self._connection_factory()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                now = self._clock().isoformat()
                cursor = connection.execute(
                    """UPDATE submission_runs
                       SET state=?, confirmed_by=?, canary_confirmed_at=?, updated_at=?
                       WHERE id=? AND state=? AND stop_requested=0""",
                    (
                        SubmissionState.RUNNING,
                        reviewer,
                        now,
                        now,
                        run_id,
                        SubmissionState.AWAITING_CANARY_CONFIRMATION,
                    ),
                )
                if cursor.rowcount != 1:
                    raise SubmissionConflict("Canary is not awaiting confirmation")
                connection.commit()
                return self._load_run(connection, run_id)
            except Exception:
                connection.rollback()
                raise

    def request_stop(self, run_id: int) -> SubmissionRun:
        with closing(self._connection_factory()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    "SELECT state FROM submission_runs WHERE id=?", (run_id,)
                ).fetchone()
                if row is None:
                    raise KeyError(run_id)
                state = SubmissionState(row[0])
                if state in {
                    SubmissionState.COMPLETED,
                    SubmissionState.COMPLETED_WITH_FAILURES,
                    SubmissionState.STOPPED,
                    SubmissionState.STOPPED_UNCERTAIN,
                }:
                    connection.commit()
                    return self._load_run(connection, run_id)
                processing = connection.execute(
                    """SELECT count(*) FROM submission_run_items
                       WHERE run_id=? AND state=?""",
                    (run_id, SubmissionItemState.PROCESSING),
                ).fetchone()[0]
                now = self._clock().isoformat()
                next_state = (
                    SubmissionState.STOP_REQUESTED
                    if processing
                    else SubmissionState.STOPPED
                )
                connection.execute(
                    """UPDATE submission_runs
                       SET state=?, stop_requested=1, updated_at=?, completed_at=?
                       WHERE id=?""",
                    (
                        next_state,
                        now,
                        None if processing else now,
                        run_id,
                    ),
                )
                connection.commit()
                return self._load_run(connection, run_id)
            except Exception:
                connection.rollback()
                raise

    def recover_interrupted(self) -> int:
        with closing(self._connection_factory()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                rows = connection.execute(
                    """SELECT run_id, task_id, phase FROM submission_run_items
                       WHERE state=? ORDER BY run_id, position""",
                    (SubmissionItemState.PROCESSING,),
                ).fetchall()
                now = self._clock().isoformat()
                for run_id, task_id, phase_value in rows:
                    phase = SubmissionPhase(phase_value)
                    if phase is SubmissionPhase.SUBMITTING:
                        target_phase = SubmissionPhase.MANUAL_REVIEW_REQUIRED
                        item_state = SubmissionItemState.UNCERTAIN
                        run_state = SubmissionState.STOPPED_UNCERTAIN
                        message = "Submission result requires remote review after restart"
                    elif phase is SubmissionPhase.DRAFT_SAVED:
                        target_phase = SubmissionPhase.DRAFT_SAVED_NOT_SUBMITTED
                        item_state = SubmissionItemState.FAILED
                        run_state = SubmissionState.STOPPED
                        message = "Draft was saved but final submission did not start"
                    else:
                        target_phase = SubmissionPhase.FAILED_SAFE
                        item_state = SubmissionItemState.FAILED
                        run_state = SubmissionState.STOPPED
                        message = "Submission stopped before Ozon draft save"
                    connection.execute(
                        """UPDATE repair_tasks
                           SET status=?, last_error_type=?, last_error_message=?,
                               updated_at=? WHERE id=? AND status=?""",
                        (
                            TaskStatus.SUBMISSION_FAILED,
                            "InterruptedSubmission",
                            message,
                            now,
                            task_id,
                            TaskStatus.PROCESSING,
                        ),
                    )
                    connection.execute(
                        """UPDATE submission_run_items
                           SET state=?, phase=?, finished_at=?, error_type=?, error_message=?
                           WHERE run_id=? AND task_id=? AND state=?""",
                        (
                            item_state,
                            target_phase,
                            now,
                            "InterruptedSubmission",
                            message,
                            run_id,
                            task_id,
                            SubmissionItemState.PROCESSING,
                        ),
                    )
                    connection.execute(
                        """UPDATE submission_runs
                           SET state=?, stop_requested=1, updated_at=?, completed_at=?,
                               last_error_type=?, last_error_message=? WHERE id=?""",
                        (
                            run_state,
                            now,
                            now,
                            "InterruptedSubmission",
                            message,
                            run_id,
                        ),
                    )
                connection.commit()
                return len(rows)
            except Exception:
                connection.rollback()
                raise

    def get(self, run_id: int) -> SubmissionRunDetail:
        with closing(self._connection_factory()) as connection:
            run = self._load_run(connection, run_id)
            rows = connection.execute(
                """SELECT task_id, position, item_id, offer_id, original_name, proposed_name,
                          state, update_ack, draft_ack, started_at, finished_at,
                          error_type, error_message, phase, draft_saved_at,
                          submission_started_at, evidence_json
                   FROM submission_run_items WHERE run_id=? ORDER BY position""",
                (run_id,),
            ).fetchall()
            return SubmissionRunDetail(
                run,
                tuple(self._item_from_row(run_id, row) for row in rows),
            )

    @staticmethod
    def _validate_target(connection: sqlite3.Connection, target: ScanTarget) -> None:
        account = connection.execute(
            "SELECT enabled FROM accounts WHERE id=?", (target.account_id,)
        ).fetchone()
        shop = connection.execute(
            "SELECT account_id, enabled FROM shops WHERE id=?", (target.shop_id,)
        ).fetchone()
        if account is None or not account[0]:
            raise SubmissionConflict("Account is missing or disabled")
        if shop is None or shop[0] != target.account_id or not shop[1]:
            raise SubmissionConflict("Shop is missing, disabled, or owned by another account")

    @staticmethod
    def _audit_ready_candidates(
        connection: sqlite3.Connection,
        target: ScanTarget,
        *,
        vocabulary_version: str,
    ) -> list[dict[str, object]]:
        rows = connection.execute(
            """SELECT id, item_id, original_name, proposed_name, translation_id,
                      attempts, submitted_at
               FROM repair_tasks WHERE shop_id=? AND status=? ORDER BY id""",
            (target.shop_id, TaskStatus.READY),
        ).fetchall()
        if not rows:
            raise SubmissionConflict("No ready tasks exist for the approved review")
        candidates: list[dict[str, object]] = []
        for row in rows:
            (
                task_id,
                item_id,
                original_name,
                proposed_name,
                translation_id,
                attempts,
                submitted,
            ) = row
            if not proposed_name or translation_id is None or attempts or submitted:
                raise SubmissionConflict("Approved candidate task changed before submission")
            translation = connection.execute(
                """SELECT normalized_chinese, russian_text, source, approval_state,
                          vocabulary_version FROM translations WHERE id=?""",
                (translation_id,),
            ).fetchone()
            if (
                translation is None
                or translation[1] != proposed_name
                or translation[2] != "vocabulary"
                or translation[3] != "approved"
                or translation[4] != vocabulary_version
            ):
                raise SubmissionConflict("Approved translation changed before submission")
            snapshots = {
                (snapshot[0], normalize_chinese(snapshot[1]), snapshot[2])
                for snapshot in connection.execute(
                    """SELECT current_name, chinese_category, offer_id FROM product_errors
                       WHERE shop_id=? AND item_id=? ORDER BY id""",
                    (target.shop_id, item_id),
                ).fetchall()
            }
            if len(snapshots) != 1:
                raise SubmissionConflict("Approved product snapshot changed before submission")
            current_name, chinese_category, offer_id = snapshots.pop()
            if (
                original_name != current_name
                or normalize_chinese(translation[0]) != chinese_category
            ):
                raise SubmissionConflict("Approved product snapshot changed before submission")
            candidates.append(
                {
                    "task_id": int(task_id),
                    "item_id": str(item_id),
                    "offer_id": str(offer_id),
                    "current_name": str(current_name),
                    "chinese_category": str(chinese_category),
                    "proposed_name": str(proposed_name),
                    "translation_id": int(translation_id),
                    "vocabulary_version": str(vocabulary_version),
                }
            )
        return candidates

    @staticmethod
    def _digest(candidates: list[dict[str, object]]) -> str:
        review_keys = (
            "task_id",
            "item_id",
            "current_name",
            "chinese_category",
            "proposed_name",
            "translation_id",
            "vocabulary_version",
        )
        payload = json.dumps(
            [
                {key: candidate[key] for key in review_keys}
                for candidate in candidates
            ],
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    @staticmethod
    def _finish_task(
        connection: sqlite3.Connection,
        task_id: int,
        status: TaskStatus,
        now: str,
        *,
        submitted_at: str | None = None,
        error_type: str | None = None,
        error_message: str | None = None,
    ) -> None:
        cursor = connection.execute(
            """UPDATE repair_tasks
               SET status=?, submitted_at=COALESCE(?, submitted_at),
                   last_error_type=?, last_error_message=?, updated_at=?
               WHERE id=? AND status=?""",
            (
                status,
                submitted_at,
                error_type,
                error_message,
                now,
                task_id,
                TaskStatus.PROCESSING,
            ),
        )
        if cursor.rowcount != 1:
            raise SubmissionConflict("Submission task changed before result")

    @staticmethod
    def _completion_state(
        connection: sqlite3.Connection, run_id: int
    ) -> SubmissionState:
        failed = connection.execute(
            """SELECT 1 FROM submission_run_items
               WHERE run_id=? AND state=? LIMIT 1""",
            (run_id, SubmissionItemState.FAILED),
        ).fetchone()
        return (
            SubmissionState.COMPLETED_WITH_FAILURES
            if failed is not None
            else SubmissionState.COMPLETED
        )

    def _load_run(self, connection: sqlite3.Connection, run_id: int) -> SubmissionRun:
        row = connection.execute(
            """SELECT review_batch_id, account_id, shop_id, candidate_digest, state,
                      canary_task_id, stop_requested, confirmed_by, created_at,
                      updated_at, canary_confirmed_at, completed_at,
                      last_error_type, last_error_message,
                      (SELECT count(*) FROM submission_run_items WHERE run_id=?)
               FROM submission_runs WHERE id=?""",
            (run_id, run_id),
        ).fetchone()
        if row is None:
            raise KeyError(run_id)
        return SubmissionRun(
            id=run_id,
            review_batch_id=row[0],
            account_id=row[1],
            shop_id=row[2],
            candidate_digest=row[3],
            state=SubmissionState(row[4]),
            total_count=row[14],
            canary_task_id=row[5],
            stop_requested=bool(row[6]),
            confirmed_by=row[7],
            created_at=datetime.fromisoformat(row[8]),
            updated_at=datetime.fromisoformat(row[9]),
            canary_confirmed_at=self._optional_datetime(row[10]),
            completed_at=self._optional_datetime(row[11]),
            last_error_type=row[12],
            last_error_message=row[13],
        )

    def _load_item(
        self, connection: sqlite3.Connection, run_id: int, task_id: int
    ) -> SubmissionItem:
        row = connection.execute(
            """SELECT task_id, position, item_id, offer_id, original_name, proposed_name,
                      state, update_ack, draft_ack, started_at, finished_at,
                      error_type, error_message, phase, draft_saved_at,
                      submission_started_at, evidence_json
               FROM submission_run_items WHERE run_id=? AND task_id=?""",
            (run_id, task_id),
        ).fetchone()
        if row is None:
            raise KeyError((run_id, task_id))
        return self._item_from_row(run_id, row)

    @classmethod
    def _item_from_row(cls, run_id: int, row: sqlite3.Row) -> SubmissionItem:
        return SubmissionItem(
            run_id=run_id,
            task_id=row[0],
            position=row[1],
            item_id=row[2],
            offer_id=row[3],
            original_name=row[4],
            proposed_name=row[5],
            state=SubmissionItemState(row[6]),
            update_ack=None if row[7] is None else bool(row[7]),
            draft_ack=None if row[8] is None else bool(row[8]),
            started_at=cls._optional_datetime(row[9]),
            finished_at=cls._optional_datetime(row[10]),
            error_type=row[11],
            error_message=row[12],
            phase=SubmissionPhase(row[13]),
            draft_saved_at=cls._optional_datetime(row[14]),
            submission_started_at=cls._optional_datetime(row[15]),
            evidence=json.loads(row[16]),
        )

    @staticmethod
    def _optional_datetime(value: str | None) -> datetime | None:
        return datetime.fromisoformat(value) if value else None

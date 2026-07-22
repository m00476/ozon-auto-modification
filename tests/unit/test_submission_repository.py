import json
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime

import pytest

from ozon_repair.db import create_connection_factory, migrate
from ozon_repair.domain.models import ScanTarget, TaskStatus
from ozon_repair.repositories.reviews import CandidateReviewRepository
from ozon_repair.repositories.submissions import (
    SubmissionConflict,
    SubmissionRepository,
)
from ozon_repair.submissions.models import (
    SubmissionItemState,
    SubmissionPhase,
    SubmissionState,
)


@dataclass(frozen=True)
class ApprovedReviewDatabase:
    factory: object
    batch_id: int
    task_ids: tuple[int, ...]


def _approved_review_database(
    tmp_path, task_count: int = 3
) -> ApprovedReviewDatabase:  # type: ignore[no-untyped-def]
    factory = create_connection_factory(tmp_path / "repair.sqlite3")
    with closing(factory()) as connection, connection:
        migrate(connection)
        connection.execute(
            """INSERT INTO accounts
               (id, account_code, email_hint, user_data_dir, status, enabled, created_at)
               VALUES (1, 'account-1', 'masked@example.test', 'profiles/account-1',
                       'authenticated', 1, '2026-07-15T00:00:00+00:00')"""
        )
        connection.execute(
            """INSERT INTO shops(id, account_id, company_id, display_name, enabled)
               VALUES (1, 1, 'company-1', 'shop-1', 1)"""
        )
        translation_id = connection.execute(
            """INSERT INTO translations
               (normalized_chinese, russian_text, source, approval_state,
                vocabulary_version, created_at, approved_at)
               VALUES ('测试类目', 'Русское название', 'vocabulary', 'approved',
                       'v1', '2026-07-15T00:00:00+00:00',
                       '2026-07-15T00:00:00+00:00')"""
        ).lastrowid
        task_ids: list[int] = []
        for position in range(1, task_count + 1):
            item_id = f"item-{position}"
            original_name = f"Original {position}"
            connection.execute(
                """INSERT INTO product_errors
                   (shop_id, item_id, offer_id, current_name, chinese_category,
                    error_code, description, first_seen_at, last_seen_at)
                   VALUES (1, ?, ?, ?, '测试类目', 'TITLE_ERROR', 'title invalid',
                           '2026-07-15T00:00:00+00:00',
                           '2026-07-15T00:00:00+00:00')""",
                (item_id, f"offer-{position}", original_name),
            )
            task_id = connection.execute(
                """INSERT INTO repair_tasks
                   (shop_id, item_id, rule_version, original_name, proposed_name,
                    translation_id, status, created_at, updated_at)
                   VALUES (1, ?, 'title-v1', ?, 'Русское название', ?,
                           'awaiting_translation', '2026-07-15T00:00:00+00:00',
                           '2026-07-15T00:00:00+00:00')""",
                (item_id, original_name, translation_id),
            ).lastrowid
            task_ids.append(int(task_id))

    reviews = CandidateReviewRepository(
        factory, clock=lambda: datetime(2026, 7, 15, 1, 0, tzinfo=UTC)
    )
    target = ScanTarget(1, 1)
    prepared = reviews.prepare(target)
    reviews.approve(
        target,
        prepared.batch_id,
        "Reviewer",
        tuple(sample.task_id for sample in prepared.samples),
        True,
    )
    return ApprovedReviewDatabase(factory, prepared.batch_id, tuple(task_ids))


def _canonical_submission_snapshot(database: ApprovedReviewDatabase) -> int:
    repository = SubmissionRepository(database.factory)  # type: ignore[arg-type]
    run = repository.create(ScanTarget(1, 1), database.batch_id)
    repository.request_stop(run.id)
    return run.id


def test_create_run_snapshots_only_approved_digest(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path)
    repository = SubmissionRepository(database.factory)

    run = repository.create(ScanTarget(1, 1), database.batch_id)
    detail = repository.get(run.id)

    assert run.total_count == 3
    assert run.state is SubmissionState.CANARY_RUNNING
    assert run.canary_task_id == database.task_ids[0]
    assert [item.task_id for item in detail.items] == list(database.task_ids)
    assert all(item.state is SubmissionItemState.PENDING for item in detail.items)


def test_create_refuses_candidate_digest_drift(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path)
    with closing(database.factory()) as connection, connection:  # type: ignore[operator]
        connection.execute(
            "UPDATE repair_tasks SET proposed_name='Changed' WHERE id=?",
            (database.task_ids[0],),
        )

    with pytest.raises(SubmissionConflict, match="changed"):
        SubmissionRepository(database.factory).create(  # type: ignore[arg-type]
            ScanTarget(1, 1), database.batch_id
        )


def test_batch_preview_uses_approved_order_and_skips_ineligible_tasks(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path, task_count=12)
    _canonical_submission_snapshot(database)
    with closing(database.factory()) as connection, connection:  # type: ignore[operator]
        connection.execute(
            "UPDATE repair_tasks SET status='submitted', attempts=1, submitted_at=? WHERE id=?",
            ("2026-07-21T00:00:00+00:00", database.task_ids[0]),
        )
        connection.execute(
            "UPDATE repair_tasks SET status='page_changed', attempts=1 WHERE id=?",
            (database.task_ids[1],),
        )

    preview = SubmissionRepository(database.factory).preview_batch(  # type: ignore[arg-type]
        ScanTarget(1, 1), database.batch_id, limit=10
    )

    assert preview.limit == 10
    assert [item.task_id for item in preview.items] == list(database.task_ids[2:12])
    assert len(preview.selection_digest) == 64
    assert preview.account_id == 1 and preview.shop_id == 1


def test_batch_preview_rejects_drift_from_canonical_approved_snapshot(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path, task_count=12)
    _canonical_submission_snapshot(database)
    with closing(database.factory()) as connection, connection:  # type: ignore[operator]
        connection.execute(
            "UPDATE repair_tasks SET proposed_name='Drifted' WHERE id=?",
            (database.task_ids[4],),
        )

    with pytest.raises(SubmissionConflict, match="approved snapshot"):
        SubmissionRepository(database.factory).preview_batch(  # type: ignore[arg-type]
            ScanTarget(1, 1), database.batch_id, limit=10
        )


def test_three_item_pilot_preview_selects_exactly_next_three_eligible(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path, task_count=5)
    _canonical_submission_snapshot(database)
    with closing(database.factory()) as connection, connection:  # type: ignore[operator]
        connection.execute(
            "UPDATE repair_tasks SET status='submitted', attempts=1, submitted_at=? WHERE id=?",
            ("2026-07-21T00:00:00+00:00", database.task_ids[0]),
        )
        connection.execute(
            "UPDATE repair_tasks SET status='page_changed', attempts=1 WHERE id=?",
            (database.task_ids[1],),
        )

    preview = SubmissionRepository(  # type: ignore[arg-type]
        database.factory
    ).preview_three_item_pilot(ScanTarget(1, 1), database.batch_id)

    assert preview.limit == 3
    assert [item.position for item in preview.items] == [1, 2, 3]
    assert [item.task_id for item in preview.items] == list(database.task_ids[2:5])
    assert len(preview.selection_digest) == 64


def test_create_three_item_pilot_snapshots_only_previewed_items(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path, task_count=5)
    repository = SubmissionRepository(database.factory)  # type: ignore[arg-type]
    preview = repository.preview_three_item_pilot(ScanTarget(1, 1), database.batch_id)

    run = repository.create_three_item_pilot(
        ScanTarget(1, 1),
        database.batch_id,
        reviewer_name="马允杰",
        expected_selection_digest=preview.selection_digest,
    )
    detail = repository.get(run.id)

    assert detail.run.total_count == 3
    assert detail.run.state is SubmissionState.RUNNING
    assert detail.run.canary_task_id is None
    assert [item.task_id for item in detail.items] == list(database.task_ids[:3])


def test_create_three_item_pilot_rejects_stale_selection_digest(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path, task_count=4)
    repository = SubmissionRepository(database.factory)  # type: ignore[arg-type]

    with pytest.raises(SubmissionConflict, match="selection changed"):
        repository.create_three_item_pilot(
            ScanTarget(1, 1),
            database.batch_id,
            reviewer_name="马允杰",
            expected_selection_digest="0" * 64,
        )


def test_single_diagnostic_preview_selects_first_canonical_eligible_task(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path, task_count=4)
    _canonical_submission_snapshot(database)
    with closing(database.factory()) as connection, connection:  # type: ignore[operator]
        connection.execute(
            "UPDATE repair_tasks SET status='submitted', attempts=1, submitted_at=? WHERE id=?",
            ("2026-07-21T00:00:00+00:00", database.task_ids[0]),
        )
        connection.execute(
            "UPDATE repair_tasks SET status='page_changed', attempts=1 WHERE id=?",
            (database.task_ids[1],),
        )

    repository = SubmissionRepository(database.factory)  # type: ignore[arg-type]
    preview = repository.preview_single_diagnostic(
        ScanTarget(1, 1), database.batch_id
    )

    assert preview.account_id == 1
    assert preview.shop_id == 1
    assert preview.review_batch_id == database.batch_id
    assert preview.candidate.position == 1
    assert preview.candidate.task_id == database.task_ids[2]
    assert preview.candidate.item_id == "item-3"
    assert len(preview.selection_digest) == 64
    assert preview == repository.preview_single_diagnostic(
        ScanTarget(1, 1), database.batch_id
    )


def test_create_single_diagnostic_snapshots_exactly_one_canary(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path, task_count=4)
    _canonical_submission_snapshot(database)
    repository = SubmissionRepository(database.factory)  # type: ignore[arg-type]
    preview = repository.preview_single_diagnostic(
        ScanTarget(1, 1), database.batch_id
    )

    run = repository.create_single_diagnostic(
        ScanTarget(1, 1),
        database.batch_id,
        expected_task_id=preview.candidate.task_id,
        expected_item_id=preview.candidate.item_id,
        expected_selection_digest=preview.selection_digest,
    )
    detail = repository.get(run.id)

    assert run.state is SubmissionState.CANARY_RUNNING
    assert run.canary_task_id == preview.candidate.task_id
    assert run.total_count == 1
    assert [item.task_id for item in detail.items] == [preview.candidate.task_id]
    claimed = repository.claim_canary(run.id)
    assert claimed.task_id == preview.candidate.task_id
    with pytest.raises(SubmissionConflict):
        repository.claim_canary(run.id)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("expected_task_id", 999),
        ("expected_item_id", "wrong-item"),
        ("expected_selection_digest", "0" * 64),
    ],
)
def test_create_single_diagnostic_rejects_stale_selection(
    tmp_path, field: str, value: int | str
) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path, task_count=4)
    _canonical_submission_snapshot(database)
    repository = SubmissionRepository(database.factory)  # type: ignore[arg-type]
    preview = repository.preview_single_diagnostic(
        ScanTarget(1, 1), database.batch_id
    )
    arguments: dict[str, int | str] = {
        "expected_task_id": preview.candidate.task_id,
        "expected_item_id": preview.candidate.item_id,
        "expected_selection_digest": preview.selection_digest,
    }
    arguments[field] = value

    with pytest.raises(SubmissionConflict, match="selection changed"):
        repository.create_single_diagnostic(
            ScanTarget(1, 1), database.batch_id, **arguments  # type: ignore[arg-type]
        )

    with closing(database.factory()) as connection:  # type: ignore[arg-type]
        count = connection.execute(
            "SELECT count(*) FROM submission_runs WHERE state='canary_running'"
        ).fetchone()[0]
    assert count == 0


def test_single_diagnostic_rejects_canonical_snapshot_drift(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path, task_count=4)
    _canonical_submission_snapshot(database)
    repository = SubmissionRepository(database.factory)  # type: ignore[arg-type]
    preview = repository.preview_single_diagnostic(
        ScanTarget(1, 1), database.batch_id
    )
    with closing(database.factory()) as connection, connection:  # type: ignore[operator]
        connection.execute(
            "UPDATE repair_tasks SET proposed_name='Changed' WHERE id=?",
            (preview.candidate.task_id,),
        )

    with pytest.raises(SubmissionConflict, match="approved snapshot"):
        repository.create_single_diagnostic(
            ScanTarget(1, 1),
            database.batch_id,
            expected_task_id=preview.candidate.task_id,
            expected_item_id=preview.candidate.item_id,
            expected_selection_digest=preview.selection_digest,
        )


def test_create_batch_snapshots_exactly_ten_items_in_running_state(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path, task_count=12)
    _canonical_submission_snapshot(database)
    repository = SubmissionRepository(database.factory)  # type: ignore[arg-type]
    preview = repository.preview_batch(ScanTarget(1, 1), database.batch_id, limit=10)

    run = repository.create_batch(
        ScanTarget(1, 1),
        database.batch_id,
        limit=10,
        reviewer_name="马允杰",
        expected_selection_digest=preview.selection_digest,
    )
    detail = repository.get(run.id)

    assert run.state is SubmissionState.RUNNING
    assert run.canary_task_id is None
    assert run.confirmed_by == "马允杰"
    assert run.total_count == 10
    assert [item.task_id for item in detail.items] == [
        item.task_id for item in preview.items
    ]


def test_create_batch_rejects_stale_selection_digest(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path, task_count=12)
    _canonical_submission_snapshot(database)
    repository = SubmissionRepository(database.factory)  # type: ignore[arg-type]

    with pytest.raises(SubmissionConflict, match="selection changed"):
        repository.create_batch(
            ScanTarget(1, 1),
            database.batch_id,
            limit=10,
            reviewer_name="马允杰",
            expected_selection_digest="0" * 64,
        )


def test_create_batch_rejects_second_active_run(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path, task_count=12)
    _canonical_submission_snapshot(database)
    repository = SubmissionRepository(database.factory)  # type: ignore[arg-type]
    preview = repository.preview_batch(ScanTarget(1, 1), database.batch_id, limit=10)
    repository.create_batch(
        ScanTarget(1, 1),
        database.batch_id,
        limit=10,
        reviewer_name="马允杰",
        expected_selection_digest=preview.selection_digest,
    )

    with pytest.raises(SubmissionConflict, match="already exists"):
        repository.create_batch(
            ScanTarget(1, 1),
            database.batch_id,
            limit=10,
            reviewer_name="马允杰",
            expected_selection_digest=preview.selection_digest,
        )


def test_create_batch_rejects_task_drift_after_preview(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path, task_count=12)
    _canonical_submission_snapshot(database)
    repository = SubmissionRepository(database.factory)  # type: ignore[arg-type]
    preview = repository.preview_batch(ScanTarget(1, 1), database.batch_id, limit=10)
    with closing(database.factory()) as connection, connection:  # type: ignore[operator]
        connection.execute(
            "UPDATE repair_tasks SET proposed_name='Changed' WHERE id=?",
            (preview.items[0].task_id,),
        )

    with pytest.raises(SubmissionConflict, match="approved snapshot"):
        repository.create_batch(
            ScanTarget(1, 1),
            database.batch_id,
            limit=10,
            reviewer_name="马允杰",
            expected_selection_digest=preview.selection_digest,
        )


def test_continuable_item_failure_keeps_bounded_run_claimable(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path, task_count=12)
    _canonical_submission_snapshot(database)
    repository = SubmissionRepository(database.factory)  # type: ignore[arg-type]
    preview = repository.preview_batch(ScanTarget(1, 1), database.batch_id, limit=10)
    run = repository.create_batch(
        ScanTarget(1, 1),
        database.batch_id,
        limit=10,
        reviewer_name="马允杰",
        expected_selection_digest=preview.selection_digest,
    )
    first = repository.claim_next(run.id)
    assert first is not None

    continued = repository.record_failure(
        run.id,
        first.task_id,
        uncertain=False,
        error_type="InvalidTitle",
        error_message="rejected",
        task_status=TaskStatus.PAGE_CHANGED,
        continue_run=True,
    )
    second = repository.claim_next(run.id)

    assert continued.state is SubmissionState.RUNNING
    assert second is not None and second.position == 2


def test_continuable_last_failure_completes_run(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path, task_count=10)
    _canonical_submission_snapshot(database)
    repository = SubmissionRepository(database.factory)  # type: ignore[arg-type]
    preview = repository.preview_batch(ScanTarget(1, 1), database.batch_id, limit=10)
    run = repository.create_batch(
        ScanTarget(1, 1),
        database.batch_id,
        limit=10,
        reviewer_name="马允杰",
        expected_selection_digest=preview.selection_digest,
    )
    for expected_position in range(1, 10):
        item = repository.claim_next(run.id)
        assert item is not None and item.position == expected_position
        repository.record_submitted(run.id, item.task_id)
    last = repository.claim_next(run.id)
    assert last is not None and last.position == 10

    completed = repository.record_failure(
        run.id,
        last.task_id,
        uncertain=False,
        error_type="InvalidTitle",
        error_message="rejected",
        task_status=TaskStatus.PAGE_CHANGED,
        continue_run=True,
    )

    assert completed.state is SubmissionState.COMPLETED_WITH_FAILURES
    assert repository.get(run.id).items[-1].state is SubmissionItemState.FAILED


def test_stop_request_preserves_completed_run_with_failures(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path, task_count=10)
    _canonical_submission_snapshot(database)
    repository = SubmissionRepository(database.factory)  # type: ignore[arg-type]
    preview = repository.preview_batch(ScanTarget(1, 1), database.batch_id, limit=10)
    run = repository.create_batch(
        ScanTarget(1, 1),
        database.batch_id,
        limit=10,
        reviewer_name="Reviewer",
        expected_selection_digest=preview.selection_digest,
    )
    for _ in range(1, 10):
        item = repository.claim_next(run.id)
        assert item is not None
        repository.record_submitted(run.id, item.task_id)
    last = repository.claim_next(run.id)
    assert last is not None
    completed = repository.record_failure(
        run.id,
        last.task_id,
        uncertain=False,
        error_type="InvalidTitle",
        error_message="rejected",
        task_status=TaskStatus.PAGE_CHANGED,
        continue_run=True,
    )

    stopped = repository.request_stop(run.id)

    assert stopped.state is SubmissionState.COMPLETED_WITH_FAILURES
    assert stopped.completed_at == completed.completed_at
    assert stopped.stop_requested is False


def test_last_submitted_item_preserves_earlier_failure_in_completion_state(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path, task_count=10)
    _canonical_submission_snapshot(database)
    repository = SubmissionRepository(database.factory)  # type: ignore[arg-type]
    preview = repository.preview_batch(ScanTarget(1, 1), database.batch_id, limit=10)
    run = repository.create_batch(
        ScanTarget(1, 1),
        database.batch_id,
        limit=10,
        reviewer_name="Reviewer",
        expected_selection_digest=preview.selection_digest,
    )
    first = repository.claim_next(run.id)
    assert first is not None
    repository.record_failure(
        run.id,
        first.task_id,
        uncertain=False,
        error_type="InvalidTitle",
        error_message="rejected",
        task_status=TaskStatus.PAGE_CHANGED,
        continue_run=True,
    )
    for expected_position in range(2, 11):
        item = repository.claim_next(run.id)
        assert item is not None and item.position == expected_position
        completed = repository.record_submitted(run.id, item.task_id)

    assert completed.state is SubmissionState.COMPLETED_WITH_FAILURES


def test_claim_without_pending_items_preserves_failure_completion_state(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path, task_count=10)
    _canonical_submission_snapshot(database)
    repository = SubmissionRepository(database.factory)  # type: ignore[arg-type]
    preview = repository.preview_batch(ScanTarget(1, 1), database.batch_id, limit=10)
    run = repository.create_batch(
        ScanTarget(1, 1),
        database.batch_id,
        limit=10,
        reviewer_name="Reviewer",
        expected_selection_digest=preview.selection_digest,
    )
    first = repository.claim_next(run.id)
    assert first is not None
    repository.record_failure(
        run.id,
        first.task_id,
        uncertain=False,
        error_type="InvalidTitle",
        error_message="rejected",
        task_status=TaskStatus.PAGE_CHANGED,
        continue_run=True,
    )
    for _ in range(2, 11):
        item = repository.claim_next(run.id)
        assert item is not None
        repository.record_submitted(run.id, item.task_id)
    with closing(database.factory()) as connection, connection:  # type: ignore[operator]
        connection.execute(
            """UPDATE submission_runs
               SET state=?, completed_at=NULL WHERE id=?""",
            (SubmissionState.RUNNING, run.id),
        )

    assert repository.claim_next(run.id) is None
    assert repository.get(run.id).run.state is SubmissionState.COMPLETED_WITH_FAILURES


def test_completed_run_cannot_continue_after_safe_failure(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path, task_count=10)
    _canonical_submission_snapshot(database)
    repository = SubmissionRepository(database.factory)  # type: ignore[arg-type]
    preview = repository.preview_batch(ScanTarget(1, 1), database.batch_id, limit=10)
    run = repository.create_batch(
        ScanTarget(1, 1),
        database.batch_id,
        limit=10,
        reviewer_name="Reviewer",
        expected_selection_digest=preview.selection_digest,
    )
    item = repository.claim_next(run.id)
    assert item is not None
    with closing(database.factory()) as connection, connection:  # type: ignore[operator]
        connection.execute(
            """UPDATE submission_runs
               SET completed_at='2026-07-22T00:00:00+00:00' WHERE id=?""",
            (run.id,),
        )

    stopped = repository.record_failure(
        run.id,
        item.task_id,
        uncertain=False,
        error_type="InvalidTitle",
        error_message="rejected",
        task_status=TaskStatus.PAGE_CHANGED,
        continue_run=True,
    )

    assert stopped.state is SubmissionState.STOPPED
    assert stopped.stop_requested is True


def test_submitting_failure_cannot_continue_run(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path, task_count=10)
    _canonical_submission_snapshot(database)
    repository = SubmissionRepository(database.factory)  # type: ignore[arg-type]
    preview = repository.preview_batch(ScanTarget(1, 1), database.batch_id, limit=10)
    run = repository.create_batch(
        ScanTarget(1, 1),
        database.batch_id,
        limit=10,
        reviewer_name="Reviewer",
        expected_selection_digest=preview.selection_digest,
    )
    item = repository.claim_next(run.id)
    assert item is not None
    repository.record_submission_started(
        run.id,
        item.task_id,
        {"item_id": item.item_id, "changed_paths": ["title"]},
    )

    stopped = repository.record_failure(
        run.id,
        item.task_id,
        uncertain=False,
        error_type="TimeoutError",
        error_message="outcome unknown",
        continue_run=True,
    )

    assert stopped.state is SubmissionState.STOPPED_UNCERTAIN
    assert stopped.stop_requested is True


def test_claim_canary_is_atomic_and_increments_attempts(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path)
    repository = SubmissionRepository(database.factory)
    run = repository.create(ScanTarget(1, 1), database.batch_id)

    item = repository.claim_canary(run.id)

    assert item.position == 1
    assert item.state is SubmissionItemState.PROCESSING
    assert item.phase is SubmissionPhase.PREFLIGHT
    with pytest.raises(SubmissionConflict):
        repository.claim_canary(run.id)
    with closing(database.factory()) as connection:  # type: ignore[operator]
        row = connection.execute(
            "SELECT status, attempts FROM repair_tasks WHERE id=?", (item.task_id,)
        ).fetchone()
    assert tuple(row) == (TaskStatus.PROCESSING, 1)


def test_submitted_canary_pauses_and_confirmation_allows_next(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path)
    repository = SubmissionRepository(database.factory)
    run = repository.create(ScanTarget(1, 1), database.batch_id)
    canary = repository.claim_canary(run.id)

    paused = repository.record_submitted(run.id, canary.task_id)

    assert paused.state is SubmissionState.AWAITING_CANARY_CONFIRMATION
    with pytest.raises(SubmissionConflict):
        repository.claim_next(run.id)
    running = repository.confirm_canary(run.id, "马允杰")
    second = repository.claim_next(run.id)
    assert running.state is SubmissionState.RUNNING
    assert running.confirmed_by == "马允杰"
    assert second is not None and second.position == 2


def test_repository_checkpoints_draft_and_submission_start(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path)
    repository = SubmissionRepository(database.factory)
    run = repository.create(ScanTarget(1, 1), database.batch_id)
    item = repository.claim_canary(run.id)

    repository.record_draft_saved(
        run.id,
        item.task_id,
        {"endpoint": "/api/draft_storage/update", "status": 200},
    )
    draft = repository.get(run.id).items[0]
    assert draft.phase is SubmissionPhase.DRAFT_SAVED
    assert draft.draft_saved_at is not None
    assert draft.evidence["draft"]["status"] == 200

    repository.record_submission_started(
        run.id,
        item.task_id,
        {"item_id": item.item_id, "changed_paths": ["name"]},
    )
    submitting = repository.get(run.id).items[0]
    assert submitting.phase is SubmissionPhase.SUBMITTING
    assert submitting.submission_started_at is not None
    assert submitting.evidence["submission"]["item_id"] == item.item_id


def test_repository_can_start_submission_directly_from_preflight(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path)
    repository = SubmissionRepository(database.factory)
    run = repository.create(ScanTarget(1, 1), database.batch_id)
    item = repository.claim_canary(run.id)

    repository.record_submission_started(
        run.id,
        item.task_id,
        {"item_id": item.item_id, "changed_paths": ["name"]},
    )

    submitting = repository.get(run.id).items[0]
    assert submitting.phase is SubmissionPhase.SUBMITTING
    assert submitting.draft_saved_at is None
    assert submitting.submission_started_at is not None
    assert "draft" not in submitting.evidence
    assert submitting.evidence["submission"]["item_id"] == item.item_id


def test_repository_rejects_sensitive_evidence(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path)
    repository = SubmissionRepository(database.factory)
    run = repository.create(ScanTarget(1, 1), database.batch_id)
    item = repository.claim_canary(run.id)

    with pytest.raises(ValueError, match="sensitive"):
        repository.record_draft_saved(
            run.id,
            item.task_id,
            {"cookie": "secret"},
        )


def test_repository_merges_redacted_diagnostic_without_changing_phase(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path)
    repository = SubmissionRepository(database.factory)
    run = repository.create(ScanTarget(1, 1), database.batch_id)
    item = repository.claim_canary(run.id)
    repository.record_submission_started(
        run.id,
        item.task_id,
        {"item_id": item.item_id, "changed_paths": ["title"]},
    )

    repository.record_diagnostic_evidence(
        run.id,
        item.task_id,
        {
            "target": {
                "company_id": "company-1",
                "item_id": item.item_id,
                "offer_id": item.offer_id,
            },
            "click_count": 1,
            "outcome": "accepted",
            "contract": {"events": []},
        },
    )

    stored = repository.get(run.id).items[0]
    assert stored.phase is SubmissionPhase.SUBMITTING
    assert stored.evidence["submission"]["item_id"] == item.item_id
    assert stored.evidence["diagnostic"]["click_count"] == 1


@pytest.mark.parametrize(
    "evidence",
    [
        {"nested": {"authorization": "secret"}},
        {"value": "Bearer secret-value"},
        {"value": "p8.212604839.secret-value"},
        {"value": "sc1.secret-session"},
    ],
)
def test_repository_rejects_sensitive_diagnostic_keys_and_values(
    tmp_path, evidence: dict[str, object]
) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path)
    repository = SubmissionRepository(database.factory)
    run = repository.create(ScanTarget(1, 1), database.batch_id)
    item = repository.claim_canary(run.id)
    repository.record_submission_started(
        run.id,
        item.task_id,
        {"item_id": item.item_id, "changed_paths": ["title"]},
    )

    with pytest.raises(ValueError, match="sensitive"):
        repository.record_diagnostic_evidence(run.id, item.task_id, evidence)


def test_safe_failure_persists_preclick_evidence_atomically(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path)
    repository = SubmissionRepository(database.factory)
    run = repository.create(ScanTarget(1, 1), database.batch_id)
    item = repository.claim_canary(run.id)
    safe_evidence = {
        "submit_clicked": False,
        "required_consecutive_matches": 5,
        "samples": [
            {
                "stage": "after_clear",
                "length": 0,
                "sha256": "0" * 64,
                "equals_original": False,
                "equals_candidate": False,
                "is_empty": True,
                "sample_index": 0,
                "consecutive_matches": 0,
            }
        ],
    }

    repository.record_failure(
        run.id,
        item.task_id,
        uncertain=False,
        error_type="InputStabilityFailed",
        error_message="edited title did not remain stable before submission",
        task_status=TaskStatus.PAGE_CHANGED,
        evidence={"preclick_input": safe_evidence},
    )

    failed = repository.get(run.id).items[0]
    assert failed.state is SubmissionItemState.FAILED
    assert failed.phase is SubmissionPhase.FAILED_SAFE
    assert failed.submission_started_at is None
    assert failed.evidence["preclick_input"] == safe_evidence


def test_sensitive_safe_failure_evidence_rolls_back_every_change(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path)
    repository = SubmissionRepository(database.factory)
    run = repository.create(ScanTarget(1, 1), database.batch_id)
    item = repository.claim_canary(run.id)

    with pytest.raises(ValueError, match="sensitive"):
        repository.record_failure(
            run.id,
            item.task_id,
            uncertain=False,
            error_type="InputStabilityFailed",
            error_message="title unstable",
            task_status=TaskStatus.PAGE_CHANGED,
            evidence={"preclick_input": {"authorization": "secret"}},
        )

    current = repository.get(run.id).items[0]
    assert current.state is SubmissionItemState.PROCESSING
    assert current.phase is SubmissionPhase.PREFLIGHT
    assert current.evidence == {}
    with closing(database.factory()) as connection:  # type: ignore[operator]
        task = connection.execute(
            "SELECT status, attempts FROM repair_tasks WHERE id=?", (item.task_id,)
        ).fetchone()
    assert tuple(task) == (TaskStatus.PROCESSING, 1)


def test_contract_failure_evidence_round_trips_without_payload_values(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path)
    repository = SubmissionRepository(database.factory)
    run = repository.create(ScanTarget(1, 1), database.batch_id)
    item = repository.claim_canary(run.id)
    evidence = {
        "contract_failure": {
            "reason_code": "title_structure_mismatch",
            "path": "/api/v1/item/update",
            "expected_count": 1,
            "observed_count": 2,
            "payload_keys": ["data", "name", "values"],
            "title_paths": ["data.values.$json.name"],
            "structure_sha256": "a" * 64,
        }
    }

    repository.record_failure(
        run.id,
        item.task_id,
        uncertain=False,
        error_type="SubmissionContractChanged",
        error_message="captured submission template is invalid",
        task_status=TaskStatus.PAGE_CHANGED,
        evidence=evidence,
    )

    failed = repository.get(run.id).items[0]
    assert failed.evidence == evidence


def test_rearm_verified_safe_canary_restores_only_failed_first_task(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path)
    repository = SubmissionRepository(database.factory)
    old_run = repository.create(ScanTarget(1, 1), database.batch_id)
    item = repository.claim_canary(old_run.id)
    repository.record_failure(
        old_run.id,
        item.task_id,
        uncertain=False,
        error_type="PageChanged",
        error_message="captured submission template is invalid",
        task_status=TaskStatus.PAGE_CHANGED,
    )

    repository.rearm_verified_safe_canary(
        run_id=old_run.id,
        task_id=item.task_id,
        item_id=item.item_id,
        offer_id=item.offer_id,
        expected_original_name=item.original_name,
        observed_remote_title=item.original_name,
        confirmed_by="马允杰",
    )

    old_item = repository.get(old_run.id).items[0]
    assert old_item.evidence["manual_remote_readback"]["confirmed_by"] == "马允杰"
    assert old_item.evidence["manual_remote_readback"]["remote_title"] == item.original_name
    with closing(database.factory()) as connection:  # type: ignore[operator]
        rows = connection.execute(
            "SELECT id, status, attempts, submitted_at FROM repair_tasks ORDER BY id"
        ).fetchall()
    assert [tuple(row) for row in rows] == [
        (database.task_ids[0], TaskStatus.READY, 0, None),
        (database.task_ids[1], TaskStatus.READY, 0, None),
        (database.task_ids[2], TaskStatus.READY, 0, None),
    ]
    new_run = repository.create(ScanTarget(1, 1), database.batch_id)
    assert new_run.id != old_run.id


def test_rearm_refuses_item_that_reached_submission_checkpoint(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path)
    repository = SubmissionRepository(database.factory)
    run = repository.create(ScanTarget(1, 1), database.batch_id)
    item = repository.claim_canary(run.id)
    repository.record_submission_started(
        run.id,
        item.task_id,
        {"item_id": item.item_id, "changed_paths": ["title"]},
    )
    repository.record_failure(
        run.id,
        item.task_id,
        uncertain=True,
        error_type="TimeoutError",
        error_message="outcome unknown",
    )

    with pytest.raises(SubmissionConflict, match="not a verified safe failure"):
        repository.rearm_verified_safe_canary(
            run_id=run.id,
            task_id=item.task_id,
            item_id=item.item_id,
            offer_id=item.offer_id,
            expected_original_name=item.original_name,
            observed_remote_title=item.original_name,
            confirmed_by="马允杰",
        )


def _run16_contract_events(item_id: str) -> list[dict[str, object]]:
    def event(
        sequence: int,
        kind: str,
        path: str,
        *,
        status: int | None = None,
        item_ids: list[str] | None = None,
        title_paths: list[str] | None = None,
    ) -> dict[str, object]:
        return {
            "sequence": sequence,
            "kind": kind,
            "method": "POST",
            "path": path,
            "status": status,
            "safe_headers": {},
            "payload_kind": "object",
            "payload_keys": [],
            "title_paths": title_paths or [],
            "item_ids": item_ids or [],
        }

    return [
        event(
            1,
            "request",
            "/api/v1/item/update",
            item_ids=[item_id],
            title_paths=["name"],
        ),
        event(2, "request", "/api/draft_storage/complete"),
        event(3, "response", "/api/v1/item/update", status=200, item_ids=[item_id]),
        event(4, "response", "/api/draft_storage/complete", status=200),
    ]


def _uncertain_verified_canary(tmp_path):  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path)
    repository = SubmissionRepository(
        database.factory,
        clock=lambda: datetime(2026, 7, 17, 8, 0, tzinfo=UTC),
    )
    run = repository.create(ScanTarget(1, 1), database.batch_id)
    item = repository.claim_canary(run.id)
    repository.record_submission_started(
        run.id,
        item.task_id,
        {"item_id": item.item_id, "changed_paths": ["title"]},
    )
    before = {
        "item_id": item.item_id,
        "offer_id": item.offer_id,
        "title": item.original_name,
        "category": "文具 > 笔盒 > 铅笔盒",
        "price": "19,86",
        "original_price": "39,72",
        "length": "260",
        "width": "100",
        "height": "30",
        "weight": "165",
        "moderation": "before_submission",
    }
    after = {**before, "title": item.proposed_name}
    samples = [
        {
            "stage": "after_clear",
            "equals_candidate": False,
            "consecutive_matches": 0,
        },
        {
            "stage": "after_typing",
            "equals_candidate": True,
            "consecutive_matches": 0,
        },
        *[
            {
                "stage": "stability_check",
                "equals_candidate": True,
                "consecutive_matches": count,
            }
            for count in range(1, 6)
        ],
    ]
    repository.record_diagnostic_evidence(
        run.id,
        item.task_id,
        {
            "target": {
                "company_id": "company-1",
                "item_id": item.item_id,
                "offer_id": item.offer_id,
            },
            "click_count": 1,
            "outcome": "uncertain",
            "preclick_input": {
                "submit_clicked": True,
                "required_consecutive_matches": 5,
                "samples": samples,
            },
            "contract": {"events": _run16_contract_events(item.item_id)},
            "verification": {
                "before": before,
                "after": after,
                "changed_fields": ["title"],
            },
        },
    )
    repository.record_failure(
        run.id,
        item.task_id,
        uncertain=True,
        error_type="RealSubmissionOutcomeUnknown",
        error_message="remote moderation state is not explicit",
    )
    return database, repository, run, item


def _redirected_contract_events(item_id: str) -> list[dict[str, object]]:
    def redirect_event(
        sequence: int,
        kind: str,
        path: str,
        *,
        status: int | None = None,
        item_ids: list[str] | None = None,
        title_paths: list[str] | None = None,
    ) -> dict[str, object]:
        return {
            "sequence": sequence,
            "kind": kind,
            "method": "POST",
            "path": path,
            "status": status,
            "safe_headers": {},
            "payload_kind": "object",
            "payload_keys": [],
            "title_paths": title_paths or [],
            "item_ids": item_ids or [],
        }

    return [
        redirect_event(
            1,
            "request",
            "/api/v1/item/update",
            item_ids=[item_id],
            title_paths=["name"],
        ),
        redirect_event(
            2,
            "request",
            "/api/v1/item/update",
            item_ids=[item_id],
            title_paths=["name"],
        ),
        redirect_event(3, "response", "/api/v1/item/update", status=307),
        redirect_event(4, "request", "/api/draft_storage/complete"),
        redirect_event(
            5,
            "response",
            "/api/v1/item/update",
            status=200,
            item_ids=[item_id],
        ),
        redirect_event(6, "response", "/api/draft_storage/complete", status=200),
    ]


def _uncertain_verified_pilot(tmp_path):  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path)
    repository = SubmissionRepository(
        database.factory,
        clock=lambda: datetime(2026, 7, 21, 10, 0, tzinfo=UTC),
    )
    preview = repository.preview_three_item_pilot(
        ScanTarget(1, 1), database.batch_id
    )
    run = repository.create_three_item_pilot(
        ScanTarget(1, 1),
        database.batch_id,
        reviewer_name="马允杰",
        expected_selection_digest=preview.selection_digest,
    )
    items = []
    for index in range(3):
        item = repository.claim_next(run.id)
        assert item is not None
        items.append(item)
        repository.record_submission_started(
            run.id,
            item.task_id,
            {"item_id": item.item_id, "changed_paths": ["title"]},
        )
        before = {
            "item_id": item.item_id,
            "offer_id": item.offer_id,
            "title": item.original_name,
            "category": "文具 > 笔盒 > 铅笔盒",
            "price": "19,86",
            "original_price": "39,72",
            "length": "260",
            "width": "100",
            "height": "30",
            "weight": "165",
            "moderation": "before_submission",
        }
        samples = [
            {
                "stage": "stability_check",
                "equals_candidate": True,
                "consecutive_matches": count,
            }
            for count in range(1, 6)
        ]
        repository.record_diagnostic_evidence(
            run.id,
            item.task_id,
            {
                "target": {
                    "company_id": "company-1",
                    "item_id": item.item_id,
                    "offer_id": item.offer_id,
                },
                "click_count": 1,
                "outcome": "uncertain",
                "preclick_input": {
                    "submit_clicked": True,
                    "required_consecutive_matches": 5,
                    "samples": samples,
                },
                "contract": {"events": _redirected_contract_events(item.item_id)},
                "verification": {
                    "before": before,
                    "after": {**before, "title": item.proposed_name},
                    "changed_fields": ["title"],
                },
            },
        )
        repository.record_failure(
            run.id,
            item.task_id,
            uncertain=True,
            error_type="RealSubmissionOutcomeUnknown",
            error_message="required submission acknowledgements were not observed",
        )
        if index < 2:
            # Reconciliation also supports pilots persisted before SUBMITTING
            # failures became a hard stop boundary.
            with closing(database.factory()) as connection, connection:  # type: ignore[operator]
                connection.execute(
                    """UPDATE submission_runs
                       SET state=?, stop_requested=0, completed_at=NULL
                       WHERE id=?""",
                    (SubmissionState.RUNNING, run.id),
                )
    return database, repository, run, tuple(items)


def test_reconcile_verified_pilot_success_is_atomic(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database, repository, run, items = _uncertain_verified_pilot(tmp_path)

    reconciled = repository.reconcile_verified_pilot_success(
        run_id=run.id,
        expected_task_ids=tuple(item.task_id for item in items),
        confirmed_by="马允杰",
        remote_status_note="redirect update and complete acknowledgements verified",
    )

    assert reconciled.state is SubmissionState.COMPLETED
    assert reconciled.stop_requested is False
    assert reconciled.last_error_type is None
    detail = repository.get(run.id)
    assert all(item.state is SubmissionItemState.SUBMITTED for item in detail.items)
    assert all(item.phase is SubmissionPhase.SUBMITTED for item in detail.items)
    assert all(
        item.update_ack is True and item.draft_ack is True for item in detail.items
    )
    with closing(database.factory()) as connection:  # type: ignore[operator]
        tasks = connection.execute(
            "SELECT status,attempts,submitted_at FROM repair_tasks ORDER BY id"
        ).fetchall()
    assert all(row[0] == TaskStatus.SUBMITTED for row in tasks)
    assert all(row[1] == 1 for row in tasks)
    assert all(row[2] is not None for row in tasks)


def test_reconcile_verified_pilot_rolls_back_if_one_item_is_invalid(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    database, repository, run, items = _uncertain_verified_pilot(tmp_path)
    with closing(database.factory()) as connection, connection:  # type: ignore[operator]
        raw = connection.execute(
            "SELECT evidence_json FROM submission_run_items WHERE run_id=? AND task_id=?",
            (run.id, items[1].task_id),
        ).fetchone()[0]
        evidence = json.loads(raw)
        evidence["diagnostic"]["verification"]["after"]["category"] = "different"
        connection.execute(
            "UPDATE submission_run_items SET evidence_json=? WHERE run_id=? AND task_id=?",
            (json.dumps(evidence, ensure_ascii=False), run.id, items[1].task_id),
        )

    with pytest.raises(SubmissionConflict, match="Protected product fields changed"):
        repository.reconcile_verified_pilot_success(
            run_id=run.id,
            expected_task_ids=tuple(item.task_id for item in items),
            confirmed_by="马允杰",
            remote_status_note="redirect update and complete acknowledgements verified",
        )

    detail = repository.get(run.id)
    assert detail.run.state is SubmissionState.STOPPED_UNCERTAIN
    assert all(item.state is SubmissionItemState.UNCERTAIN for item in detail.items)
    with closing(database.factory()) as connection:  # type: ignore[operator]
        tasks = connection.execute(
            "SELECT status,attempts,submitted_at FROM repair_tasks ORDER BY id"
        ).fetchall()
    assert all(row[0] == TaskStatus.SUBMISSION_FAILED for row in tasks)
    assert all(row[1] == 1 for row in tasks)
    assert all(row[2] is None for row in tasks)


def _mutate_reconciliation_case(database, run_id: int, task_id: int, case: str) -> None:  # type: ignore[no-untyped-def]
    with closing(database.factory()) as connection, connection:  # type: ignore[operator]
        if case == "second_item_started":
            connection.execute(
                """UPDATE submission_run_items
                   SET state=?, started_at='2026-07-17T08:00:00+00:00'
                   WHERE run_id=? AND position=2""",
                (SubmissionItemState.PROCESSING, run_id),
            )
            return
        if case == "wrong_item_state":
            connection.execute(
                """UPDATE submission_run_items SET state=?, phase=?
                   WHERE run_id=? AND task_id=?""",
                (
                    SubmissionItemState.FAILED,
                    SubmissionPhase.FAILED_SAFE,
                    run_id,
                    task_id,
                ),
            )
            return

        raw = connection.execute(
            """SELECT evidence_json FROM submission_run_items
               WHERE run_id=? AND task_id=?""",
            (run_id, task_id),
        ).fetchone()[0]
        evidence = json.loads(raw)
        diagnostic = evidence["diagnostic"]
        if case == "missing_update_ack":
            diagnostic["contract"]["events"] = [
                event
                for event in diagnostic["contract"]["events"]
                if not (
                    event["path"] == "/api/v1/item/update"
                    and event["kind"] == "response"
                )
            ]
        elif case == "missing_complete_ack":
            diagnostic["contract"]["events"] = [
                event
                for event in diagnostic["contract"]["events"]
                if not (
                    event["path"] == "/api/draft_storage/complete"
                    and event["kind"] == "response"
                )
            ]
        elif case == "protected_field_drift":
            diagnostic["verification"]["after"]["category"] = "different"
        elif case == "unstable_input":
            diagnostic["preclick_input"]["samples"][-1]["consecutive_matches"] = 4
        connection.execute(
            """UPDATE submission_run_items SET evidence_json=?
               WHERE run_id=? AND task_id=?""",
            (
                json.dumps(evidence, ensure_ascii=False, separators=(",", ":")),
                run_id,
                task_id,
            ),
        )


def test_reconcile_verified_canary_success_is_atomic_and_pauses(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database, repository, run, item = _uncertain_verified_canary(tmp_path)

    reconciled = repository.reconcile_verified_canary_success(
        run_id=run.id,
        task_id=item.task_id,
        item_id=item.item_id,
        offer_id=item.offer_id,
        observed_remote_title=item.proposed_name,
        confirmed_by="马允杰",
        title_error_absent=True,
        remote_status_note="准备出售/库存不足",
    )

    assert reconciled.state is SubmissionState.AWAITING_CANARY_CONFIRMATION
    assert reconciled.stop_requested is False
    assert reconciled.confirmed_by is None
    detail = repository.get(run.id)
    assert detail.items[0].state is SubmissionItemState.SUBMITTED
    assert detail.items[0].phase is SubmissionPhase.SUBMITTED
    assert detail.items[0].update_ack is True
    assert detail.items[0].draft_ack is True
    assert (
        detail.items[0].evidence["manual_success_reconciliation"]["confirmed_by"]
        == "马允杰"
    )
    assert all(
        other.state is SubmissionItemState.PENDING for other in detail.items[1:]
    )
    with closing(database.factory()) as connection:  # type: ignore[operator]
        tasks = connection.execute(
            "SELECT id,status,attempts,submitted_at FROM repair_tasks ORDER BY id"
        ).fetchall()
    assert tuple(tasks[0][1:3]) == (TaskStatus.SUBMITTED, 1)
    assert tasks[0][3] is not None
    assert all(
        tuple(row[1:3]) == (TaskStatus.READY, 0) and row[3] is None
        for row in tasks[1:]
    )


@pytest.mark.parametrize(
    "case",
    [
        "remote_title_mismatch",
        "title_error_still_present",
        "missing_update_ack",
        "missing_complete_ack",
        "protected_field_drift",
        "unstable_input",
        "second_item_started",
        "wrong_item_state",
    ],
)
def test_reconcile_verified_canary_rejects_incomplete_proof(
    tmp_path, case: str
) -> None:  # type: ignore[no-untyped-def]
    database, repository, run, item = _uncertain_verified_canary(tmp_path)
    _mutate_reconciliation_case(database, run.id, item.task_id, case)

    with pytest.raises(SubmissionConflict):
        repository.reconcile_verified_canary_success(
            run_id=run.id,
            task_id=item.task_id,
            item_id=item.item_id,
            offer_id=item.offer_id,
            observed_remote_title=(
                "different" if case == "remote_title_mismatch" else item.proposed_name
            ),
            confirmed_by="马允杰",
            title_error_absent=case != "title_error_still_present",
            remote_status_note="准备出售/库存不足",
        )

    assert repository.get(run.id).run.state is SubmissionState.STOPPED_UNCERTAIN


def test_failure_stops_run_and_prevents_new_claim(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path)
    repository = SubmissionRepository(database.factory)
    run = repository.create(ScanTarget(1, 1), database.batch_id)
    canary = repository.claim_canary(run.id)

    stopped = repository.record_failure(
        run.id,
        canary.task_id,
        uncertain=True,
        error_type="TimeoutError",
        error_message="acknowledgement timeout",
    )

    assert stopped.state is SubmissionState.STOPPED_UNCERTAIN
    with pytest.raises(SubmissionConflict):
        repository.claim_next(run.id)
    detail = repository.get(run.id)
    assert detail.items[0].state is SubmissionItemState.UNCERTAIN
    with closing(database.factory()) as connection:  # type: ignore[operator]
        stop_requested = connection.execute(
            "SELECT stop_requested FROM submission_runs WHERE id=?", (run.id,)
        ).fetchone()[0]
    assert stop_requested == 1


def test_terminal_uncertain_run_can_be_retried_without_losing_history(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path)
    repository = SubmissionRepository(database.factory)
    first = repository.create(ScanTarget(1, 1), database.batch_id)
    canary = repository.claim_canary(first.id)
    repository.record_failure(
        first.id,
        canary.task_id,
        uncertain=True,
        error_type="TimeoutError",
        error_message="acknowledgement timeout",
    )
    with closing(database.factory()) as connection, connection:  # type: ignore[operator]
        connection.execute(
            """UPDATE repair_tasks
               SET status=?, attempts=0, last_error_type=NULL, last_error_message=NULL
               WHERE id=? AND status=? AND submitted_at IS NULL""",
            (TaskStatus.READY, canary.task_id, TaskStatus.SUBMISSION_FAILED),
        )

    second = repository.create(ScanTarget(1, 1), database.batch_id)

    assert second.id != first.id
    first_detail = repository.get(first.id)
    second_detail = repository.get(second.id)
    assert first_detail.run.state is SubmissionState.STOPPED_UNCERTAIN
    assert first_detail.items[0].state is SubmissionItemState.UNCERTAIN
    assert first_detail.items[0].error_type == "TimeoutError"
    assert second_detail.run.state is SubmissionState.CANARY_RUNNING
    assert all(item.state is SubmissionItemState.PENDING for item in second_detail.items)


def test_stop_request_prevents_claiming_another_item(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path)
    repository = SubmissionRepository(database.factory)
    run = repository.create(ScanTarget(1, 1), database.batch_id)
    canary = repository.claim_canary(run.id)
    repository.record_submitted(run.id, canary.task_id)
    repository.confirm_canary(run.id, "Reviewer")

    stopped = repository.request_stop(run.id)

    assert stopped.state is SubmissionState.STOPPED
    with pytest.raises(SubmissionConflict):
        repository.claim_next(run.id)


def test_recover_interrupted_preflight_fails_safe(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path)
    repository = SubmissionRepository(database.factory)
    run = repository.create(ScanTarget(1, 1), database.batch_id)
    canary = repository.claim_canary(run.id)

    recovered = repository.recover_interrupted()

    assert recovered == 1
    detail = repository.get(run.id)
    assert detail.run.state is SubmissionState.STOPPED
    assert detail.items[0].state is SubmissionItemState.FAILED
    assert detail.items[0].phase is SubmissionPhase.FAILED_SAFE
    with closing(database.factory()) as connection:  # type: ignore[operator]
        status = connection.execute(
            "SELECT status FROM repair_tasks WHERE id=?", (canary.task_id,)
        ).fetchone()[0]
    assert status == TaskStatus.SUBMISSION_FAILED


@pytest.mark.parametrize(
    ("phase", "expected_phase", "expected_state", "expected_run"),
    [
        (
            "draft_saved",
            SubmissionPhase.DRAFT_SAVED_NOT_SUBMITTED,
            SubmissionItemState.FAILED,
            SubmissionState.STOPPED,
        ),
        (
            "submitting",
            SubmissionPhase.MANUAL_REVIEW_REQUIRED,
            SubmissionItemState.UNCERTAIN,
            SubmissionState.STOPPED_UNCERTAIN,
        ),
    ],
)
def test_recover_interrupted_uses_durable_phase(
    tmp_path,
    phase: str,
    expected_phase: SubmissionPhase,
    expected_state: SubmissionItemState,
    expected_run: SubmissionState,
) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path)
    repository = SubmissionRepository(database.factory)
    run = repository.create(ScanTarget(1, 1), database.batch_id)
    item = repository.claim_canary(run.id)
    with closing(database.factory()) as connection, connection:  # type: ignore[operator]
        connection.execute(
            "UPDATE submission_run_items SET phase=? WHERE run_id=? AND task_id=?",
            (phase, run.id, item.task_id),
        )

    assert repository.recover_interrupted() == 1

    detail = repository.get(run.id)
    assert detail.run.state is expected_run
    assert detail.items[0].state is expected_state
    assert detail.items[0].phase is expected_phase

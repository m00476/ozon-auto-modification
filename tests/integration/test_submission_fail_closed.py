from contextlib import closing

import pytest

from ozon_repair.db import create_connection_factory, migrate
from ozon_repair.domain.models import ScanTarget
from ozon_repair.repair.worker import InvalidTitle, SubmissionResult
from ozon_repair.repositories.reviews import CandidateReviewRepository
from ozon_repair.repositories.submissions import SubmissionRepository
from ozon_repair.submissions.models import SubmissionState
from ozon_repair.submissions.service import SubmissionHooks, SubmissionService


def _approved_database(tmp_path, *, task_count: int = 3):  # type: ignore[no-untyped-def]
    factory = create_connection_factory(tmp_path / "repair.sqlite3")
    with closing(factory()) as connection, connection:
        migrate(connection)
        connection.execute(
            """INSERT INTO accounts
               (id, account_code, email_hint, user_data_dir, status, enabled, created_at)
               VALUES (1, 'account-1', '', 'profiles/account-1', 'authenticated', 1,
                       '2026-07-15')"""
        )
        connection.execute(
            """INSERT INTO shops(id, account_id, company_id, display_name, enabled)
               VALUES (1, 1, 'company-1', 'shop-1', 1)"""
        )
        translation = connection.execute(
            """INSERT INTO translations
               (normalized_chinese, russian_text, source, approval_state,
                vocabulary_version, created_at, approved_at)
               VALUES ('测试类目', 'Новое название', 'vocabulary', 'approved',
                       'v1', '2026-07-15', '2026-07-15')"""
        ).lastrowid
        for position in range(1, task_count + 1):
            connection.execute(
                """INSERT INTO product_errors
                   (shop_id, item_id, offer_id, current_name, chinese_category,
                    error_code, description, first_seen_at, last_seen_at)
                   VALUES (1, ?, ?, ?, '测试类目', 'title', 'bad',
                           '2026-07-15', '2026-07-15')""",
                (f"item-{position}", f"offer-{position}", f"Old {position}"),
            )
            connection.execute(
                """INSERT INTO repair_tasks
                   (shop_id, item_id, rule_version, original_name, proposed_name,
                    translation_id, status, created_at, updated_at)
                   VALUES (1, ?, 'rule-v1', ?, 'Новое название', ?,
                           'awaiting_translation', '2026-07-15', '2026-07-15')""",
                (f"item-{position}", f"Old {position}", translation),
            )
    reviews = CandidateReviewRepository(factory)
    target = ScanTarget(1, 1)
    prepared = reviews.prepare(target)
    reviews.approve(
        target,
        prepared.batch_id,
        "Reviewer",
        tuple(sample.task_id for sample in prepared.samples),
        True,
    )
    return factory, prepared.batch_id


class RecordingWorker:
    def __init__(self, failures: dict[str, object] | None = None) -> None:
        self.failures = failures or {}
        self.item_ids: list[str] = []
        self.hooks: SubmissionHooks | None = None

    async def submit(
        self,
        *,
        item_id: str,
        expected_old_name: str,
        new_name: str,
        company_id: str,
        offer_id: str,
    ) -> SubmissionResult:
        assert expected_old_name.startswith("Old ")
        assert new_name == "Новое название"
        assert company_id == "company-1"
        assert offer_id == f"offer-{item_id.rsplit('-', 1)[1]}"
        self.item_ids.append(item_id)
        outcome = self.failures.get(item_id, SubmissionResult.ACCEPTED)
        if isinstance(outcome, Exception):
            raise outcome
        assert isinstance(outcome, SubmissionResult)
        assert self.hooks is not None
        self.hooks.draft_saved(
            {"endpoint": "/api/draft_storage/update", "item_id": item_id}
        )
        self.hooks.submission_started(
            {"endpoint": "/api/v1/item/update", "item_id": item_id}
        )
        return outcome


def _worker_factory(worker: RecordingWorker):  # type: ignore[no-untyped-def]
    def create(target: ScanTarget, hooks: SubmissionHooks) -> RecordingWorker:
        assert target == ScanTarget(1, 1)
        worker.hooks = hooks
        return worker

    return create


def _counts(factory) -> tuple[dict[str, int], list[tuple[int, int]]]:  # type: ignore[no-untyped-def]
    with closing(factory()) as connection:
        statuses = {
            row[0]: row[1]
            for row in connection.execute(
                "SELECT status, count(*) FROM repair_tasks GROUP BY status"
            )
        }
        attempts = [
            tuple(row)
            for row in connection.execute(
                "SELECT id, attempts FROM repair_tasks ORDER BY id"
            )
        ]
    return statuses, attempts


@pytest.mark.asyncio
async def test_real_repository_pauses_after_one_canary_then_completes(tmp_path) -> None:  # type: ignore[no-untyped-def]
    factory, batch_id = _approved_database(tmp_path)
    worker = RecordingWorker()
    service = SubmissionService(
        repository=SubmissionRepository(factory),
        worker_factory=_worker_factory(worker),
        company_id_for_target=lambda target: "company-1",
        redact=str,
    )

    canary = await service.submit_canary(ScanTarget(1, 1), batch_id)

    assert canary.run.state is SubmissionState.AWAITING_CANARY_CONFIRMATION
    assert worker.item_ids == ["item-1"]
    assert _counts(factory) == (
        {"ready": 2, "submitted": 1},
        [(1, 1), (2, 0), (3, 0)],
    )

    completed = await service.confirm_and_continue(canary.run.id, "马允杰")

    assert completed.run.state is SubmissionState.COMPLETED
    assert worker.item_ids == ["item-1", "item-2", "item-3"]
    assert _counts(factory) == (
        {"submitted": 3},
        [(1, 1), (2, 1), (3, 1)],
    )


@pytest.mark.asyncio
async def test_real_repository_stops_before_third_item_after_failed_ack(tmp_path) -> None:  # type: ignore[no-untyped-def]
    factory, batch_id = _approved_database(tmp_path)
    worker = RecordingWorker({"item-2": SubmissionResult.FAILED_UPDATE_ACK})
    service = SubmissionService(
        repository=SubmissionRepository(factory),
        worker_factory=_worker_factory(worker),
        company_id_for_target=lambda target: "company-1",
        redact=str,
    )
    canary = await service.submit_canary(ScanTarget(1, 1), batch_id)

    stopped = await service.confirm_and_continue(canary.run.id, "马允杰")

    assert stopped.run.state is SubmissionState.STOPPED_UNCERTAIN
    assert worker.item_ids == ["item-1", "item-2"]
    assert stopped.items[1].update_ack is False
    assert stopped.items[1].draft_ack is None
    assert _counts(factory) == (
        {"ready": 1, "submission_failed": 1, "submitted": 1},
        [(1, 1), (2, 1), (3, 0)],
    )


@pytest.mark.asyncio
async def test_canary_hard_stops_after_first_of_sixty_four_tasks(tmp_path) -> None:  # type: ignore[no-untyped-def]
    factory, batch_id = _approved_database(tmp_path, task_count=64)
    worker = RecordingWorker()
    service = SubmissionService(
        repository=SubmissionRepository(factory),
        worker_factory=_worker_factory(worker),
        company_id_for_target=lambda target: "company-1",
        redact=str,
    )

    canary = await service.submit_canary(ScanTarget(1, 1), batch_id)

    assert canary.run.state is SubmissionState.AWAITING_CANARY_CONFIRMATION
    assert worker.item_ids == ["item-1"]
    statuses, attempts = _counts(factory)
    assert statuses == {"ready": 63, "submitted": 1}
    assert attempts[0] == (1, 1)
    assert attempts[1:] == [(position, 0) for position in range(2, 65)]


@pytest.mark.asyncio
async def test_three_item_pilot_never_claims_a_fourth_ready_task(tmp_path) -> None:  # type: ignore[no-untyped-def]
    factory, batch_id = _approved_database(tmp_path, task_count=4)
    repository = SubmissionRepository(factory)
    preview = repository.preview_three_item_pilot(ScanTarget(1, 1), batch_id)
    run = repository.create_three_item_pilot(
        ScanTarget(1, 1),
        batch_id,
        reviewer_name="马允杰",
        expected_selection_digest=preview.selection_digest,
    )
    worker = RecordingWorker()
    service = SubmissionService(
        repository=repository,
        worker_factory=_worker_factory(worker),
        company_id_for_target=lambda target: "company-1",
        redact=str,
    )

    completed = await service.run_three_item_pilot(run.id)

    assert completed.run.state is SubmissionState.COMPLETED
    assert worker.item_ids == ["item-1", "item-2", "item-3"]
    assert [item.item_id for item in completed.items] == [
        "item-1",
        "item-2",
        "item-3",
    ]
    assert _counts(factory) == (
        {"ready": 1, "submitted": 3},
        [(1, 1), (2, 1), (3, 1), (4, 0)],
    )


@pytest.mark.asyncio
async def test_three_item_pilot_completes_with_safe_preclick_failure(tmp_path) -> None:  # type: ignore[no-untyped-def]
    factory, batch_id = _approved_database(tmp_path)
    repository = SubmissionRepository(factory)
    preview = repository.preview_three_item_pilot(ScanTarget(1, 1), batch_id)
    run = repository.create_three_item_pilot(
        ScanTarget(1, 1),
        batch_id,
        reviewer_name="马允杰",
        expected_selection_digest=preview.selection_digest,
    )
    worker = RecordingWorker({"item-1": InvalidTitle("invalid candidate")})
    service = SubmissionService(
        repository=repository,
        worker_factory=_worker_factory(worker),
        company_id_for_target=lambda target: "company-1",
        redact=str,
    )

    completed = await service.run_three_item_pilot(run.id)

    assert completed.run.state is SubmissionState.COMPLETED_WITH_FAILURES
    assert worker.item_ids == ["item-1", "item-2", "item-3"]
    assert _counts(factory) == (
        {"page_changed": 1, "submitted": 2},
        [(1, 1), (2, 1), (3, 1)],
    )

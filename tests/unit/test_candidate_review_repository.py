import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier

import pytest

from ozon_repair.db import create_connection_factory, migrate
from ozon_repair.domain.models import ScanTarget
from ozon_repair.repositories.reviews import CandidateReviewRepository
from ozon_repair.reviews.service import CandidateReviewConflict


@pytest.fixture
def review_db(tmp_path: Path):
    factory = create_connection_factory(tmp_path / "reviews.sqlite3")
    with factory() as connection:
        migrate(connection)
        connection.executemany(
            """INSERT INTO accounts
               (id, account_code, email_hint, user_data_dir, status, enabled, created_at)
               VALUES (?, ?, '', ?, 'authenticated', 1, '2026-07-15')""",
            [(1, "account-1", "profiles/1"), (2, "account-2", "profiles/2")],
        )
        connection.executemany(
            """INSERT INTO shops (id, account_id, company_id, display_name, enabled)
               VALUES (?, ?, ?, ?, 1)""",
            [(10, 1, "company-10", "Shop 10"), (20, 2, "company-20", "Shop 20")],
        )
    return factory


def _seed_category(
    factory,
    category: str,
    russian: str,
    task_ids: list[int],
    *,
    vocabulary_version: str = "manual-v1",
    source: str = "vocabulary",
    approval_state: str = "approved",
) -> None:
    with factory() as connection:
        cursor = connection.execute(
            """INSERT INTO translations
               (normalized_chinese, russian_text, source, approval_state,
                vocabulary_version, created_at, approved_at)
               VALUES (?, ?, ?, ?, ?, '2026-07-15', '2026-07-15')""",
            (category, russian, source, approval_state, vocabulary_version),
        )
        translation_id = cursor.lastrowid
        for task_id in task_ids:
            item_id = f"item-{task_id}"
            current_name = f"Current {task_id}"
            connection.execute(
                """INSERT INTO product_errors
                   (shop_id, item_id, offer_id, current_name, chinese_category,
                    error_code, description, first_seen_at, last_seen_at)
                   VALUES (10, ?, ?, ?, ?, 'title', 'bad title',
                           '2026-07-14', '2026-07-15')""",
                (item_id, f"offer-{task_id}", current_name, category),
            )
            connection.execute(
                """INSERT INTO repair_tasks
                   (id, shop_id, item_id, rule_version, original_name, proposed_name,
                    translation_id, status, created_at, updated_at)
                   VALUES (?, 10, ?, 'rule-v1', ?, ?, ?, 'awaiting_translation',
                           '2026-07-15', '2026-07-15')""",
                (task_id, item_id, current_name, russian, translation_id),
            )


def test_prepare_selects_one_per_category_and_spreads_christmas(review_db) -> None:
    _seed_category(review_db, "钱包", "Кошелек", [5])
    _seed_category(review_db, "铅笔盒", "Пенал", [11])
    _seed_category(review_db, "圣诞装饰品", "Новогоднее украшение", list(range(100, 140)))

    prepared = CandidateReviewRepository(review_db).prepare(ScanTarget(1, 10))

    assert prepared.status == "pending"
    assert prepared.task_count == 42
    assert prepared.vocabulary_version == "manual-v1"
    assert prepared.sample_policy_version == "category-spread-v1"
    assert len(prepared.candidate_digest) == 64
    assert [sample.task_id for sample in prepared.samples] == [100, 119, 139, 5, 11]
    assert [sample.sample_order for sample in prepared.samples] == [1, 2, 3, 4, 5]


def test_prepare_reuses_identical_batch_and_get_is_target_scoped(review_db) -> None:
    _seed_category(review_db, "钱包", "Кошелек", [1, 2])
    repository = CandidateReviewRepository(review_db)

    first = repository.prepare(ScanTarget(1, 10))
    second = repository.prepare(ScanTarget(1, 10))

    assert second == first
    assert repository.get(ScanTarget(1, 10), first.batch_id) == first
    with pytest.raises(CandidateReviewConflict, match="batch"):
        repository.get(ScanTarget(2, 20), first.batch_id)
    with review_db() as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM candidate_review_batches"
        ).fetchone()[0]
        assert count == 1


def test_prepare_creates_new_digest_when_valid_candidate_set_changes(review_db) -> None:
    _seed_category(review_db, "钱包", "Кошелек", [1])
    repository = CandidateReviewRepository(review_db)
    first = repository.prepare(ScanTarget(1, 10))
    with review_db() as connection:
        translation_id = connection.execute(
            "SELECT id FROM translations WHERE normalized_chinese = '钱包'"
        ).fetchone()[0]
        connection.execute(
            """INSERT INTO product_errors
               (shop_id, item_id, offer_id, current_name, chinese_category,
                error_code, description, first_seen_at, last_seen_at)
               VALUES (10, 'item-2', 'offer-2', 'Current 2', '钱包', 'title',
                       'bad title', '2026-07-14', '2026-07-15')"""
        )
        connection.execute(
            """INSERT INTO repair_tasks
               (id, shop_id, item_id, rule_version, original_name, proposed_name,
                translation_id, status, created_at, updated_at)
               VALUES (2, 10, 'item-2', 'rule-v1', 'Current 2', 'Кошелек', ?,
                       'awaiting_translation', '2026-07-15', '2026-07-15')""",
            (translation_id,),
        )

    second = repository.prepare(ScanTarget(1, 10))

    assert second.batch_id != first.batch_id
    assert second.candidate_digest != first.candidate_digest
    assert second.task_count == 2


def test_current_returns_latest_batch_for_exact_target_or_none(review_db) -> None:
    _seed_category(review_db, "閽卞寘", "袣芯褕械谢械泻", [1])
    repository = CandidateReviewRepository(review_db)
    first = repository.prepare(ScanTarget(1, 10))
    with review_db() as connection:
        translation_id = connection.execute(
            "SELECT id FROM translations WHERE normalized_chinese = '閽卞寘'"
        ).fetchone()[0]
        connection.execute(
            """INSERT INTO product_errors
               (shop_id, item_id, offer_id, current_name, chinese_category,
                error_code, description, first_seen_at, last_seen_at)
               VALUES (10, 'item-2', 'offer-2', 'Current 2', '閽卞寘', 'title',
                       'bad title', '2026-07-14', '2026-07-15')"""
        )
        connection.execute(
            """INSERT INTO repair_tasks
               (id, shop_id, item_id, rule_version, original_name, proposed_name,
                translation_id, status, created_at, updated_at)
               VALUES (2, 10, 'item-2', 'rule-v1', 'Current 2', '袣芯褕械谢械泻', ?,
                       'awaiting_translation', '2026-07-15', '2026-07-15')""",
            (translation_id,),
        )
    second = repository.prepare(ScanTarget(1, 10))

    assert second.batch_id > first.batch_id
    assert repository.current(ScanTarget(1, 10)) == second
    assert repository.current(ScanTarget(2, 20)) is None


@pytest.mark.parametrize(
    ("source", "approval_state", "version", "match"),
    [
        ("machine", "approved", "manual-v1", "translation"),
        ("vocabulary", "pending", "manual-v1", "translation"),
        ("vocabulary", "approved", "", "translation"),
    ],
)
def test_prepare_rejects_incomplete_translation_chain(
    review_db, source: str, approval_state: str, version: str, match: str
) -> None:
    _seed_category(
        review_db,
        "钱包",
        "Кошелек",
        [1],
        source=source,
        approval_state=approval_state,
        vocabulary_version=version,
    )

    with pytest.raises(CandidateReviewConflict, match=match):
        CandidateReviewRepository(review_db).prepare(ScanTarget(1, 10))


def test_prepare_rejects_mixed_versions_without_writing(review_db) -> None:
    _seed_category(review_db, "钱包", "Кошелек", [1], vocabulary_version="v1")
    _seed_category(review_db, "铅笔盒", "Пенал", [2], vocabulary_version="v2")

    with pytest.raises(CandidateReviewConflict, match="Mixed"):
        CandidateReviewRepository(review_db).prepare(ScanTarget(1, 10))
    with review_db() as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM candidate_review_batches"
        ).fetchone()[0]
        assert count == 0


def test_prepare_rejects_wrong_target_without_writing(review_db) -> None:
    _seed_category(review_db, "钱包", "Кошелек", [1])

    with pytest.raises(CandidateReviewConflict, match="Shop"):
        CandidateReviewRepository(review_db).prepare(ScanTarget(2, 10))
    with review_db() as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM candidate_review_batches"
        ).fetchone()[0]
        assert count == 0


def _review_state(factory) -> tuple[list[tuple], list[tuple], list[tuple]]:
    with factory() as connection:
        tasks = connection.execute(
            """SELECT id, status, reviewed_at, updated_at FROM repair_tasks
               ORDER BY id"""
        ).fetchall()
        batches = connection.execute(
            """SELECT id, status, reviewer_name, approved_at
               FROM candidate_review_batches ORDER BY id"""
        ).fetchall()
        samples = connection.execute(
            """SELECT batch_id, task_id, confirmed_at
               FROM candidate_review_samples ORDER BY batch_id, sample_order"""
        ).fetchall()
        return (
            [tuple(row) for row in tasks],
            [tuple(row) for row in batches],
            [tuple(row) for row in samples],
        )


def test_approve_promotes_whole_unchanged_batch_and_records_audit(review_db) -> None:
    _seed_category(review_db, "钱包", "Кошелек", [1, 2])
    _seed_category(review_db, "圣诞装饰品", "Украшение", [10, 11, 12, 13])
    repository = CandidateReviewRepository(review_db)
    prepared = repository.prepare(ScanTarget(1, 10))
    sample_ids = tuple(sample.task_id for sample in prepared.samples)

    result = repository.approve(
        ScanTarget(1, 10),
        prepared.batch_id,
        reviewer_name="  员工-17  ",
        confirmed_sample_ids=sample_ids,
        confirmed=True,
    )

    assert result.status == "approved"
    assert result.approved_tasks == prepared.task_count == 6
    assert result.reviewer_name == "员工-17"
    assert result.approved_at
    assert all(sample.confirmed_at == result.approved_at for sample in result.samples)
    with review_db() as connection:
        counts = dict(
            connection.execute(
                "SELECT status, COUNT(*) FROM repair_tasks GROUP BY status"
            ).fetchall()
        )
        unsafe = connection.execute(
            """SELECT COUNT(*) FROM repair_tasks
               WHERE attempts > 0 OR submitted_at IS NOT NULL"""
        ).fetchone()[0]
    assert counts == {"ready": 6}
    assert unsafe == 0


def test_approve_requires_exact_samples_and_confirmation_without_writes(review_db) -> None:
    _seed_category(review_db, "钱包", "Кошелек", [1])
    _seed_category(review_db, "铅笔盒", "Пенал", [2])
    repository = CandidateReviewRepository(review_db)
    prepared = repository.prepare(ScanTarget(1, 10))
    valid = tuple(sample.task_id for sample in prepared.samples)
    invalid = ((), valid[:-1], valid + (valid[0],), valid + (999_999,))

    for confirmed_ids in invalid:
        before = _review_state(review_db)
        with pytest.raises(CandidateReviewConflict, match="samples"):
            repository.approve(
                ScanTarget(1, 10), prepared.batch_id, "员工-17", confirmed_ids, True
            )
        assert _review_state(review_db) == before

    for reviewer, confirmed in (("   ", True), ("员工-17", False)):
        before = _review_state(review_db)
        with pytest.raises(CandidateReviewConflict, match="confirmation"):
            repository.approve(
                ScanTarget(1, 10), prepared.batch_id, reviewer, valid, confirmed
            )
        assert _review_state(review_db) == before


def test_approve_rejects_candidate_drift_without_writes(review_db) -> None:
    _seed_category(review_db, "钱包", "Кошелек", [1, 2])
    repository = CandidateReviewRepository(review_db)
    prepared = repository.prepare(ScanTarget(1, 10))
    with review_db() as connection:
        connection.execute(
            "UPDATE product_errors SET current_name = 'Changed' WHERE item_id = 'item-2'"
        )
    before = _review_state(review_db)

    with pytest.raises(CandidateReviewConflict, match="changed"):
        repository.approve(
            ScanTarget(1, 10),
            prepared.batch_id,
            "员工-17",
            tuple(sample.task_id for sample in prepared.samples),
            True,
        )
    assert _review_state(review_db) == before


def test_approve_rejects_missing_stored_sample_without_writes(review_db) -> None:
    _seed_category(review_db, "钱包", "Кошелек", [1])
    _seed_category(review_db, "铅笔盒", "Пенал", [2])
    repository = CandidateReviewRepository(review_db)
    prepared = repository.prepare(ScanTarget(1, 10))
    with review_db() as connection:
        connection.execute(
            """DELETE FROM candidate_review_samples
               WHERE batch_id = ? AND task_id = ?""",
            (prepared.batch_id, prepared.samples[0].task_id),
        )
    damaged = repository.get(ScanTarget(1, 10), prepared.batch_id)
    before = _review_state(review_db)

    with pytest.raises(CandidateReviewConflict, match="samples changed"):
        repository.approve(
            ScanTarget(1, 10),
            prepared.batch_id,
            "员工-17",
            tuple(sample.task_id for sample in damaged.samples),
            True,
        )
    assert _review_state(review_db) == before


def test_approve_rolls_back_all_writes_if_one_task_update_fails(review_db) -> None:
    _seed_category(review_db, "钱包", "Кошелек", [1, 2])
    repository = CandidateReviewRepository(review_db)
    prepared = repository.prepare(ScanTarget(1, 10))
    with review_db() as connection:
        connection.execute(
            """CREATE TRIGGER reject_second_ready BEFORE UPDATE OF status ON repair_tasks
               WHEN NEW.id = 2 AND NEW.status = 'ready'
               BEGIN SELECT RAISE(ABORT, 'blocked'); END"""
        )
    before = _review_state(review_db)

    with pytest.raises(sqlite3.IntegrityError, match="blocked"):
        repository.approve(
            ScanTarget(1, 10),
            prepared.batch_id,
            "员工-17",
            tuple(sample.task_id for sample in prepared.samples),
            True,
        )
    assert _review_state(review_db) == before


def test_approve_retry_is_idempotent_only_for_identical_confirmation(review_db) -> None:
    _seed_category(review_db, "钱包", "Кошелек", [1, 2])
    repository = CandidateReviewRepository(review_db)
    prepared = repository.prepare(ScanTarget(1, 10))
    sample_ids = tuple(sample.task_id for sample in prepared.samples)
    first = repository.approve(
        ScanTarget(1, 10), prepared.batch_id, "员工-17", sample_ids, True
    )
    state = _review_state(review_db)

    second = repository.approve(
        ScanTarget(1, 10), prepared.batch_id, " 员工-17 ", sample_ids, True
    )

    assert second == first
    assert _review_state(review_db) == state
    with pytest.raises(CandidateReviewConflict):
        repository.approve(
            ScanTarget(1, 10), prepared.batch_id, "员工-18", sample_ids, True
        )


def test_concurrent_identical_approvals_serialize_to_one_timestamp(review_db) -> None:
    _seed_category(review_db, "钱包", "Кошелек", [1, 2])
    prepared = CandidateReviewRepository(review_db).prepare(ScanTarget(1, 10))
    sample_ids = tuple(sample.task_id for sample in prepared.samples)
    barrier = Barrier(2)

    def approve_at(hour: int):
        repository = CandidateReviewRepository(
            review_db,
            clock=lambda: datetime(2026, 7, 15, hour, tzinfo=UTC),
        )
        barrier.wait()
        return repository.approve(
            ScanTarget(1, 10), prepared.batch_id, "员工-17", sample_ids, True
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(approve_at, hour) for hour in (10, 11)]
        results = [future.result(timeout=10) for future in futures]

    assert results[0] == results[1]
    assert results[0].approved_at in {
        "2026-07-15T10:00:00+00:00",
        "2026-07-15T11:00:00+00:00",
    }

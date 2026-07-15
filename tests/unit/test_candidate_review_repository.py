from pathlib import Path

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

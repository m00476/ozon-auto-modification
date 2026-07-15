import sqlite3
from pathlib import Path

import pytest

from ozon_repair.candidates.service import CandidateGenerationConflict
from ozon_repair.db import migrate
from ozon_repair.domain.models import ScanTarget, TaskStatus
from ozon_repair.repositories.candidates import CandidateRepository
from ozon_repair.repositories.translations import TranslationRepository


@pytest.fixture
def candidate_db(tmp_path: Path):
    database = tmp_path / "candidates.sqlite3"

    def connection_factory() -> sqlite3.Connection:
        return sqlite3.connect(database)

    with connection_factory() as connection:
        migrate(connection)
        connection.executemany(
            """INSERT INTO accounts
               (id, account_code, email_hint, user_data_dir, status, enabled, created_at)
               VALUES (?, ?, ?, ?, 'authenticated', ?, '2026-07-15')""",
            [
                (1, "account-1", "a***@test", "profiles/1", 1),
                (2, "account-2", "b***@test", "profiles/2", 1),
                (3, "account-disabled", "c***@test", "profiles/3", 0),
            ],
        )
        connection.executemany(
            """INSERT INTO shops (id, account_id, company_id, display_name, enabled)
               VALUES (?, ?, ?, ?, ?)""",
            [
                (10, 1, "company-10", "Shop 10", 1),
                (11, 1, "company-11", "Shop 11", 1),
                (12, 1, "company-12", "Shop disabled", 0),
                (20, 2, "company-20", "Shop 20", 1),
                (30, 3, "company-30", "Disabled account shop", 1),
            ],
        )
    return connection_factory


def _insert_task(
    connection: sqlite3.Connection,
    *,
    task_id: int,
    shop_id: int = 10,
    item_id: str | None = None,
    status: str = "discovered",
    proposed_name: str | None = None,
    translation_id: int | None = None,
    attempts: int = 7,
    submitted_at: str | None = "2026-07-14T10:00:00+00:00",
) -> None:
    connection.execute(
        """INSERT INTO repair_tasks
           (id, shop_id, item_id, rule_version, original_name, proposed_name,
            translation_id, status, attempts, submitted_at, created_at, updated_at)
           VALUES (?, ?, ?, 'rule-v1', ?, ?, ?, ?, ?, ?, '2026-07-14', '2026-07-14')""",
        (
            task_id,
            shop_id,
            item_id or f"item-{task_id}",
            f"Original {task_id}",
            proposed_name,
            translation_id,
            status,
            attempts,
            submitted_at,
        ),
    )


def _insert_snapshot(
    connection: sqlite3.Connection,
    *,
    snapshot_id: int,
    shop_id: int = 10,
    item_id: str,
    current_name: str,
    category: str,
    error_code: str | None = None,
) -> None:
    connection.execute(
        """INSERT INTO product_errors
           (id, shop_id, item_id, offer_id, current_name, chinese_category,
            error_code, description, first_seen_at, last_seen_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, 'bad title', '2026-07-14', '2026-07-15')""",
        (
            snapshot_id,
            shop_id,
            item_id,
            f"offer-{snapshot_id}",
            current_name,
            category,
            error_code or f"error-{snapshot_id}",
        ),
    )


def _insert_translation(
    connection: sqlite3.Connection,
    *,
    translation_id: int,
    category: str,
    russian: str,
    source: str = "vocabulary",
    approval_state: str = "approved",
    vocabulary_version: str | None = "manual-v1",
) -> None:
    connection.execute(
        """INSERT INTO translations
           (id, normalized_chinese, russian_text, source, approval_state,
            vocabulary_version, created_at, approved_at)
           VALUES (?, ?, ?, ?, ?, ?, '2026-07-15', '2026-07-15')""",
        (
            translation_id,
            category,
            russian,
            source,
            approval_state,
            vocabulary_version,
        ),
    )


def _rows(connection_factory, table: str) -> list[tuple]:
    with connection_factory() as connection:
        return connection.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()


def _assert_conflict_without_writes(
    connection_factory,
    target: ScanTarget,
    vocabulary: dict[str, str],
    *,
    match: str | None = None,
) -> None:
    before = (_rows(connection_factory, "translations"), _rows(connection_factory, "repair_tasks"))
    with pytest.raises(CandidateGenerationConflict, match=match):
        CandidateRepository(connection_factory).generate(
            target,
            vocabulary,
            vocabulary_version="manual-v1",
        )
    after = (_rows(connection_factory, "translations"), _rows(connection_factory, "repair_tasks"))
    assert after == before


def test_generate_creates_two_candidates_and_is_idempotent_and_shop_scoped(candidate_db) -> None:
    with candidate_db() as connection:
        _insert_task(connection, task_id=1)
        _insert_task(connection, task_id=2)
        _insert_task(connection, task_id=3, shop_id=11)
        _insert_snapshot(
            connection,
            snapshot_id=1,
            item_id="item-1",
            current_name="Old wallet",
            category=" 钱包 ",
        )
        _insert_snapshot(
            connection,
            snapshot_id=2,
            item_id="item-2",
            current_name="Old pencil case",
            category="铅笔盒",
        )
        _insert_snapshot(
            connection,
            snapshot_id=3,
            shop_id=11,
            item_id="item-3",
            current_name="Other shop",
            category="钱包",
        )
    repository = CandidateRepository(candidate_db)
    vocabulary = {"钱包": "Кошельки", "铅笔盒": "Пеналы"}

    first = repository.generate(
        ScanTarget(1, 10), vocabulary, vocabulary_version="manual-v1"
    )
    rows_after_first = _rows(candidate_db, "repair_tasks")
    second = repository.generate(
        ScanTarget(1, 10), vocabulary, vocabulary_version="manual-v1"
    )

    assert first.categories == 2
    assert first.tasks == 2
    assert first.created == 2
    assert first.reused == 0
    assert second.created == 0
    assert second.reused == 2
    assert _rows(candidate_db, "repair_tasks") == rows_after_first
    with candidate_db() as connection:
        tasks = connection.execute(
            """SELECT id, proposed_name, translation_id, status, attempts, submitted_at
               FROM repair_tasks ORDER BY id"""
        ).fetchall()
        translations = connection.execute(
            """SELECT normalized_chinese, russian_text, source, approval_state,
                      vocabulary_version FROM translations ORDER BY normalized_chinese"""
        ).fetchall()
    assert tasks[0][1:4] == ("Кошельки", 1, TaskStatus.AWAITING_TRANSLATION)
    assert tasks[1][1:4] == ("Пеналы", 2, TaskStatus.AWAITING_TRANSLATION)
    assert tasks[0][4:] == tasks[1][4:] == (7, "2026-07-14T10:00:00+00:00")
    assert tasks[2][1:4] == (None, None, TaskStatus.DISCOVERED)
    assert set(translations) == {
        ("铅笔盒", "Пеналы", "vocabulary", "approved", "manual-v1"),
        ("钱包", "Кошельки", "vocabulary", "approved", "manual-v1"),
    }


def test_preview_is_read_only_sorted_and_target_scoped(candidate_db) -> None:
    repository = CandidateRepository(candidate_db)
    with candidate_db() as connection:
        _insert_translation(
            connection,
            translation_id=1,
            category="钱包",
            russian="Кошельки",
        )
        _insert_translation(
            connection,
            translation_id=2,
            category="铅笔盒",
            russian="Пеналы",
        )
        for task_id, item_id, name, category in [
            (2, "b", "Wallet B", "钱包"),
            (1, "a", "Wallet A", "钱包"),
            (3, "c", "Pencil", "铅笔盒"),
        ]:
            _insert_task(
                connection,
                task_id=task_id,
                item_id=item_id,
                status="awaiting_translation",
                proposed_name="Кошельки" if category == "钱包" else "Пеналы",
                translation_id=1 if category == "钱包" else 2,
            )
            _insert_snapshot(
                connection,
                snapshot_id=task_id,
                item_id=item_id,
                current_name=name,
                category=category,
            )
        _insert_task(
            connection,
            task_id=4,
            shop_id=11,
            status="awaiting_translation",
            proposed_name="Кошельки",
            translation_id=1,
        )
        _insert_snapshot(
            connection,
            snapshot_id=4,
            shop_id=11,
            item_id="item-4",
            current_name="Other",
            category="钱包",
        )
    before = (_rows(candidate_db, "translations"), _rows(candidate_db, "repair_tasks"))

    result = repository.preview(ScanTarget(1, 10))

    assert result == {
        "notice": "尚未批准提交",
        "vocabulary_version": "manual-v1",
        "summary": [
            {
                "chinese_category": "钱包",
                "proposed_name": "Кошельки",
                "task_count": 2,
            },
            {
                "chinese_category": "铅笔盒",
                "proposed_name": "Пеналы",
                "task_count": 1,
            },
        ],
        "tasks": [
            {
                "task_id": 1,
                "item_id": "a",
                "current_name": "Wallet A",
                "chinese_category": "钱包",
                "proposed_name": "Кошельки",
                "status": "awaiting_translation",
            },
            {
                "task_id": 2,
                "item_id": "b",
                "current_name": "Wallet B",
                "chinese_category": "钱包",
                "proposed_name": "Кошельки",
                "status": "awaiting_translation",
            },
            {
                "task_id": 3,
                "item_id": "c",
                "current_name": "Pencil",
                "chinese_category": "铅笔盒",
                "proposed_name": "Пеналы",
                "status": "awaiting_translation",
            },
        ],
    }
    assert (_rows(candidate_db, "translations"), _rows(candidate_db, "repair_tasks")) == before


@pytest.mark.parametrize(
    ("case", "translation_overrides", "task_overrides", "snapshot_category"),
    [
        (
            "wrong_category_link",
            {"category": "铅笔盒", "russian": "Пеналы"},
            {"proposed_name": "Пеналы"},
            "钱包",
        ),
        (
            "not_approved",
            {"approval_state": "pending_review"},
            {},
            "钱包",
        ),
        (
            "not_vocabulary",
            {"source": "deepl"},
            {},
            "钱包",
        ),
        (
            "title_mismatch",
            {},
            {"proposed_name": "Сумка"},
            "钱包",
        ),
        (
            "empty_version",
            {"vocabulary_version": None},
            {},
            "钱包",
        ),
    ],
    ids=lambda value: value if isinstance(value, str) else None,
)
def test_preview_fails_closed_for_invalid_translation_audit_chain(
    candidate_db,
    case: str,
    translation_overrides: dict[str, object],
    task_overrides: dict[str, object],
    snapshot_category: str,
) -> None:
    translation = {
        "translation_id": 1,
        "category": "钱包",
        "russian": "Кошельки",
        **translation_overrides,
    }
    task = {
        "proposed_name": "Кошельки",
        "translation_id": 1,
        **task_overrides,
    }
    with candidate_db() as connection:
        _insert_translation(connection, **translation)
        _insert_task(
            connection,
            task_id=1,
            status="awaiting_translation",
            **task,
        )
        _insert_snapshot(
            connection,
            snapshot_id=1,
            item_id="item-1",
            current_name="Wallet",
            category=snapshot_category,
        )

    with pytest.raises(CandidateGenerationConflict, match="preview"):
        CandidateRepository(candidate_db).preview(ScanTarget(1, 10))


def test_preview_fails_closed_for_mixed_vocabulary_versions(candidate_db) -> None:
    with candidate_db() as connection:
        _insert_translation(
            connection,
            translation_id=1,
            category="钱包",
            russian="Кошельки",
            vocabulary_version="manual-v1",
        )
        _insert_translation(
            connection,
            translation_id=2,
            category="铅笔盒",
            russian="Пеналы",
            vocabulary_version="manual-v2",
        )
        for task_id, category, russian in [
            (1, "钱包", "Кошельки"),
            (2, "铅笔盒", "Пеналы"),
        ]:
            _insert_task(
                connection,
                task_id=task_id,
                status="awaiting_translation",
                proposed_name=russian,
                translation_id=task_id,
            )
            _insert_snapshot(
                connection,
                snapshot_id=task_id,
                item_id=f"item-{task_id}",
                current_name=f"Original {task_id}",
                category=category,
            )

    with pytest.raises(CandidateGenerationConflict, match="version"):
        CandidateRepository(candidate_db).preview(ScanTarget(1, 10))


@pytest.mark.parametrize(
    ("translation_id", "proposed_name", "insert_translation"),
    [
        (None, "Кошельки", False),
        (999, "Кошельки", False),
        (1, None, True),
        (1, "", True),
    ],
    ids=["missing_translation_id", "dangling_translation", "null_title", "empty_title"],
)
def test_preview_fails_closed_instead_of_hiding_incomplete_awaiting_task(
    candidate_db,
    translation_id: int | None,
    proposed_name: str | None,
    insert_translation: bool,
) -> None:
    with candidate_db() as connection:
        if insert_translation:
            _insert_translation(
                connection,
                translation_id=1,
                category="钱包",
                russian="Кошельки",
            )
        _insert_task(
            connection,
            task_id=1,
            status="awaiting_translation",
            proposed_name=proposed_name,
            translation_id=translation_id,
        )
        _insert_snapshot(
            connection,
            snapshot_id=1,
            item_id="item-1",
            current_name="Wallet",
            category="钱包",
        )
    before = (_rows(candidate_db, "translations"), _rows(candidate_db, "repair_tasks"))

    with pytest.raises(CandidateGenerationConflict, match="preview"):
        CandidateRepository(candidate_db).preview(ScanTarget(1, 10))

    assert (_rows(candidate_db, "translations"), _rows(candidate_db, "repair_tasks")) == before


@pytest.mark.parametrize(
    "target",
    [
        ScanTarget(3, 30),
        ScanTarget(1, 12),
        ScanTarget(2, 10),
    ],
)
def test_generate_rejects_disabled_or_cross_account_target_without_writes(
    candidate_db, target: ScanTarget
) -> None:
    _assert_conflict_without_writes(candidate_db, target, {"钱包": "Кошельки"})


def test_generate_rejects_target_without_eligible_tasks_without_writes(candidate_db) -> None:
    with candidate_db() as connection:
        _insert_task(connection, task_id=1, status="ready")
        _insert_snapshot(
            connection,
            snapshot_id=1,
            item_id="item-1",
            current_name="Ignored",
            category="钱包",
        )

    _assert_conflict_without_writes(
        candidate_db,
        ScanTarget(1, 10),
        {"钱包": "Кошельки"},
        match="eligible",
    )


@pytest.mark.parametrize(
    "vocabulary",
    [
        {},
        {"钱包": "Кошельки", " 钱包 ": "Кошельки"},
        {"钱包": "中国钱包"},
        {"钱包": "Wallet"},
    ],
)
def test_generate_rejects_incomplete_or_invalid_vocabulary_without_writes(
    candidate_db, vocabulary: dict[str, str]
) -> None:
    with candidate_db() as connection:
        _insert_task(connection, task_id=1)
        _insert_snapshot(
            connection,
            snapshot_id=1,
            item_id="item-1",
            current_name="Wallet",
            category="钱包",
        )

    _assert_conflict_without_writes(candidate_db, ScanTarget(1, 10), vocabulary)


@pytest.mark.parametrize(
    "snapshot_kind", ["missing", "empty_category", "different_name", "different_category"]
)
def test_generate_rejects_missing_or_inconsistent_snapshots_without_writes(
    candidate_db, snapshot_kind: str
) -> None:
    with candidate_db() as connection:
        _insert_task(connection, task_id=1)
        if snapshot_kind != "missing":
            _insert_snapshot(
                connection,
                snapshot_id=1,
                item_id="item-1",
                current_name="Wallet",
                category="   " if snapshot_kind == "empty_category" else "钱包",
            )
            if snapshot_kind != "empty_category":
                _insert_snapshot(
                    connection,
                    snapshot_id=2,
                    item_id="item-1",
                    current_name="Other" if snapshot_kind == "different_name" else "Wallet",
                    category="铅笔盒" if snapshot_kind == "different_category" else "钱包",
                )

    _assert_conflict_without_writes(
        candidate_db,
        ScanTarget(1, 10),
        {"钱包": "Кошельки", "铅笔盒": "Пеналы"},
        match="snapshot",
    )


def test_generate_accepts_identical_multiple_snapshots(candidate_db) -> None:
    with candidate_db() as connection:
        _insert_task(connection, task_id=1)
        for snapshot_id, category in [(1, " 钱包"), (2, "钱包 ")]:
            _insert_snapshot(
                connection,
                snapshot_id=snapshot_id,
                item_id="item-1",
                current_name="Wallet",
                category=category,
            )

    result = CandidateRepository(candidate_db).generate(
        ScanTarget(1, 10),
        {"钱包": "Кошельки"},
        vocabulary_version="manual-v1",
    )

    assert result.created == 1


def test_generate_does_not_read_or_modify_other_task_statuses(candidate_db) -> None:
    with candidate_db() as connection:
        _insert_task(connection, task_id=1)
        _insert_snapshot(
            connection,
            snapshot_id=1,
            item_id="item-1",
            current_name="Wallet",
            category="钱包",
        )
        _insert_task(connection, task_id=2, status="ready")
    other_before = _rows(candidate_db, "repair_tasks")[1]

    result = CandidateRepository(candidate_db).generate(
        ScanTarget(1, 10),
        {"钱包": "Кошельки"},
        vocabulary_version="manual-v1",
    )

    assert result.tasks == 1
    assert _rows(candidate_db, "repair_tasks")[1] == other_before


def test_generate_rejects_discovered_task_with_existing_candidate_without_writes(
    candidate_db,
) -> None:
    with candidate_db() as connection:
        _insert_task(connection, task_id=1, proposed_name="Кошельки")
        _insert_snapshot(
            connection,
            snapshot_id=1,
            item_id="item-1",
            current_name="Wallet",
            category="钱包",
        )

    _assert_conflict_without_writes(
        candidate_db,
        ScanTarget(1, 10),
        {"钱包": "Кошельки"},
        match="already has",
    )


def test_generate_rejects_existing_translation_conflict_without_writes(candidate_db) -> None:
    with candidate_db() as connection:
        _insert_task(connection, task_id=1)
        _insert_snapshot(
            connection,
            snapshot_id=1,
            item_id="item-1",
            current_name="Wallet",
            category="钱包",
        )
        connection.execute(
            """INSERT INTO translations
               (normalized_chinese, russian_text, source, approval_state,
                vocabulary_version, created_at)
               VALUES ('钱包', 'Сумка', 'vocabulary', 'approved', 'manual-v1', '2026-07-15')"""
        )

    _assert_conflict_without_writes(
        candidate_db,
        ScanTarget(1, 10),
        {"钱包": "Кошельки"},
        match="Translation conflict",
    )


def test_generate_approves_complete_vocabulary_even_when_task_uses_one_entry(
    candidate_db,
) -> None:
    with candidate_db() as connection:
        _insert_task(connection, task_id=1)
        _insert_snapshot(
            connection,
            snapshot_id=1,
            item_id="item-1",
            current_name="Wallet",
            category="钱包",
        )

    result = CandidateRepository(candidate_db).generate(
        ScanTarget(1, 10),
        {"钱包": "Кошельки", "铅笔盒": "Пеналы"},
        vocabulary_version="manual-v1",
    )

    assert result.categories == 2
    translations = _rows(candidate_db, "translations")
    assert [(row[1], row[2]) for row in translations] == [
        ("钱包", "Кошельки"),
        ("铅笔盒", "Пеналы"),
    ]
    task = _rows(candidate_db, "repair_tasks")[0]
    wallet_translation = next(row for row in translations if row[1] == "钱包")
    assert task[5] == "Кошельки"
    assert task[6] == wallet_translation[0]
    assert task[7] == TaskStatus.AWAITING_TRANSLATION


def test_generate_unused_vocabulary_conflict_rolls_back_everything(candidate_db) -> None:
    with candidate_db() as connection:
        _insert_task(connection, task_id=1)
        _insert_snapshot(
            connection,
            snapshot_id=1,
            item_id="item-1",
            current_name="Wallet",
            category="钱包",
        )
        _insert_translation(
            connection,
            translation_id=9,
            category="铅笔盒",
            russian="Футляры",
        )

    _assert_conflict_without_writes(
        candidate_db,
        ScanTarget(1, 10),
        {"钱包": "Кошельки", "铅笔盒": "Пеналы"},
        match="Translation conflict",
    )


def test_generate_rejects_awaiting_task_with_candidate_conflict_without_writes(
    candidate_db,
) -> None:
    with candidate_db() as connection:
        connection.execute(
            """INSERT INTO translations
               (id, normalized_chinese, russian_text, source, approval_state,
                vocabulary_version, created_at)
               VALUES (1, '钱包', 'Кошельки', 'vocabulary', 'approved',
                       'manual-v1', '2026-07-15')"""
        )
        _insert_task(
            connection,
            task_id=1,
            status="awaiting_translation",
            proposed_name="Сумка",
            translation_id=1,
        )
        _insert_snapshot(
            connection,
            snapshot_id=1,
            item_id="item-1",
            current_name="Wallet",
            category="钱包",
        )

    _assert_conflict_without_writes(
        candidate_db,
        ScanTarget(1, 10),
        {"钱包": "Кошельки"},
        match="conflicting candidate",
    )


def test_generate_rolls_back_translation_when_task_update_fails(candidate_db) -> None:
    with candidate_db() as connection:
        _insert_task(connection, task_id=1)
        _insert_snapshot(
            connection,
            snapshot_id=1,
            item_id="item-1",
            current_name="Wallet",
            category="钱包",
        )
        connection.execute(
            """CREATE TRIGGER reject_candidate_update BEFORE UPDATE ON repair_tasks
               BEGIN SELECT RAISE(ABORT, 'reject update'); END"""
        )
    before = (_rows(candidate_db, "translations"), _rows(candidate_db, "repair_tasks"))

    with pytest.raises(sqlite3.IntegrityError, match="reject update"):
        CandidateRepository(candidate_db).generate(
            ScanTarget(1, 10),
            {"钱包": "Кошельки"},
            vocabulary_version="manual-v1",
        )

    assert (_rows(candidate_db, "translations"), _rows(candidate_db, "repair_tasks")) == before


def test_generate_starts_transaction_before_reading(tmp_path: Path) -> None:
    database = tmp_path / "transaction.sqlite3"
    statements: list[str] = []

    def trace(statement: str) -> None:
        statements.append(statement)

    def connection_factory() -> sqlite3.Connection:
        connection = sqlite3.connect(database)
        connection.set_trace_callback(trace)
        return connection

    with connection_factory() as connection:
        migrate(connection)
        connection.execute(
            """INSERT INTO accounts
               (id, account_code, email_hint, user_data_dir, status, enabled, created_at)
               VALUES (1, 'a', 'a', 'a', 'authenticated', 1, '2026-07-15')"""
        )
        connection.execute(
            """INSERT INTO shops (id, account_id, company_id, display_name, enabled)
               VALUES (10, 1, 'c', 's', 1)"""
        )
        _insert_task(connection, task_id=1)
        _insert_snapshot(
            connection,
            snapshot_id=1,
            item_id="item-1",
            current_name="Wallet",
            category="钱包",
        )
    statements.clear()

    CandidateRepository(connection_factory).generate(
        ScanTarget(1, 10),
        {"钱包": "Кошельки"},
        vocabulary_version="manual-v1",
    )

    begin_statements = [value for value in statements if value.startswith("BEGIN")]
    assert begin_statements == ["BEGIN IMMEDIATE"]
    begin_index = statements.index("BEGIN IMMEDIATE")
    first_select_index = next(
        index for index, value in enumerate(statements) if value.lstrip().startswith("SELECT")
    )
    assert begin_index < first_select_index


def test_generate_immediate_transaction_blocks_competing_writer(candidate_db, monkeypatch) -> None:
    with candidate_db() as connection:
        database = connection.execute("PRAGMA database_list").fetchone()[2]
        _insert_task(connection, task_id=1)
        _insert_snapshot(
            connection,
            snapshot_id=1,
            item_id="item-1",
            current_name="Wallet",
            category="钱包",
        )
    original = TranslationRepository.approve_batch_strict
    lock_observed = False

    def approve_while_probing_lock(
        repository,
        entries,
        *,
        vocabulary_version,
        connection,
    ):
        nonlocal lock_observed
        with sqlite3.connect(database, timeout=0) as contender:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                contender.execute(
                    """INSERT INTO accounts
                       (id, account_code, email_hint, user_data_dir, status, created_at)
                       VALUES (99, 'contender', 'c', 'contender', 'authenticated', '2026-07-15')"""
                )
            lock_observed = True
        return original(
            repository,
            entries,
            vocabulary_version=vocabulary_version,
            connection=connection,
        )

    monkeypatch.setattr(
        TranslationRepository,
        "approve_batch_strict",
        approve_while_probing_lock,
    )

    CandidateRepository(candidate_db).generate(
        ScanTarget(1, 10),
        {"钱包": "Кошельки"},
        vocabulary_version="manual-v1",
    )

    assert lock_observed


def test_preview_uses_one_explicit_transaction_and_closes_connection(tmp_path: Path) -> None:
    database = tmp_path / "preview-transaction.sqlite3"
    statements: list[str] = []
    opened_connections: list[sqlite3.Connection] = []

    def connection_factory() -> sqlite3.Connection:
        connection = sqlite3.connect(database)
        connection.set_trace_callback(statements.append)
        opened_connections.append(connection)
        return connection

    with connection_factory() as connection:
        migrate(connection)
        connection.execute(
            """INSERT INTO accounts
               (id, account_code, email_hint, user_data_dir, status, enabled, created_at)
               VALUES (1, 'a', 'a', 'a', 'authenticated', 1, '2026-07-15')"""
        )
        connection.execute(
            """INSERT INTO shops (id, account_id, company_id, display_name, enabled)
               VALUES (10, 1, 'c', 's', 1)"""
        )
    opened_connections.clear()
    statements.clear()

    result = CandidateRepository(connection_factory).preview(ScanTarget(1, 10))

    assert result["tasks"] == []
    assert statements[0] == "BEGIN"
    assert statements[-1] == "COMMIT"
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        opened_connections[0].execute("SELECT 1")


@pytest.mark.parametrize("target", [ScanTarget(3, 30), ScanTarget(1, 12), ScanTarget(2, 10)])
def test_preview_rejects_disabled_or_cross_account_target(candidate_db, target: ScanTarget) -> None:
    before = (_rows(candidate_db, "translations"), _rows(candidate_db, "repair_tasks"))
    with pytest.raises(CandidateGenerationConflict):
        CandidateRepository(candidate_db).preview(target)
    assert (_rows(candidate_db, "translations"), _rows(candidate_db, "repair_tasks")) == before


def test_conflict_type_is_value_error() -> None:
    assert issubclass(CandidateGenerationConflict, ValueError)

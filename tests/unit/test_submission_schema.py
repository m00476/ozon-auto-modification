import sqlite3
from contextlib import closing

import pytest

from ozon_repair.db import create_connection_factory, migrate


def _seed_review_batches(connection: sqlite3.Connection) -> None:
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
    for batch_id, digest in ((1, "digest-1"), (2, "digest-2"), (3, "digest-3")):
        connection.execute(
            """INSERT INTO candidate_review_batches
               (id, account_id, shop_id, vocabulary_version, sample_policy_version,
                task_count, candidate_digest, status, reviewer_name, created_at,
                approved_at)
               VALUES (?, 1, 1, 'v1', 'sample-v1', 1, ?, 'approved', 'Reviewer',
                       '2026-07-15T00:00:00+00:00', '2026-07-15T00:01:00+00:00')""",
            (batch_id, digest),
        )


def _insert_run(
    connection: sqlite3.Connection,
    *,
    batch_id: int,
    digest: str,
    state: str,
) -> None:
    connection.execute(
        """INSERT INTO submission_runs
           (review_batch_id, account_id, shop_id, candidate_digest, state,
            created_at, updated_at)
           VALUES (?, 1, 1, ?, ?, '2026-07-15T00:00:00+00:00',
                   '2026-07-15T00:00:00+00:00')""",
        (batch_id, digest, state),
    )


def test_migration_adds_submission_tables_and_active_shop_guard(tmp_path) -> None:  # type: ignore[no-untyped-def]
    factory = create_connection_factory(tmp_path / "repair.sqlite3")
    with closing(factory()) as connection, connection:
        migrate(connection)
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 3
        names = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert {"submission_runs", "submission_run_items"} <= names
        _seed_review_batches(connection)
        _insert_run(
            connection,
            batch_id=1,
            digest="digest-1",
            state="canary_running",
        )

        with pytest.raises(sqlite3.IntegrityError):
            _insert_run(
                connection,
                batch_id=2,
                digest="digest-2",
                state="running",
            )

        connection.execute(
            "UPDATE submission_runs SET state='completed' WHERE review_batch_id=1"
        )
        _insert_run(
            connection,
            batch_id=3,
            digest="digest-3",
            state="running",
        )


def test_submission_migration_is_idempotent() -> None:
    connection = sqlite3.connect(":memory:")
    migrate(connection)
    before = connection.execute(
        "SELECT type, name, sql FROM sqlite_master "
        "WHERE name LIKE 'submission_%' ORDER BY type, name"
    ).fetchall()

    migrate(connection)

    after = connection.execute(
        "SELECT type, name, sql FROM sqlite_master "
        "WHERE name LIKE 'submission_%' ORDER BY type, name"
    ).fetchall()
    assert after == before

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


def _replace_with_v3_submission_schema(connection: sqlite3.Connection) -> None:
    connection.commit()
    connection.execute("PRAGMA foreign_keys=OFF")
    connection.executescript(
        """
        BEGIN;
        DROP TABLE error_contract_discovery_samples;
        DROP TABLE error_contract_discovery_runs;
        DROP TABLE seller_api_shadow_errors;
        DROP TABLE seller_api_shadow_products;
        DROP TABLE seller_api_shadow_runs;
        DROP TABLE submission_run_items;
        DROP TABLE submission_runs;
        CREATE TABLE submission_runs (
            id INTEGER PRIMARY KEY,
            review_batch_id INTEGER NOT NULL UNIQUE
                REFERENCES candidate_review_batches(id),
            account_id INTEGER NOT NULL REFERENCES accounts(id),
            shop_id INTEGER NOT NULL REFERENCES shops(id),
            candidate_digest TEXT NOT NULL,
            state TEXT NOT NULL CHECK(state IN (
                'canary_running', 'awaiting_canary_confirmation',
                'running', 'stop_requested', 'completed', 'stopped',
                'stopped_uncertain'
            )),
            canary_task_id INTEGER REFERENCES repair_tasks(id),
            stop_requested INTEGER NOT NULL DEFAULT 0 CHECK(stop_requested IN (0, 1)),
            confirmed_by TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            canary_confirmed_at TEXT,
            completed_at TEXT,
            last_error_type TEXT,
            last_error_message TEXT
        );
        CREATE UNIQUE INDEX submission_runs_active_shop_idx
            ON submission_runs(shop_id)
            WHERE state IN (
                'canary_running', 'awaiting_canary_confirmation',
                'running', 'stop_requested'
            );
        CREATE TABLE submission_run_items (
            run_id INTEGER NOT NULL REFERENCES submission_runs(id) ON DELETE CASCADE,
            task_id INTEGER NOT NULL REFERENCES repair_tasks(id),
            position INTEGER NOT NULL CHECK(position > 0),
            item_id TEXT NOT NULL,
            offer_id TEXT NOT NULL,
            original_name TEXT NOT NULL,
            proposed_name TEXT NOT NULL,
            state TEXT NOT NULL CHECK(state IN (
                'pending', 'processing', 'submitted', 'failed', 'uncertain'
            )),
            update_ack INTEGER CHECK(update_ack IN (0, 1)),
            draft_ack INTEGER CHECK(draft_ack IN (0, 1)),
            started_at TEXT,
            finished_at TEXT,
            error_type TEXT,
            error_message TEXT,
            PRIMARY KEY(run_id, task_id),
            UNIQUE(run_id, position)
        );
        CREATE INDEX submission_run_items_state_idx
            ON submission_run_items(run_id, state, position);
        PRAGMA user_version=3;
        COMMIT;
        """
    )
    connection.execute("PRAGMA foreign_keys=ON")


def _replace_with_v9_submission_runs_schema(connection: sqlite3.Connection) -> None:
    connection.commit()
    connection.execute("PRAGMA foreign_keys=OFF")
    connection.executescript(
        """
        BEGIN;
        DROP TABLE submission_runs;
        CREATE TABLE submission_runs (
            id INTEGER PRIMARY KEY,
            review_batch_id INTEGER NOT NULL
                REFERENCES candidate_review_batches(id),
            account_id INTEGER NOT NULL REFERENCES accounts(id),
            shop_id INTEGER NOT NULL REFERENCES shops(id),
            candidate_digest TEXT NOT NULL,
            state TEXT NOT NULL CHECK(state IN (
                'canary_running', 'awaiting_canary_confirmation',
                'running', 'stop_requested', 'completed', 'stopped',
                'stopped_uncertain'
            )),
            canary_task_id INTEGER REFERENCES repair_tasks(id),
            stop_requested INTEGER NOT NULL DEFAULT 0
                CHECK(stop_requested IN (0, 1)),
            confirmed_by TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            canary_confirmed_at TEXT,
            completed_at TEXT,
            last_error_type TEXT,
            last_error_message TEXT
        );
        CREATE UNIQUE INDEX submission_runs_active_shop_idx
            ON submission_runs(shop_id)
            WHERE state IN (
                'canary_running', 'awaiting_canary_confirmation',
                'running', 'stop_requested'
            );
        CREATE INDEX submission_runs_review_batch_idx
            ON submission_runs(review_batch_id, id);
        PRAGMA user_version=9;
        COMMIT;
        """
    )
    connection.execute("PRAGMA foreign_keys=ON")


def test_migration_adds_submission_tables_and_active_shop_guard(tmp_path) -> None:  # type: ignore[no-untyped-def]
    factory = create_connection_factory(tmp_path / "repair.sqlite3")
    with closing(factory()) as connection, connection:
        migrate(connection)
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 10
        names = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert {"submission_runs", "submission_run_items"} <= names
        item_columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(submission_run_items)")
        }
        assert {
            "phase",
            "draft_saved_at",
            "submission_started_at",
            "evidence_json",
        } <= item_columns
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


def test_v4_preserves_history_and_allows_same_batch_retry(tmp_path) -> None:  # type: ignore[no-untyped-def]
    factory = create_connection_factory(tmp_path / "repair.sqlite3")
    with closing(factory()) as connection, connection:
        migrate(connection)
        _seed_review_batches(connection)
        connection.execute(
            """INSERT INTO repair_tasks
               (id, shop_id, item_id, rule_version, original_name, status,
                created_at, updated_at)
               VALUES (1, 1, 'item-1', 'title-v1', 'Old', 'submission_failed',
                       '2026-07-15T00:00:00+00:00',
                       '2026-07-15T00:01:00+00:00')"""
        )
        _replace_with_v3_submission_schema(connection)
        connection.execute(
            """INSERT INTO submission_runs
               (id, review_batch_id, account_id, shop_id, candidate_digest,
                state, canary_task_id, stop_requested, created_at, updated_at,
                completed_at, last_error_type, last_error_message)
               VALUES (1, 1, 1, 1, 'digest-1', 'stopped_uncertain', 1, 1,
                       '2026-07-15T00:00:00+00:00',
                       '2026-07-15T00:02:00+00:00',
                       '2026-07-15T00:02:00+00:00', 'TimeoutError',
                       'acknowledgement timeout')"""
        )
        connection.execute(
            """INSERT INTO submission_run_items
               (run_id, task_id, position, item_id, offer_id, original_name,
                proposed_name, state, started_at, finished_at, error_type,
                error_message)
               VALUES (1, 1, 1, 'item-1', 'offer-1', 'Old', 'New',
                       'uncertain', '2026-07-15T00:01:00+00:00',
                       '2026-07-15T00:02:00+00:00', 'TimeoutError',
                       'acknowledgement timeout')"""
        )
        connection.commit()

        migrate(connection)

        assert connection.execute("PRAGMA user_version").fetchone()[0] == 10
        assert tuple(
            connection.execute(
                """SELECT state, stop_requested, completed_at, last_error_type,
                          last_error_message FROM submission_runs WHERE id=1"""
            ).fetchone()
        ) == (
            "stopped_uncertain",
            1,
            "2026-07-15T00:02:00+00:00",
            "TimeoutError",
            "acknowledgement timeout",
        )
        assert tuple(
            connection.execute(
                """SELECT phase, draft_saved_at, submission_started_at,
                          evidence_json
                   FROM submission_run_items WHERE run_id=1 AND task_id=1"""
            ).fetchone()
        ) == ("manual_review_required", None, None, "{}")
        assert tuple(
            connection.execute(
                """SELECT state, started_at, finished_at, error_type, error_message
                   FROM submission_run_items WHERE run_id=1 AND task_id=1"""
            ).fetchone()
        ) == (
            "uncertain",
            "2026-07-15T00:01:00+00:00",
            "2026-07-15T00:02:00+00:00",
            "TimeoutError",
            "acknowledgement timeout",
        )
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
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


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


def test_v10_preserves_valid_submission_run_and_allows_partial_completion(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    factory = create_connection_factory(tmp_path / "repair.sqlite3")
    with closing(factory()) as connection, connection:
        migrate(connection)
        _seed_review_batches(connection)
        _replace_with_v9_submission_runs_schema(connection)
        with pytest.raises(sqlite3.IntegrityError):
            _insert_run(
                connection,
                batch_id=1,
                digest="digest-1",
                state="completed_with_failures",
            )
        _insert_run(
            connection,
            batch_id=1,
            digest="digest-1",
            state="completed",
        )
        connection.commit()

        migrate(connection)

        assert connection.execute("PRAGMA user_version").fetchone()[0] == 10
        assert tuple(
            connection.execute(
                """SELECT review_batch_id, account_id, shop_id, candidate_digest, state
                   FROM submission_runs WHERE id=1"""
            ).fetchone()
        ) == (1, 1, 1, "digest-1", "completed")
        connection.execute(
            "UPDATE submission_runs SET state='completed_with_failures' WHERE id=1"
        )
        _insert_run(
            connection,
            batch_id=2,
            digest="digest-2",
            state="running",
        )
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_v10_migration_rolls_back_when_foreign_key_check_fails(tmp_path) -> None:  # type: ignore[no-untyped-def]
    factory = create_connection_factory(tmp_path / "repair.sqlite3")
    with closing(factory()) as connection, connection:
        migrate(connection)
        _seed_review_batches(connection)
        _replace_with_v9_submission_runs_schema(connection)
        connection.execute("PRAGMA foreign_keys=OFF")
        connection.execute(
            """INSERT INTO submission_runs
               (review_batch_id, account_id, shop_id, candidate_digest, state,
                created_at, updated_at)
               VALUES (1, 999, 1, 'digest-1', 'completed',
                       '2026-07-15T00:00:00+00:00',
                       '2026-07-15T00:00:00+00:00')"""
        )
        connection.commit()
        connection.execute("PRAGMA foreign_keys=ON")

        with pytest.raises(sqlite3.IntegrityError):
            migrate(connection)

        assert connection.execute("PRAGMA user_version").fetchone()[0] == 9
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "UPDATE submission_runs SET state='completed_with_failures' WHERE id=1"
            )


def test_migrate_rejects_active_transaction_before_schema_changes(tmp_path) -> None:  # type: ignore[no-untyped-def]
    factory = create_connection_factory(tmp_path / "repair.sqlite3")
    with closing(factory()) as connection, connection:
        migrate(connection)
        _seed_review_batches(connection)
        _replace_with_v9_submission_runs_schema(connection)
        connection.execute("BEGIN")

        with pytest.raises(RuntimeError, match="active transaction"):
            migrate(connection)

        assert connection.in_transaction
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 9
        connection.rollback()
        with pytest.raises(sqlite3.IntegrityError):
            _insert_run(
                connection,
                batch_id=1,
                digest="digest-1",
                state="completed_with_failures",
            )

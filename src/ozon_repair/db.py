"""SQLite schema migration and connection configuration."""

import sqlite3
from collections.abc import Callable
from pathlib import Path


def create_connection_factory(
    database_path: Path, *, timeout: float = 30.0
) -> Callable[[], sqlite3.Connection]:
    """Create configured SQLite connections for all file-backed repositories."""

    def connect() -> sqlite3.Connection:
        connection = sqlite3.connect(database_path, timeout=timeout)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=WAL")
        return connection

    return connect


def migrate(connection: sqlite3.Connection) -> None:
    connection.execute("PRAGMA foreign_keys=ON")
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version < 1:
        connection.executescript(
            """
        CREATE TABLE accounts (
            id INTEGER PRIMARY KEY, account_code TEXT NOT NULL UNIQUE,
            email_hint TEXT NOT NULL, user_data_dir TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
            last_login_verified_at TEXT, last_successful_run_at TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE shops (
            id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id),
            company_id TEXT NOT NULL, display_name TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1, last_successful_scan_at TEXT,
            UNIQUE(account_id, company_id)
        );
        CREATE TABLE product_errors (
            id INTEGER PRIMARY KEY, shop_id INTEGER NOT NULL REFERENCES shops(id),
            item_id TEXT NOT NULL, offer_id TEXT NOT NULL, current_name TEXT NOT NULL,
            chinese_category TEXT NOT NULL, error_code TEXT NOT NULL, error_field TEXT,
            attribute_id TEXT, attribute_name TEXT, description TEXT NOT NULL,
            first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, response_summary TEXT
        );
        CREATE INDEX product_errors_shop_item_idx ON product_errors(shop_id, item_id);
        CREATE TABLE translations (
            id INTEGER PRIMARY KEY, normalized_chinese TEXT NOT NULL UNIQUE,
            russian_text TEXT NOT NULL, source TEXT NOT NULL, approval_state TEXT NOT NULL,
            service_version TEXT, vocabulary_version TEXT, created_at TEXT NOT NULL,
            approved_at TEXT, use_count INTEGER NOT NULL DEFAULT 0, last_used_at TEXT
        );
        CREATE TABLE repair_tasks (
            id INTEGER PRIMARY KEY, shop_id INTEGER NOT NULL REFERENCES shops(id),
            item_id TEXT NOT NULL, rule_version TEXT NOT NULL, original_name TEXT NOT NULL,
            proposed_name TEXT, translation_id INTEGER REFERENCES translations(id),
            status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
            last_error_type TEXT, last_error_message TEXT, submitted_at TEXT,
            reviewed_at TEXT, product_url TEXT, failure_screenshot_path TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            UNIQUE(shop_id, item_id, rule_version)
        );
        CREATE INDEX repair_tasks_status_idx ON repair_tasks(status);
        CREATE TABLE runs (
            id INTEGER PRIMARY KEY, mode TEXT NOT NULL, started_at TEXT NOT NULL,
            ended_at TEXT, account_count INTEGER NOT NULL DEFAULT 0,
            shop_count INTEGER NOT NULL DEFAULT 0, product_count INTEGER NOT NULL DEFAULT 0,
            succeeded_count INTEGER NOT NULL DEFAULT 0, failed_count INTEGER NOT NULL DEFAULT 0,
            skipped_count INTEGER NOT NULL DEFAULT 0, manual_count INTEGER NOT NULL DEFAULT 0,
            circuit_reason TEXT, result TEXT
        );
        PRAGMA user_version=1;
        """
        )
        connection.commit()
        version = 1
    if version < 2:
        try:
            connection.executescript(
                """
                BEGIN;
                CREATE TABLE candidate_review_batches (
                    id INTEGER PRIMARY KEY,
                    account_id INTEGER NOT NULL REFERENCES accounts(id),
                    shop_id INTEGER NOT NULL REFERENCES shops(id),
                    vocabulary_version TEXT NOT NULL,
                    sample_policy_version TEXT NOT NULL,
                    task_count INTEGER NOT NULL CHECK(task_count > 0),
                    candidate_digest TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('pending', 'approved')),
                    reviewer_name TEXT,
                    created_at TEXT NOT NULL,
                    approved_at TEXT,
                    UNIQUE(shop_id, candidate_digest, sample_policy_version)
                );
                CREATE INDEX candidate_review_batches_target_idx
                    ON candidate_review_batches(account_id, shop_id, status);
                CREATE TABLE candidate_review_samples (
                    batch_id INTEGER NOT NULL
                        REFERENCES candidate_review_batches(id) ON DELETE CASCADE,
                    task_id INTEGER NOT NULL REFERENCES repair_tasks(id),
                    sample_order INTEGER NOT NULL,
                    chinese_category TEXT NOT NULL,
                    current_name TEXT NOT NULL,
                    proposed_name TEXT NOT NULL,
                    confirmed_at TEXT,
                    PRIMARY KEY(batch_id, task_id),
                    UNIQUE(batch_id, sample_order)
                );
                PRAGMA user_version=2;
                COMMIT;
                """
            )
        except Exception:
            connection.rollback()
            raise
        version = 2
    if version < 3:
        try:
            connection.executescript(
                """
                BEGIN;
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
                    run_id INTEGER NOT NULL
                        REFERENCES submission_runs(id) ON DELETE CASCADE,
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
        except Exception:
            connection.rollback()
            raise

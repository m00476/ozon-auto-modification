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
    if connection.execute("PRAGMA user_version").fetchone()[0] >= 1:
        return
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

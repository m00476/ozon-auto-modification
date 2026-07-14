import sqlite3

from ozon_repair.db import migrate


def test_migration_creates_required_tables() -> None:
    conn = sqlite3.connect(":memory:")
    migrate(conn)
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"accounts", "shops", "product_errors", "repair_tasks", "translations", "runs"} <= tables


def test_migration_is_idempotent() -> None:
    conn = sqlite3.connect(":memory:")
    migrate(conn)
    migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1

import sqlite3

import pytest

from ozon_repair.db import create_connection_factory, migrate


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


def test_connection_factory_enables_foreign_keys_for_each_connection(tmp_path) -> None:  # type: ignore[no-untyped-def]
    connection_factory = create_connection_factory(tmp_path / "repair.sqlite3")

    first = connection_factory()
    second = connection_factory()

    assert first.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert second.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert first.row_factory is sqlite3.Row
    first.close()
    second.close()


def test_configured_connection_rejects_orphan_shop(tmp_path) -> None:  # type: ignore[no-untyped-def]
    connection_factory = create_connection_factory(tmp_path / "repair.sqlite3")
    with connection_factory() as connection:
        migrate(connection)

    with connection_factory() as connection, pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO shops(account_id, company_id, display_name) VALUES (?, ?, ?)",
            (404, "missing-account", "Orphan shop"),
        )

import sqlite3

import pytest

from ozon_repair.db import create_connection_factory, migrate


def test_migration_creates_required_tables() -> None:
    conn = sqlite3.connect(":memory:")
    migrate(conn)
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {
        "accounts",
        "shops",
        "product_errors",
        "repair_tasks",
        "translations",
        "runs",
        "candidate_review_batches",
        "candidate_review_samples",
        "seller_api_shadow_runs",
        "seller_api_shadow_products",
        "seller_api_shadow_errors",
    } <= tables


def test_migration_is_idempotent() -> None:
    conn = sqlite3.connect(":memory:")
    migrate(conn)
    migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 6


def test_migrate_v1_adds_review_tables_without_data_loss() -> None:
    connection = sqlite3.connect(":memory:")
    migrate(connection)
    connection.execute("DROP TABLE IF EXISTS seller_api_shadow_errors")
    connection.execute("DROP TABLE IF EXISTS seller_api_shadow_products")
    connection.execute("DROP TABLE IF EXISTS seller_api_shadow_runs")
    connection.execute("DROP TABLE IF EXISTS submission_run_items")
    connection.execute("DROP TABLE IF EXISTS submission_runs")
    connection.execute("DROP TABLE IF EXISTS candidate_review_samples")
    connection.execute("DROP TABLE IF EXISTS candidate_review_batches")
    connection.execute("PRAGMA user_version=1")
    connection.execute(
        """INSERT INTO accounts(
               id, account_code, email_hint, user_data_dir, status, enabled, created_at
           ) VALUES (1, 'account-1', 'masked@example.test', 'profiles/account-1',
                     'authenticated', 1, '2026-07-15T00:00:00+00:00')"""
    )
    connection.execute(
        """INSERT INTO shops(id, account_id, company_id, display_name, enabled)
           VALUES (10, 1, 'company-10', 'shop-10', 1)"""
    )
    connection.commit()

    migrate(connection)

    tables = {
        row[0]
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert {"candidate_review_batches", "candidate_review_samples"} <= tables
    assert connection.execute("PRAGMA user_version").fetchone()[0] == 6
    assert connection.execute("SELECT account_code FROM accounts").fetchone()[0] == "account-1"
    assert connection.execute("SELECT display_name FROM shops").fetchone()[0] == "shop-10"


def test_review_migration_is_schema_idempotent() -> None:
    connection = sqlite3.connect(":memory:")
    migrate(connection)
    before = connection.execute(
        "SELECT type, name, sql FROM sqlite_master "
        "WHERE name LIKE 'candidate_review_%' ORDER BY type, name"
    ).fetchall()

    migrate(connection)

    after = connection.execute(
        "SELECT type, name, sql FROM sqlite_master "
        "WHERE name LIKE 'candidate_review_%' ORDER BY type, name"
    ).fetchall()
    assert after == before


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

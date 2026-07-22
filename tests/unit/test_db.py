import hashlib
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
        "error_contract_discovery_runs",
        "error_contract_discovery_samples",
    } <= tables


def test_migration_is_idempotent() -> None:
    conn = sqlite3.connect(":memory:")
    migrate(conn)
    migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 10


def test_migrate_v1_adds_review_tables_without_data_loss() -> None:
    connection = sqlite3.connect(":memory:")
    migrate(connection)
    connection.execute("DROP TABLE IF EXISTS error_contract_discovery_samples")
    connection.execute("DROP TABLE IF EXISTS error_contract_discovery_runs")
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
    assert connection.execute("PRAGMA user_version").fetchone()[0] == 10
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


def test_error_contract_migration_has_isolated_checked_schema_and_indexes() -> None:
    connection = sqlite3.connect(":memory:")
    migrate(connection)

    run_columns = {
        row[1] for row in connection.execute("PRAGMA table_info(error_contract_discovery_runs)")
    }
    sample_columns = {
        row[1]
        for row in connection.execute("PRAGMA table_info(error_contract_discovery_samples)")
    }
    forbidden_fragments = {
        "raw",
        "response_header",
        "response_body",
        "cookie",
        "token",
        "screenshot",
    }
    assert not any(
        fragment in column
        for column in run_columns | sample_columns
        for fragment in forbidden_fragments
    )
    assert {
        "blocked_request_method",
        "blocked_request_path",
        "stage",
        "requested_samples",
        "observed_response_count",
        "candidate_count",
        "contract_fingerprint_sha256",
    } <= run_columns
    assert {
        "interface_text_sha256",
        "page_text_sha256",
        "contains_title_keyword",
        "comparison_result",
    } <= sample_columns

    indexes = {
        row[1]: row[4]
        for row in connection.execute("PRAGMA index_list(error_contract_discovery_runs)")
    }
    assert indexes["error_contract_discovery_runs_active_account_idx"] == 1
    index_sql = connection.execute(
        "SELECT sql FROM sqlite_master "
        "WHERE name='error_contract_discovery_runs_active_account_idx'"
    ).fetchone()[0]
    assert "WHERE state='running'" in index_sql

    foreign_keys = connection.execute(
        "PRAGMA foreign_key_list(error_contract_discovery_samples)"
    ).fetchall()
    assert any(
        row[2] == "error_contract_discovery_runs" and row[6] == "CASCADE"
        for row in foreign_keys
    )

    connection.execute(
        "INSERT INTO accounts(id, account_code, email_hint, user_data_dir, status, created_at) "
        "VALUES (1, 'a', 'm', 'p', 'authenticated', 'now')"
    )
    connection.execute(
        "INSERT INTO shops(id, account_id, company_id, display_name) VALUES (1, 1, 'c', 's')"
    )
    connection.execute(
        "INSERT INTO error_contract_discovery_runs "
        "(account_id, shop_id, state, stage, requested_samples, started_at) "
        "VALUES (1, 1, 'running', 'listening', 30, 'now')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "UPDATE error_contract_discovery_runs SET stage='preflight' WHERE id=1"
        )


@pytest.mark.parametrize(
    ("table", "columns", "values"),
    [
        (
            "error_contract_discovery_runs",
            "account_id, shop_id, state, requested_samples, started_at",
            "1, 1, 'unknown', 30, 'now'",
        ),
        (
            "error_contract_discovery_runs",
            "account_id, shop_id, state, requested_samples, started_at",
            "1, 1, 'running', 29, 'now'",
        ),
        (
            "error_contract_discovery_samples",
            "run_id, sample_order, item_id, offer_id, response_method, response_path, "
            "response_field_path, interface_error_text, interface_text_sha256, "
            "comparison_result, contains_title_keyword, observed_at, comparison_at",
            "1, 1, 'item', 'offer', 'POST', '/v1', '$.error', 'text', 'xyz', "
            "'matched', 1, 'now', 'now'",
        ),
    ],
)
def test_error_contract_schema_rejects_invalid_checked_values(
    table: str, columns: str, values: str
) -> None:
    connection = sqlite3.connect(":memory:")
    migrate(connection)
    connection.execute(
        "INSERT INTO accounts(id, account_code, email_hint, user_data_dir, status, created_at) "
        "VALUES (1, 'a', 'm', 'p', 'authenticated', 'now')"
    )
    connection.execute(
        "INSERT INTO shops(id, account_id, company_id, display_name) VALUES (1, 1, 'c', 's')"
    )
    if table.endswith("samples"):
        connection.execute(
            "INSERT INTO error_contract_discovery_runs "
            "(id, account_id, shop_id, state, requested_samples, started_at) "
            "VALUES (1, 1, 1, 'running', 30, 'now')"
        )

    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(f"INSERT INTO {table} ({columns}) VALUES ({values})")


def test_error_contract_schema_accepts_uppercase_hex_digests() -> None:
    connection = sqlite3.connect(":memory:")
    migrate(connection)
    connection.execute(
        "INSERT INTO accounts(id, account_code, email_hint, user_data_dir, status, created_at) "
        "VALUES (1, 'a', 'm', 'p', 'authenticated', 'now')"
    )
    connection.execute(
        "INSERT INTO shops(id, account_id, company_id, display_name) VALUES (1, 1, 'c', 's')"
    )
    connection.execute(
        "INSERT INTO error_contract_discovery_runs "
        "(id, account_id, shop_id, state, requested_samples, started_at) "
        "VALUES (1, 1, 1, 'running', 30, 'now')"
    )

    connection.execute(
        """INSERT INTO error_contract_discovery_samples
           (run_id, sample_order, item_id, offer_id, response_method, response_path,
            response_field_path, interface_error_text, interface_text_sha256,
            comparison_result, contains_title_keyword, observed_at, comparison_at)
           VALUES (1, 1, 'item', 'offer', 'POST', '/v1', '$.error', 'text', ?,
                   'matched', 1, 'now', 'now')""",
        ("A" * 64,),
    )


@pytest.mark.parametrize("comparison_result", ["matched", "mismatch", "page_missing"])
def test_error_contract_schema_rejects_empty_interface_for_non_missing_result(
    comparison_result: str,
) -> None:
    connection = sqlite3.connect(":memory:")
    migrate(connection)
    connection.execute(
        "INSERT INTO accounts(id, account_code, email_hint, user_data_dir, status, created_at) "
        "VALUES (1, 'a', 'm', 'p', 'authenticated', 'now')"
    )
    connection.execute(
        "INSERT INTO shops(id, account_id, company_id, display_name) VALUES (1, 1, 'c', 's')"
    )
    connection.execute(
        "INSERT INTO error_contract_discovery_runs "
        "(id, account_id, shop_id, state, requested_samples, started_at) "
        "VALUES (1, 1, 1, 'running', 30, 'now')"
    )

    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            """INSERT INTO error_contract_discovery_samples
               (run_id, sample_order, item_id, offer_id, response_method, response_path,
                response_field_path, interface_error_text, interface_text_sha256,
                comparison_result, contains_title_keyword, observed_at, comparison_at)
               VALUES (1, 1, 'item', 'offer', 'POST', '/v1', '$.error', '', ?,
                       ?, 0, 'now', 'now')""",
            (hashlib.sha256(b"").hexdigest(), comparison_result),
        )


def test_v7_migration_upgrades_v6_without_data_loss_and_is_schema_idempotent() -> None:
    connection = sqlite3.connect(":memory:")
    migrate(connection)
    connection.execute("DROP TABLE error_contract_discovery_samples")
    connection.execute("DROP TABLE error_contract_discovery_runs")
    connection.execute("PRAGMA user_version=6")
    connection.execute(
        "INSERT INTO accounts(id, account_code, email_hint, user_data_dir, status, created_at) "
        "VALUES (7, 'kept', 'masked', 'profile-kept', 'authenticated', 'now')"
    )
    connection.commit()

    migrate(connection)
    before = connection.execute(
        "SELECT type, name, sql FROM sqlite_master "
        "WHERE name LIKE 'error_contract_discovery_%' ORDER BY type, name"
    ).fetchall()
    migrate(connection)
    after = connection.execute(
        "SELECT type, name, sql FROM sqlite_master "
        "WHERE name LIKE 'error_contract_discovery_%' ORDER BY type, name"
    ).fetchall()

    assert connection.execute("PRAGMA user_version").fetchone()[0] == 10
    account_code = connection.execute(
        "SELECT account_code FROM accounts WHERE id=7"
    ).fetchone()[0]
    assert account_code == "kept"
    assert after == before


def test_v7_migration_rolls_back_all_schema_changes_on_failure() -> None:
    connection = sqlite3.connect(":memory:")
    migrate(connection)
    connection.execute("DROP TABLE error_contract_discovery_samples")
    connection.execute("DROP TABLE error_contract_discovery_runs")
    connection.execute("CREATE TABLE error_contract_discovery_samples(blocker TEXT)")
    connection.execute("PRAGMA user_version=6")
    connection.commit()

    with pytest.raises(sqlite3.OperationalError):
        migrate(connection)

    assert connection.execute("PRAGMA user_version").fetchone()[0] == 6
    assert connection.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE name='error_contract_discovery_runs'"
    ).fetchone()[0] == 0


def test_v8_migration_upgrades_v7_progress_without_data_loss() -> None:
    connection = sqlite3.connect(":memory:")
    migrate(connection)
    connection.execute(
        "INSERT INTO accounts(id, account_code, email_hint, user_data_dir, status, created_at) "
        "VALUES (1, 'a', 'm', 'p', 'authenticated', 'now')"
    )
    connection.execute(
        "INSERT INTO shops(id, account_id, company_id, display_name) VALUES (1, 1, 'c', 's')"
    )
    connection.execute(
        "INSERT INTO error_contract_discovery_runs "
        "(account_id, shop_id, state, requested_samples, started_at, stage) "
        "VALUES (1, 1, 'running', 30, 'now', 'filtering')"
    )
    connection.execute(
        "ALTER TABLE error_contract_discovery_runs "
        "DROP COLUMN blocked_request_method"
    )
    connection.execute(
        "ALTER TABLE error_contract_discovery_runs DROP COLUMN blocked_request_path"
    )
    connection.execute("ALTER TABLE error_contract_discovery_runs DROP COLUMN stage")
    connection.execute("PRAGMA user_version=7")
    connection.commit()

    migrate(connection)

    columns = {
        row[1] for row in connection.execute(
            "PRAGMA table_info(error_contract_discovery_runs)"
        )
    }
    assert "stage" in columns
    assert connection.execute("PRAGMA user_version").fetchone()[0] == 10
    assert connection.execute(
        "SELECT state, stage FROM error_contract_discovery_runs"
    ).fetchone() == ("running", "listening")


def test_v9_migration_adds_nullable_diagnostics_without_backfill() -> None:
    connection = sqlite3.connect(":memory:")
    migrate(connection)
    connection.execute(
        "INSERT INTO accounts(id, account_code, email_hint, user_data_dir, status, created_at) "
        "VALUES (1, 'a', 'm', 'p', 'authenticated', 'now')"
    )
    connection.execute(
        "INSERT INTO shops(id, account_id, company_id, display_name) "
        "VALUES (1, 1, 'c', 's')"
    )
    connection.execute(
        "INSERT INTO error_contract_discovery_runs "
        "(id, account_id, shop_id, state, stage, requested_samples, started_at, "
        "completed_at, error_type, error_message) "
        "VALUES (1, 1, 1, 'failed', 'finished', 30, 'start', 'end', "
        "'write_request_blocked', 'seller write request was blocked')"
    )
    connection.execute(
        "ALTER TABLE error_contract_discovery_runs "
        "DROP COLUMN blocked_request_method"
    )
    connection.execute(
        "ALTER TABLE error_contract_discovery_runs DROP COLUMN blocked_request_path"
    )
    connection.execute("PRAGMA user_version=8")
    connection.commit()

    migrate(connection)

    assert connection.execute("PRAGMA user_version").fetchone()[0] == 10
    assert connection.execute(
        "SELECT blocked_request_method, blocked_request_path "
        "FROM error_contract_discovery_runs WHERE id=1"
    ).fetchone() == (None, None)


def test_v8_migration_rolls_back_when_v7_state_is_corrupt() -> None:
    connection = sqlite3.connect(":memory:")
    migrate(connection)
    connection.execute("PRAGMA user_version=7")
    connection.execute("PRAGMA ignore_check_constraints=ON")
    connection.execute(
        "INSERT INTO accounts(id, account_code, email_hint, user_data_dir, status, created_at) "
        "VALUES (1, 'a', 'm', 'p', 'authenticated', 'now')"
    )
    connection.execute(
        "INSERT INTO shops(id, account_id, company_id, display_name) VALUES (1, 1, 'c', 's')"
    )
    connection.execute(
        "INSERT INTO error_contract_discovery_runs "
        "(account_id, shop_id, state, requested_samples, started_at, stage) "
        "VALUES (1, 1, 'corrupt', 30, 'now', 'listening')"
    )
    connection.execute("ALTER TABLE error_contract_discovery_runs DROP COLUMN stage")
    connection.commit()
    connection.execute("PRAGMA ignore_check_constraints=OFF")

    with pytest.raises(sqlite3.IntegrityError, match="invalid v7 discovery state"):
        migrate(connection)

    assert connection.execute("PRAGMA user_version").fetchone()[0] == 7
    assert "stage" not in {
        row[1] for row in connection.execute(
            "PRAGMA table_info(error_contract_discovery_runs)"
        )
    }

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
    if version < 10 and connection.in_transaction:
        raise RuntimeError("cannot migrate while connection has an active transaction")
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
        version = 3
    if version < 4:
        connection.execute("PRAGMA foreign_keys=OFF")
        try:
            connection.executescript(
                """
                BEGIN;
                CREATE TABLE submission_runs_v4 (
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
                CREATE TABLE submission_run_items_v4 (
                    run_id INTEGER NOT NULL
                        REFERENCES submission_runs_v4(id) ON DELETE CASCADE,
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
                INSERT INTO submission_runs_v4
                    (id, review_batch_id, account_id, shop_id, candidate_digest,
                     state, canary_task_id, stop_requested, confirmed_by,
                     created_at, updated_at, canary_confirmed_at, completed_at,
                     last_error_type, last_error_message)
                SELECT id, review_batch_id, account_id, shop_id, candidate_digest,
                       state, canary_task_id, stop_requested, confirmed_by,
                       created_at, updated_at, canary_confirmed_at, completed_at,
                       last_error_type, last_error_message
                FROM submission_runs;
                INSERT INTO submission_run_items_v4
                    (run_id, task_id, position, item_id, offer_id, original_name,
                     proposed_name, state, update_ack, draft_ack, started_at,
                     finished_at, error_type, error_message)
                SELECT run_id, task_id, position, item_id, offer_id, original_name,
                       proposed_name, state, update_ack, draft_ack, started_at,
                       finished_at, error_type, error_message
                FROM submission_run_items;
                DROP TABLE submission_run_items;
                DROP TABLE submission_runs;
                ALTER TABLE submission_runs_v4 RENAME TO submission_runs;
                ALTER TABLE submission_run_items_v4 RENAME TO submission_run_items;
                CREATE UNIQUE INDEX submission_runs_active_shop_idx
                    ON submission_runs(shop_id)
                    WHERE state IN (
                        'canary_running', 'awaiting_canary_confirmation',
                        'running', 'stop_requested'
                    );
                CREATE INDEX submission_runs_review_batch_idx
                    ON submission_runs(review_batch_id, id);
                CREATE INDEX submission_run_items_state_idx
                    ON submission_run_items(run_id, state, position);
                """
            )
            violations = connection.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise sqlite3.IntegrityError(
                    f"submission migration has foreign-key violations: {violations!r}"
                )
            connection.execute("PRAGMA user_version=4")
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.execute("PRAGMA foreign_keys=ON")
        version = 4
    if version < 5:
        try:
            connection.executescript(
                """
                BEGIN;
                ALTER TABLE submission_run_items ADD COLUMN phase TEXT NOT NULL
                    DEFAULT 'pending' CHECK(phase IN (
                        'pending', 'preflight', 'draft_saved', 'submitting',
                        'submitted', 'failed_safe', 'draft_saved_not_submitted',
                        'manual_review_required'
                    ));
                ALTER TABLE submission_run_items ADD COLUMN draft_saved_at TEXT;
                ALTER TABLE submission_run_items
                    ADD COLUMN submission_started_at TEXT;
                ALTER TABLE submission_run_items ADD COLUMN evidence_json TEXT
                    NOT NULL DEFAULT '{}';
                UPDATE submission_run_items
                   SET phase = CASE state
                       WHEN 'pending' THEN 'pending'
                       WHEN 'submitted' THEN 'submitted'
                       WHEN 'failed' THEN 'failed_safe'
                       ELSE 'manual_review_required'
                   END;
                PRAGMA user_version=5;
                COMMIT;
                """
            )
        except Exception:
            connection.rollback()
            raise
        version = 5
    if version < 6:
        try:
            connection.executescript(
                """
                BEGIN;
                CREATE TABLE seller_api_shadow_runs (
                    id INTEGER PRIMARY KEY,
                    account_id INTEGER NOT NULL REFERENCES accounts(id),
                    shop_id INTEGER NOT NULL REFERENCES shops(id),
                    state TEXT NOT NULL
                        CHECK(state IN ('running', 'completed', 'failed')),
                    requested_limit INTEGER NOT NULL
                        CHECK(requested_limit BETWEEN 1 AND 100),
                    list_item_count INTEGER NOT NULL DEFAULT 0,
                    info_item_count INTEGER NOT NULL DEFAULT 0,
                    explicit_error_item_count INTEGER NOT NULL DEFAULT 0,
                    status_fallback_item_count INTEGER NOT NULL DEFAULT 0,
                    total_error_count INTEGER NOT NULL DEFAULT 0,
                    has_next_page INTEGER NOT NULL DEFAULT 0
                        CHECK(has_next_page IN (0, 1)),
                    raw_snapshot_json TEXT,
                    raw_snapshot_sha256 TEXT,
                    started_at TEXT NOT NULL,
                    completed_at TEXT,
                    error_type TEXT,
                    error_message TEXT
                );
                CREATE UNIQUE INDEX seller_api_shadow_runs_active_account_idx
                    ON seller_api_shadow_runs(account_id) WHERE state='running';
                CREATE TABLE seller_api_shadow_products (
                    run_id INTEGER NOT NULL
                        REFERENCES seller_api_shadow_runs(id) ON DELETE CASCADE,
                    product_id TEXT NOT NULL,
                    offer_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    sku TEXT,
                    description_category_id TEXT,
                    type_id TEXT,
                    error_source TEXT NOT NULL
                        CHECK(error_source IN ('errors', 'statuses')),
                    PRIMARY KEY(run_id, product_id),
                    UNIQUE(run_id, offer_id)
                );
                CREATE TABLE seller_api_shadow_errors (
                    run_id INTEGER NOT NULL,
                    product_id TEXT NOT NULL,
                    position INTEGER NOT NULL CHECK(position > 0),
                    source TEXT NOT NULL CHECK(source IN ('errors', 'statuses')),
                    code TEXT,
                    field TEXT,
                    attribute_id TEXT,
                    message TEXT,
                    short_description TEXT,
                    status TEXT,
                    status_failed INTEGER CHECK(status_failed IN (0, 1)),
                    moderate_status TEXT,
                    validation_status TEXT,
                    status_name TEXT,
                    status_description TEXT,
                    status_tooltip TEXT,
                    PRIMARY KEY(run_id, product_id, position),
                    FOREIGN KEY(run_id, product_id)
                        REFERENCES seller_api_shadow_products(run_id, product_id)
                        ON DELETE CASCADE
                );
                PRAGMA user_version=6;
                COMMIT;
                """
            )
        except Exception:
            connection.rollback()
            raise
        version = 6
    if version < 7:
        try:
            connection.executescript(
                """
                BEGIN;
                CREATE TABLE error_contract_discovery_runs (
                    id INTEGER PRIMARY KEY,
                    account_id INTEGER NOT NULL REFERENCES accounts(id),
                    shop_id INTEGER NOT NULL REFERENCES shops(id),
                    state TEXT NOT NULL CHECK(state IN (
                        'running', 'validated', 'rejected',
                        'insufficient_samples', 'failed'
                    )),
                    requested_samples INTEGER NOT NULL CHECK(requested_samples = 30),
                    observed_response_count INTEGER NOT NULL DEFAULT 0
                        CHECK(observed_response_count >= 0),
                    candidate_count INTEGER NOT NULL DEFAULT 0 CHECK(candidate_count >= 0),
                    valid_sample_count INTEGER NOT NULL DEFAULT 0
                        CHECK(valid_sample_count >= 0),
                    matched_count INTEGER NOT NULL DEFAULT 0 CHECK(matched_count >= 0),
                    mismatch_count INTEGER NOT NULL DEFAULT 0 CHECK(mismatch_count >= 0),
                    missing_count INTEGER NOT NULL DEFAULT 0 CHECK(missing_count >= 0),
                    contract_method TEXT,
                    contract_path TEXT,
                    response_field_path TEXT,
                    contract_fingerprint_sha256 TEXT CHECK(
                        contract_fingerprint_sha256 IS NULL OR (
                            length(contract_fingerprint_sha256) = 64
                            AND contract_fingerprint_sha256 NOT GLOB '*[^0-9A-Fa-f]*'
                        )
                    ),
                    started_at TEXT NOT NULL,
                    completed_at TEXT,
                    error_type TEXT,
                    error_message TEXT
                );
                CREATE UNIQUE INDEX error_contract_discovery_runs_active_account_idx
                    ON error_contract_discovery_runs(account_id) WHERE state='running';
                CREATE INDEX error_contract_discovery_runs_target_idx
                    ON error_contract_discovery_runs(account_id, shop_id, id);
                CREATE TABLE error_contract_discovery_samples (
                    run_id INTEGER NOT NULL
                        REFERENCES error_contract_discovery_runs(id) ON DELETE CASCADE,
                    sample_order INTEGER NOT NULL CHECK(sample_order > 0),
                    item_id TEXT NOT NULL CHECK(length(trim(item_id)) > 0),
                    offer_id TEXT NOT NULL CHECK(length(trim(offer_id)) > 0),
                    response_method TEXT NOT NULL
                        CHECK(length(trim(response_method)) > 0),
                    response_path TEXT NOT NULL CHECK(length(trim(response_path)) > 0),
                    response_field_path TEXT NOT NULL
                        CHECK(length(trim(response_field_path)) > 0),
                    interface_error_text TEXT NOT NULL
                        CHECK(
                            comparison_result = 'response_missing'
                            OR length(trim(interface_error_text)) > 0
                        ),
                    page_error_text TEXT,
                    interface_text_sha256 TEXT NOT NULL CHECK(
                        length(interface_text_sha256) = 64
                        AND interface_text_sha256 NOT GLOB '*[^0-9A-Fa-f]*'
                    ),
                    page_text_sha256 TEXT CHECK(
                        page_text_sha256 IS NULL OR (
                            length(page_text_sha256) = 64
                            AND page_text_sha256 NOT GLOB '*[^0-9A-Fa-f]*'
                        )
                    ),
                    comparison_result TEXT NOT NULL CHECK(comparison_result IN (
                        'matched', 'mismatch', 'page_missing', 'response_missing'
                    )),
                    contains_title_keyword INTEGER NOT NULL
                        CHECK(contains_title_keyword IN (0, 1)),
                    error_code TEXT,
                    attribute_id TEXT,
                    error_field TEXT,
                    observed_at TEXT NOT NULL,
                    comparison_at TEXT NOT NULL,
                    PRIMARY KEY(run_id, sample_order),
                    UNIQUE(run_id, item_id, interface_text_sha256)
                );
                PRAGMA user_version=7;
                COMMIT;
                """
            )
        except Exception:
            connection.rollback()
            raise
        version = 7
    if version < 8:
        try:
            connection.execute("BEGIN")
            invalid_state = connection.execute(
                "SELECT state FROM error_contract_discovery_runs "
                "WHERE state NOT IN ('running', 'validated', 'rejected', "
                "'insufficient_samples', 'failed') LIMIT 1"
            ).fetchone()
            if invalid_state is not None:
                raise sqlite3.IntegrityError("invalid v7 discovery state")
            connection.execute(
                "ALTER TABLE error_contract_discovery_runs ADD COLUMN stage TEXT "
                "NOT NULL DEFAULT 'listening' CHECK(stage IN ("
                "'listening', 'filtering', 'page_comparison', 'finalizing', 'finished'))"
            )
            connection.execute(
                "UPDATE error_contract_discovery_runs SET stage='finished' "
                "WHERE state<>'running'"
            )
            connection.execute("PRAGMA user_version=8")
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        version = 8
    if version < 9:
        try:
            connection.execute("BEGIN")
            connection.execute(
                "ALTER TABLE error_contract_discovery_runs "
                "ADD COLUMN blocked_request_method TEXT"
            )
            connection.execute(
                "ALTER TABLE error_contract_discovery_runs "
                "ADD COLUMN blocked_request_path TEXT"
            )
            connection.execute("PRAGMA user_version=9")
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        version = 9
    if version < 10:
        connection.execute("PRAGMA foreign_keys=OFF")
        try:
            connection.executescript(
                """
                BEGIN;
                CREATE TABLE submission_runs_v10 (
                    id INTEGER PRIMARY KEY,
                    review_batch_id INTEGER NOT NULL
                        REFERENCES candidate_review_batches(id),
                    account_id INTEGER NOT NULL REFERENCES accounts(id),
                    shop_id INTEGER NOT NULL REFERENCES shops(id),
                    candidate_digest TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN (
                        'canary_running', 'awaiting_canary_confirmation',
                        'running', 'stop_requested', 'completed',
                        'completed_with_failures', 'stopped', 'stopped_uncertain'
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
                INSERT INTO submission_runs_v10
                    (id, review_batch_id, account_id, shop_id, candidate_digest,
                     state, canary_task_id, stop_requested, confirmed_by,
                     created_at, updated_at, canary_confirmed_at, completed_at,
                     last_error_type, last_error_message)
                SELECT id, review_batch_id, account_id, shop_id, candidate_digest,
                       state, canary_task_id, stop_requested, confirmed_by,
                       created_at, updated_at, canary_confirmed_at, completed_at,
                       last_error_type, last_error_message
                FROM submission_runs;
                DROP TABLE submission_runs;
                ALTER TABLE submission_runs_v10 RENAME TO submission_runs;
                CREATE UNIQUE INDEX submission_runs_active_shop_idx
                    ON submission_runs(shop_id)
                    WHERE state IN (
                        'canary_running', 'awaiting_canary_confirmation',
                        'running', 'stop_requested'
                    );
                CREATE INDEX submission_runs_review_batch_idx
                    ON submission_runs(review_batch_id, id);
                """
            )
            violations = connection.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise sqlite3.IntegrityError(
                    f"submission migration has foreign-key violations: {violations!r}"
                )
            connection.execute("PRAGMA user_version=10")
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.execute("PRAGMA foreign_keys=ON")

import sqlite3

import pytest

from ozon_repair.db import create_connection_factory, migrate
from ozon_repair.domain.models import ScanTarget
from ozon_repair.repositories.seller_api_shadow import (
    SellerApiShadowConflict,
    SellerApiShadowRepository,
)
from ozon_repair.seller_api.models import (
    OfficialScanBatch,
    ShadowError,
    ShadowProduct,
)


def repository(tmp_path):  # type: ignore[no-untyped-def]
    factory = create_connection_factory(tmp_path / "repair.sqlite3")
    with factory() as connection:
        migrate(connection)
        connection.execute(
            """INSERT INTO accounts
               (id, account_code, email_hint, user_data_dir, status, enabled, created_at)
               VALUES (1, 'account-1', 'masked', 'profiles/account-1',
                       'authenticated', 1, '2026-07-17T00:00:00+00:00')"""
        )
        connection.execute(
            """INSERT INTO shops(id, account_id, company_id, display_name, enabled)
               VALUES (1, 1, 'company-1', 'Ozon-839', 1)"""
        )
    return factory, SellerApiShadowRepository(factory)


def batch(*, duplicate_offer: bool = False) -> OfficialScanBatch:
    first = ShadowProduct(
        product_id="product-1",
        offer_id="offer-1",
        name="First",
        sku="sku-1",
        description_category_id="201",
        type_id="301",
        error_source="errors",
        errors=(
            ShadowError(
                position=1,
                source="errors",
                code="name_error",
                field="name",
                message="Fix name",
            ),
        ),
    )
    second = ShadowProduct(
        product_id="product-2",
        offer_id="offer-1" if duplicate_offer else "offer-2",
        name="Second",
        sku=None,
        description_category_id=None,
        type_id=None,
        error_source="statuses",
        errors=(
            ShadowError(
                position=1,
                source="statuses",
                status="declined",
                status_failed=True,
            ),
        ),
    )
    return OfficialScanBatch(
        products=(first, second),
        list_item_count=2,
        info_item_count=2,
        explicit_error_item_count=1,
        status_fallback_item_count=1,
        total_error_count=1,
        has_next_page=True,
        raw_responses={},
    )


def test_repository_completes_one_atomic_shadow_run(tmp_path) -> None:  # type: ignore[no-untyped-def]
    factory, repo = repository(tmp_path)
    run_id = repo.start(ScanTarget(1, 1), 100)

    repo.complete(run_id, batch(), '{"safe":true}', "a" * 64)
    detail = repo.get(run_id)

    assert detail["run"]["state"] == "completed"
    assert detail["run"]["requested_limit"] == 100
    assert detail["run"]["list_item_count"] == 2
    assert detail["run"]["explicit_error_item_count"] == 1
    assert detail["run"]["status_fallback_item_count"] == 1
    assert detail["run"]["total_error_count"] == 1
    assert "raw_snapshot_json" not in detail["run"]
    assert [row["offer_id"] for row in detail["products"]] == ["offer-1", "offer-2"]
    assert [row["source"] for row in detail["errors"]] == ["errors", "statuses"]
    with factory() as connection:
        stored = connection.execute(
            "SELECT raw_snapshot_json, raw_snapshot_sha256 FROM seller_api_shadow_runs"
        ).fetchone()
    assert tuple(stored) == ('{"safe":true}', "a" * 64)


def test_repository_rejects_concurrent_running_scan_for_account(tmp_path) -> None:  # type: ignore[no-untyped-def]
    _, repo = repository(tmp_path)
    repo.start(ScanTarget(1, 1), 100)

    with pytest.raises(SellerApiShadowConflict, match="already running"):
        repo.start(ScanTarget(1, 1), 100)


def test_repository_rolls_back_partial_children_before_failure(tmp_path) -> None:  # type: ignore[no-untyped-def]
    factory, repo = repository(tmp_path)
    run_id = repo.start(ScanTarget(1, 1), 100)

    with pytest.raises(sqlite3.IntegrityError):
        repo.complete(run_id, batch(duplicate_offer=True), "{}", "b" * 64)

    with factory() as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM seller_api_shadow_products"
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT state FROM seller_api_shadow_runs WHERE id=?", (run_id,)
        ).fetchone()[0] == "running"

    repo.fail(run_id, "IntegrityError", "safe failure")
    assert repo.get(run_id)["run"]["state"] == "failed"
    assert repo.get(run_id)["products"] == []


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE accounts SET enabled=0 WHERE id=1",
        "UPDATE shops SET enabled=0 WHERE id=1",
        "UPDATE shops SET account_id=2 WHERE id=1",
    ],
)
def test_repository_rejects_disabled_or_wrong_owner_target(
    tmp_path, statement: str
) -> None:  # type: ignore[no-untyped-def]
    factory, repo = repository(tmp_path)
    with factory() as connection:
        if "account_id=2" in statement:
            connection.execute(
                """INSERT INTO accounts
                   (id, account_code, email_hint, user_data_dir, status, enabled, created_at)
                   VALUES (2, 'account-2', 'masked', 'profiles/account-2',
                           'authenticated', 1, '2026-07-17T00:00:00+00:00')"""
            )
        connection.execute(statement)

    with pytest.raises(SellerApiShadowConflict, match="not enabled"):
        repo.start(ScanTarget(1, 1), 100)

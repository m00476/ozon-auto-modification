"""Atomic isolated persistence for official Seller API shadow scans."""

import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime

from ozon_repair.domain.models import ScanTarget
from ozon_repair.seller_api.models import OfficialScanBatch


class SellerApiShadowConflict(RuntimeError):
    """The selected target or persistent shadow-run state is not safe."""


class SellerApiShadowRepository:
    def __init__(
        self,
        connection_factory: Callable[[], sqlite3.Connection],
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._connection_factory = connection_factory
        self._clock = clock or (lambda: datetime.now(UTC))

    def start(self, target: ScanTarget, limit: int) -> int:
        if not 1 <= limit <= 100:
            raise ValueError("Seller API shadow limit must be between 1 and 100")
        with closing(self._connection_factory()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    """SELECT accounts.enabled, shops.enabled, shops.account_id
                       FROM accounts CROSS JOIN shops
                       WHERE accounts.id=? AND shops.id=?""",
                    (target.account_id, target.shop_id),
                ).fetchone()
                if (
                    row is None
                    or not bool(row[0])
                    or not bool(row[1])
                    or int(row[2]) != target.account_id
                ):
                    raise SellerApiShadowConflict(
                        "Seller API shadow target is not enabled for this account"
                    )
                try:
                    cursor = connection.execute(
                        """INSERT INTO seller_api_shadow_runs
                           (account_id, shop_id, state, requested_limit, started_at)
                           VALUES (?, ?, 'running', ?, ?)""",
                        (
                            target.account_id,
                            target.shop_id,
                            limit,
                            self._clock().isoformat(),
                        ),
                    )
                except sqlite3.IntegrityError as error:
                    raise SellerApiShadowConflict(
                        "A Seller API shadow scan is already running for this account"
                    ) from error
                connection.commit()
                return int(cursor.lastrowid)
            except Exception:
                connection.rollback()
                raise

    def complete(
        self,
        run_id: int,
        batch: OfficialScanBatch,
        snapshot_json: str,
        snapshot_sha256: str,
    ) -> None:
        with closing(self._connection_factory()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                state = connection.execute(
                    "SELECT state FROM seller_api_shadow_runs WHERE id=?", (run_id,)
                ).fetchone()
                if state is None or state[0] != "running":
                    raise SellerApiShadowConflict(
                        "Seller API shadow run is not available for completion"
                    )
                for product in batch.products:
                    connection.execute(
                        """INSERT INTO seller_api_shadow_products
                           (run_id, product_id, offer_id, name, sku,
                            description_category_id, type_id, error_source)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            run_id,
                            product.product_id,
                            product.offer_id,
                            product.name,
                            product.sku,
                            product.description_category_id,
                            product.type_id,
                            product.error_source,
                        ),
                    )
                    for error in product.errors:
                        connection.execute(
                            """INSERT INTO seller_api_shadow_errors
                               (run_id, product_id, position, source, code, field,
                                attribute_id, message, short_description, status,
                                status_failed, moderate_status, validation_status,
                                status_name, status_description, status_tooltip)
                               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                            (
                                run_id,
                                product.product_id,
                                error.position,
                                error.source,
                                error.code,
                                error.field,
                                error.attribute_id,
                                error.message,
                                error.short_description,
                                error.status,
                                None
                                if error.status_failed is None
                                else int(error.status_failed),
                                error.moderate_status,
                                error.validation_status,
                                error.status_name,
                                error.status_description,
                                error.status_tooltip,
                            ),
                        )
                cursor = connection.execute(
                    """UPDATE seller_api_shadow_runs
                       SET state='completed', list_item_count=?, info_item_count=?,
                           explicit_error_item_count=?, status_fallback_item_count=?,
                           total_error_count=?, has_next_page=?, raw_snapshot_json=?,
                           raw_snapshot_sha256=?, completed_at=?
                       WHERE id=? AND state='running'""",
                    (
                        batch.list_item_count,
                        batch.info_item_count,
                        batch.explicit_error_item_count,
                        batch.status_fallback_item_count,
                        batch.total_error_count,
                        int(batch.has_next_page),
                        snapshot_json,
                        snapshot_sha256,
                        self._clock().isoformat(),
                        run_id,
                    ),
                )
                if cursor.rowcount != 1:
                    raise SellerApiShadowConflict(
                        "Seller API shadow run changed before completion"
                    )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def fail(self, run_id: int, error_type: str, error_message: str) -> None:
        with closing(self._connection_factory()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                cursor = connection.execute(
                    """UPDATE seller_api_shadow_runs
                       SET state='failed', completed_at=?, error_type=?, error_message=?
                       WHERE id=? AND state='running'""",
                    (self._clock().isoformat(), error_type, error_message, run_id),
                )
                if cursor.rowcount != 1:
                    raise SellerApiShadowConflict(
                        "Seller API shadow run is not available for failure recording"
                    )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def get(self, run_id: int) -> dict[str, object]:
        with closing(self._connection_factory()) as connection:
            run = connection.execute(
                """SELECT id, account_id, shop_id, state, requested_limit,
                          list_item_count, info_item_count,
                          explicit_error_item_count, status_fallback_item_count,
                          total_error_count, has_next_page, raw_snapshot_sha256,
                          started_at, completed_at, error_type, error_message
                   FROM seller_api_shadow_runs WHERE id=?""",
                (run_id,),
            ).fetchone()
            if run is None:
                raise KeyError(run_id)
            products = connection.execute(
                """SELECT product_id, offer_id, name, sku, description_category_id,
                          type_id, error_source
                   FROM seller_api_shadow_products
                   WHERE run_id=? ORDER BY rowid""",
                (run_id,),
            ).fetchall()
            errors = connection.execute(
                """SELECT errors.product_id, errors.position, errors.source,
                          errors.code, errors.field, errors.attribute_id,
                          errors.message, errors.short_description, errors.status,
                          errors.status_failed, errors.moderate_status,
                          errors.validation_status, errors.status_name,
                          errors.status_description, errors.status_tooltip
                   FROM seller_api_shadow_errors AS errors
                   JOIN seller_api_shadow_products AS products
                     ON products.run_id=errors.run_id
                    AND products.product_id=errors.product_id
                   WHERE errors.run_id=?
                   ORDER BY products.rowid, errors.position""",
                (run_id,),
            ).fetchall()
        run_data = dict(run)
        run_data["has_next_page"] = bool(run_data["has_next_page"])
        return {
            "run": run_data,
            "products": [dict(product) for product in products],
            "errors": [self._error_dict(error) for error in errors],
        }

    @staticmethod
    def _error_dict(row: sqlite3.Row) -> dict[str, object]:
        result = dict(row)
        if result["status_failed"] is not None:
            result["status_failed"] = bool(result["status_failed"])
        return result

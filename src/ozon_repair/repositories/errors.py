"""Production persistence for scanned Ozon validation-error snapshots."""

import sqlite3
from collections.abc import Callable
from contextlib import closing

from ozon_repair.domain.models import ProductError


class ProductErrorRepository:
    def __init__(self, connection_factory: Callable[[], sqlite3.Connection]) -> None:
        self._factory = connection_factory

    def upsert(self, error: ProductError) -> None:
        identity = (error.shop_id, error.item_id, error.error_code, error.attribute_id or "")
        now = error.discovered_at.isoformat()
        with closing(self._factory()) as connection, connection:
            row = connection.execute(
                "SELECT id FROM product_errors WHERE shop_id=? AND item_id=? "
                "AND error_code=? AND COALESCE(attribute_id, '')=? ORDER BY id LIMIT 1",
                identity,
            ).fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO product_errors "
                    "(shop_id,item_id,offer_id,current_name,chinese_category,error_code,"
                    "attribute_id,attribute_name,description,first_seen_at,last_seen_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        error.shop_id,
                        error.item_id,
                        error.offer_id,
                        error.current_name,
                        error.chinese_category,
                        error.error_code,
                        error.attribute_id,
                        error.attribute_name,
                        error.description,
                        now,
                        now,
                    ),
                )
            else:
                connection.execute(
                    "UPDATE product_errors SET offer_id=?, current_name=?, chinese_category=?, "
                    "attribute_name=?, description=?, last_seen_at=? WHERE id=?",
                    (
                        error.offer_id,
                        error.current_name,
                        error.chinese_category,
                        error.attribute_name,
                        error.description,
                        now,
                        row["id"],
                    ),
                )

from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from ozon_repair.db import create_connection_factory, migrate
from ozon_repair.domain.models import ProductError
from ozon_repair.repositories.errors import ProductErrorRepository


def make_error(*, description: str, attribute_id: str | None = "4180") -> ProductError:
    return ProductError(
        shop_id=1,
        item_id="item-1",
        offer_id="offer-1",
        current_name="Name",
        chinese_category="Category",
        error_code="DESCRIPTION_DECLINE",
        attribute_id=attribute_id,
        attribute_name="名称",
        description=description,
        discovered_at=datetime(2026, 7, 14, tzinfo=UTC),
    )


def test_error_repository_upserts_one_snapshot_per_error_identity(tmp_path) -> None:
    factory = create_connection_factory(tmp_path / "repair.sqlite3")
    with closing(factory()) as connection:
        migrate(connection)
        with connection:
            connection.execute(
                "INSERT INTO accounts(account_code,email_hint,user_data_dir,status,created_at) "
                "VALUES ('a','x***@example.test','p','authenticated','2026-07-14')"
            )
            connection.execute(
                "INSERT INTO shops(account_id,company_id,display_name) VALUES(1,'c','s')"
            )
    repository = ProductErrorRepository(factory)
    first = make_error(description="first")
    second = replace(
        first, description="second", discovered_at=first.discovered_at + timedelta(days=1)
    )

    repository.upsert(first)
    repository.upsert(second)

    with closing(factory()) as connection:
        rows = connection.execute(
            "SELECT description, first_seen_at, last_seen_at FROM product_errors"
        ).fetchall()
    assert len(rows) == 1
    assert rows[0]["description"] == "second"
    assert rows[0]["first_seen_at"] == first.discovered_at.isoformat()
    assert rows[0]["last_seen_at"] == second.discovered_at.isoformat()


def test_error_repository_keeps_different_attributes(tmp_path) -> None:
    factory = create_connection_factory(tmp_path / "repair.sqlite3")
    with closing(factory()) as connection:
        migrate(connection)
        with connection:
            connection.execute(
                "INSERT INTO accounts(account_code,email_hint,user_data_dir,status,created_at) "
                "VALUES ('a','x***@example.test','p','authenticated','2026-07-14')"
            )
            connection.execute(
                "INSERT INTO shops(account_id,company_id,display_name) VALUES(1,'c','s')"
            )
    repository = ProductErrorRepository(factory)
    repository.upsert(make_error(description="first", attribute_id="1"))
    repository.upsert(make_error(description="second", attribute_id="2"))

    with closing(factory()) as connection:
        assert connection.execute("SELECT count(*) FROM product_errors").fetchone()[0] == 2

import sqlite3
from pathlib import Path

from ozon_repair.db import migrate
from ozon_repair.domain.models import AccountStatus
from ozon_repair.repositories.accounts import AccountRepository


def test_account_and_shop_lifecycle_persists_only_safe_metadata(tmp_path: Path) -> None:
    database = tmp_path / "repair.sqlite3"

    def connection_factory() -> sqlite3.Connection:
        return sqlite3.connect(database)

    with connection_factory() as connection:
        migrate(connection)
    repository = AccountRepository(connection_factory)

    account = repository.create_account(
        account_code="operator-01",
        email_hint="operator***@example.test",
        user_data_dir="profiles/operator-01",
    )
    shop = repository.create_shop(account.id, "company-01", "Safe test shop")

    assert repository.get_account(account.id).status is AccountStatus.UNINITIALIZED
    assert (
        repository.set_account_status(account.id, AccountStatus.AUTHENTICATED).status
        is AccountStatus.AUTHENTICATED
    )
    assert repository.set_account_enabled(account.id, False).enabled is False
    assert repository.set_shop_enabled(shop.id, False).enabled is False
    assert repository.list_shops_for_account(account.id) == [repository.get_shop(shop.id)]

    with connection_factory() as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(accounts)")}
    assert {
        "email_password",
        "verification_code",
        "cookie",
        "access_token",
        "refresh_token",
    }.isdisjoint(columns)

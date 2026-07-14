"""Account and shop persistence boundary."""

import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime

from ozon_repair.domain.models import Account, AccountStatus, Shop


class AccountRepository:
    def __init__(self, connection_factory: Callable[[], sqlite3.Connection]) -> None:
        self._connection_factory = connection_factory

    def create_account(self, *, account_code: str, email_hint: str, user_data_dir: str) -> Account:
        created_at = datetime.now(UTC)
        with closing(self._connection_factory()) as connection, connection:
            cursor = connection.execute(
                """INSERT INTO accounts
                (account_code, email_hint, user_data_dir, status, created_at)
                VALUES (?, ?, ?, ?, ?)""",
                (
                    account_code,
                    email_hint,
                    user_data_dir,
                    AccountStatus.UNINITIALIZED,
                    created_at.isoformat(),
                ),
            )
        return Account(
            id=cursor.lastrowid,
            account_code=account_code,
            email_hint=email_hint,
            user_data_dir=user_data_dir,
            status=AccountStatus.UNINITIALIZED,
            enabled=True,
            created_at=created_at,
        )

    def get_account(self, account_id: int) -> Account:
        with closing(self._connection_factory()) as connection:
            row = connection.execute(
            "SELECT id, account_code, email_hint, user_data_dir, status, enabled, created_at "
            "FROM accounts WHERE id=?",
            (account_id,),
            ).fetchone()
        if row is None:
            raise KeyError(account_id)
        return Account(
            id=row[0],
            account_code=row[1],
            email_hint=row[2],
            user_data_dir=row[3],
            status=AccountStatus(row[4]),
            enabled=bool(row[5]),
            created_at=datetime.fromisoformat(row[6]),
        )

    def set_account_status(self, account_id: int, status: AccountStatus) -> Account:
        with closing(self._connection_factory()) as connection, connection:
            if (
                connection.execute(
                    "UPDATE accounts SET status=? WHERE id=?", (status, account_id)
                ).rowcount
                != 1
            ):
                raise KeyError(account_id)
        return self.get_account(account_id)

    def set_account_enabled(self, account_id: int, enabled: bool) -> Account:
        with closing(self._connection_factory()) as connection, connection:
            if (
                connection.execute(
                    "UPDATE accounts SET enabled=? WHERE id=?", (enabled, account_id)
                ).rowcount
                != 1
            ):
                raise KeyError(account_id)
        return self.get_account(account_id)

    def create_shop(self, account_id: int, company_id: str, display_name: str) -> Shop:
        with closing(self._connection_factory()) as connection, connection:
            cursor = connection.execute(
                "INSERT INTO shops(account_id, company_id, display_name) VALUES (?, ?, ?)",
                (account_id, company_id, display_name),
            )
        return Shop(cursor.lastrowid, account_id, company_id, display_name, True)

    def get_shop(self, shop_id: int) -> Shop:
        with closing(self._connection_factory()) as connection:
            row = connection.execute(
            "SELECT id, account_id, company_id, display_name, enabled FROM shops WHERE id=?",
            (shop_id,),
            ).fetchone()
        if row is None:
            raise KeyError(shop_id)
        return Shop(
            id=row[0],
            account_id=row[1],
            company_id=row[2],
            display_name=row[3],
            enabled=bool(row[4]),
        )

    def set_shop_enabled(self, shop_id: int, enabled: bool) -> Shop:
        with closing(self._connection_factory()) as connection, connection:
            if (
                connection.execute(
                    "UPDATE shops SET enabled=? WHERE id=?", (enabled, shop_id)
                ).rowcount
                != 1
            ):
                raise KeyError(shop_id)
        return self.get_shop(shop_id)

    def list_shops_for_account(self, account_id: int) -> list[Shop]:
        with closing(self._connection_factory()) as connection:
            rows = connection.execute(
            "SELECT id, account_id, company_id, display_name, enabled FROM shops "
            "WHERE account_id=? ORDER BY id",
            (account_id,),
            ).fetchall()
        return [
            Shop(
                id=row[0],
                account_id=row[1],
                company_id=row[2],
                display_name=row[3],
                enabled=bool(row[4]),
            )
            for row in rows
        ]

    def list_accounts(self) -> list[sqlite3.Row]:
        with closing(self._connection_factory()) as connection:
            return connection.execute(
                "SELECT id, account_code, email_hint, status FROM accounts ORDER BY id"
            ).fetchall()

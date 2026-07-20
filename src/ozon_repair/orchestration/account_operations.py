"""Immediate, account-scoped coordination for managed browser operations."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager


class AccountOperationConflict(RuntimeError):
    """The account already has an active managed-browser operation."""


class AccountOperationCoordinator:
    """Reject overlapping work for one account without serializing other accounts."""

    def __init__(self) -> None:
        self._active_accounts: set[int] = set()

    @asynccontextmanager
    async def hold(self, account_id: int) -> AsyncIterator[None]:
        if account_id in self._active_accounts:
            raise AccountOperationConflict(
                "account browser operation is already active"
            )
        self._active_accounts.add(account_id)
        try:
            yield
        finally:
            self._active_accounts.discard(account_id)

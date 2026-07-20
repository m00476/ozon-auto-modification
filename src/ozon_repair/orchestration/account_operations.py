"""Immediate, account-scoped coordination for managed browser operations."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager


class AccountOperationConflict(RuntimeError):
    """The account already has an active managed-browser operation."""


class AccountOperationLease:
    """A transferable, idempotently releasable account reservation."""

    def __init__(
        self, coordinator: "AccountOperationCoordinator", account_id: int
    ) -> None:
        self._coordinator = coordinator
        self._account_id = account_id
        self._released = False

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        self._coordinator._release(self._account_id)

    async def __aenter__(self) -> "AccountOperationLease":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        self.release()


class AccountOperationCoordinator:
    """Reject overlapping work for one account without serializing other accounts."""

    def __init__(self) -> None:
        self._active_accounts: set[int] = set()

    def acquire(self, account_id: int) -> AccountOperationLease:
        if account_id in self._active_accounts:
            raise AccountOperationConflict(
                "account browser operation is already active"
            )
        self._active_accounts.add(account_id)
        return AccountOperationLease(self, account_id)

    @asynccontextmanager
    async def hold(self, account_id: int) -> AsyncIterator[None]:
        async with self.acquire(account_id):
            yield

    def _release(self, account_id: int) -> None:
        self._active_accounts.discard(account_id)

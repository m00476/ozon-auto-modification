import asyncio

import pytest

from ozon_repair.orchestration.account_operations import (
    AccountOperationConflict,
    AccountOperationCoordinator,
)


@pytest.mark.asyncio
async def test_same_account_operation_is_rejected_without_waiting() -> None:
    coordinator = AccountOperationCoordinator()

    async with coordinator.hold(1):
        with pytest.raises(
            AccountOperationConflict,
            match="^account browser operation is already active$",
        ):
            async with coordinator.hold(1):
                raise AssertionError("conflicting operation must not start")


@pytest.mark.asyncio
async def test_different_accounts_can_operate_concurrently() -> None:
    coordinator = AccountOperationCoordinator()

    async with coordinator.hold(1):
        async with coordinator.hold(2):
            pass


@pytest.mark.asyncio
async def test_operation_is_released_after_exception() -> None:
    coordinator = AccountOperationCoordinator()

    with pytest.raises(RuntimeError, match="boom"):
        async with coordinator.hold(1):
            raise RuntimeError("boom")

    async with coordinator.hold(1):
        pass


@pytest.mark.asyncio
async def test_operation_is_released_after_cancellation() -> None:
    coordinator = AccountOperationCoordinator()
    entered = asyncio.Event()

    async def blocked_operation() -> None:
        async with coordinator.hold(1):
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(blocked_operation())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    async with coordinator.hold(1):
        pass


def test_acquire_returns_idempotent_cross_task_lease() -> None:
    coordinator = AccountOperationCoordinator()
    lease = coordinator.acquire(1)

    with pytest.raises(AccountOperationConflict):
        coordinator.acquire(1)

    lease.release()
    lease.release()
    replacement = coordinator.acquire(1)
    replacement.release()


@pytest.mark.asyncio
async def test_explicit_lease_is_an_async_context_manager() -> None:
    coordinator = AccountOperationCoordinator()

    async with coordinator.acquire(1):
        with pytest.raises(AccountOperationConflict):
            coordinator.acquire(1)

    replacement = coordinator.acquire(1)
    replacement.release()

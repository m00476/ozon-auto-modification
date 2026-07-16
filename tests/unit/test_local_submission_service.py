import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime

import pytest

from ozon_repair.domain.models import ScanTarget
from ozon_repair.repositories.submissions import SubmissionConflict
from ozon_repair.submissions.models import (
    SubmissionRun,
    SubmissionRunDetail,
    SubmissionState,
)
from ozon_repair.web.services import LocalSubmissionService

CONCURRENCY_TIMEOUT_SECONDS = 1.0


def _detail(
    state: SubmissionState = SubmissionState.AWAITING_CANARY_CONFIRMATION,
    *,
    account_id: int = 1,
    shop_id: int = 1,
) -> SubmissionRunDetail:
    now = datetime(2026, 7, 15, tzinfo=UTC)
    return SubmissionRunDetail(
        SubmissionRun(
            id=7,
            review_batch_id=1,
            account_id=account_id,
            shop_id=shop_id,
            candidate_digest="digest",
            state=state,
            total_count=1,
            canary_task_id=1,
            stop_requested=state is SubmissionState.STOPPED,
            confirmed_by=None,
            created_at=now,
            updated_at=now,
            canary_confirmed_at=None,
            completed_at=now if state is SubmissionState.STOPPED else None,
            last_error_type=None,
            last_error_message=None,
        ),
        (),
    )


@dataclass
class StoppedRepository:
    def get(self, run_id: int) -> SubmissionRunDetail:
        return _detail(SubmissionState.STOPPED)


class ForbiddenAccounts:
    def get_account(self, account_id: int) -> None:
        raise AssertionError("invalid run must stop before account access")

    def get_shop(self, shop_id: int) -> None:
        raise AssertionError("invalid run must stop before shop access")


class GatedCore:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.error = error

    async def submit_canary(
        self, target: ScanTarget, review_batch_id: int
    ) -> SubmissionRunDetail:
        self.entered.set()
        await self.release.wait()
        if self.error is not None:
            raise self.error
        return _detail(account_id=target.account_id, shop_id=target.shop_id)

    async def confirm_and_continue(
        self, run_id: int, reviewer_name: str
    ) -> SubmissionRunDetail:
        raise AssertionError("confirmation core is not expected in these tests")


class CoreFactory:
    def __init__(self, *cores: GatedCore) -> None:
        self.cores = cores
        self.targets: list[ScanTarget] = []
        self.unexpected_access = asyncio.Event()

    async def __call__(self, target: ScanTarget) -> GatedCore:
        self.targets.append(target)
        index = len(self.targets) - 1
        if index >= len(self.cores):
            self.unexpected_access.set()
            raise AssertionError("browser service was accessed unexpectedly")
        return self.cores[index]


class MutableRepository:
    def __init__(self, detail: SubmissionRunDetail) -> None:
        self.detail = detail
        self.get_calls = 0
        self.first_read = asyncio.Event()

    def get(self, run_id: int) -> SubmissionRunDetail:
        self.get_calls += 1
        self.first_read.set()
        return self.detail


def _local_service(
    factory: CoreFactory,
    repository: object | None = None,
) -> LocalSubmissionService:
    service = LocalSubmissionService(
        repository=repository or object(),  # type: ignore[arg-type]
        accounts=object(),  # type: ignore[arg-type]
    )
    service._service_for = factory  # type: ignore[method-assign]
    return service


async def _cancel_pending(
    tasks: list[asyncio.Task[SubmissionRunDetail]],
) -> None:
    for task in tasks:
        if not task.done():
            task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_invalid_confirmation_stops_before_browser_or_account_access() -> None:
    service = LocalSubmissionService(
        repository=StoppedRepository(),  # type: ignore[arg-type]
        accounts=ForbiddenAccounts(),  # type: ignore[arg-type]
    )

    with pytest.raises(SubmissionConflict, match="not awaiting"):
        await service.confirm_and_continue(7, "Reviewer")


@pytest.mark.asyncio
async def test_same_account_submissions_do_not_overlap() -> None:
    first_core = GatedCore()
    second_core = GatedCore()
    factory = CoreFactory(first_core, second_core)
    service = _local_service(factory)
    first_target = ScanTarget(1, 11)
    second_target = ScanTarget(1, 12)
    tasks: list[asyncio.Task[SubmissionRunDetail]] = []

    try:
        async with asyncio.timeout(CONCURRENCY_TIMEOUT_SECONDS):
            first = asyncio.create_task(service.submit_canary(first_target, 1))
            tasks.append(first)
            await first_core.entered.wait()

            second_started = asyncio.Event()

            async def submit_second() -> SubmissionRunDetail:
                second_started.set()
                return await service.submit_canary(second_target, 2)

            second = asyncio.create_task(submit_second())
            tasks.append(second)
            await second_started.wait()
            targets_before_release = list(factory.targets)

            first_core.release.set()
            await first
            await second_core.entered.wait()
            second_core.release.set()
            await second
            assert targets_before_release == [first_target]
            assert factory.targets == [first_target, second_target]
    finally:
        await _cancel_pending(tasks)


@pytest.mark.asyncio
async def test_different_account_submissions_can_overlap() -> None:
    first_core = GatedCore()
    second_core = GatedCore()
    factory = CoreFactory(first_core, second_core)
    service = _local_service(factory)
    tasks: list[asyncio.Task[SubmissionRunDetail]] = []

    try:
        async with asyncio.timeout(CONCURRENCY_TIMEOUT_SECONDS):
            first = asyncio.create_task(service.submit_canary(ScanTarget(1, 11), 1))
            second = asyncio.create_task(service.submit_canary(ScanTarget(2, 21), 2))
            tasks.extend((first, second))

            await first_core.entered.wait()
            await second_core.entered.wait()
            assert factory.targets == [ScanTarget(1, 11), ScanTarget(2, 21)]

            first_core.release.set()
            second_core.release.set()
            await asyncio.gather(first, second)
    finally:
        await _cancel_pending(tasks)


@pytest.mark.asyncio
async def test_submission_exception_releases_account_lock() -> None:
    first_core = GatedCore(error=RuntimeError("boom"))
    second_core = GatedCore()
    factory = CoreFactory(first_core, second_core)
    service = _local_service(factory)
    tasks: list[asyncio.Task[SubmissionRunDetail]] = []

    try:
        async with asyncio.timeout(CONCURRENCY_TIMEOUT_SECONDS):
            first = asyncio.create_task(service.submit_canary(ScanTarget(1, 11), 1))
            tasks.append(first)
            await first_core.entered.wait()

            second_started = asyncio.Event()

            async def submit_second() -> SubmissionRunDetail:
                second_started.set()
                return await service.submit_canary(ScanTarget(1, 12), 2)

            second = asyncio.create_task(submit_second())
            tasks.append(second)
            await second_started.wait()
            targets_before_release = list(factory.targets)

            first_core.release.set()
            with pytest.raises(RuntimeError, match="boom"):
                await first
            await second_core.entered.wait()
            second_core.release.set()
            await second
            assert targets_before_release == [ScanTarget(1, 11)]
    finally:
        await _cancel_pending(tasks)


@pytest.mark.asyncio
async def test_submission_cancellation_releases_account_lock() -> None:
    first_core = GatedCore()
    second_core = GatedCore()
    factory = CoreFactory(first_core, second_core)
    service = _local_service(factory)
    tasks: list[asyncio.Task[SubmissionRunDetail]] = []

    try:
        async with asyncio.timeout(CONCURRENCY_TIMEOUT_SECONDS):
            first = asyncio.create_task(service.submit_canary(ScanTarget(1, 11), 1))
            tasks.append(first)
            await first_core.entered.wait()

            second_started = asyncio.Event()

            async def submit_second() -> SubmissionRunDetail:
                second_started.set()
                return await service.submit_canary(ScanTarget(1, 12), 2)

            second = asyncio.create_task(submit_second())
            tasks.append(second)
            await second_started.wait()
            targets_before_cancel = list(factory.targets)

            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            await second_core.entered.wait()
            second_core.release.set()
            await second
            assert targets_before_cancel == [ScanTarget(1, 11)]
    finally:
        await _cancel_pending(tasks)


@pytest.mark.asyncio
async def test_queued_confirmation_reloads_state_before_browser_access() -> None:
    repository = MutableRepository(_detail())
    canary_core = GatedCore()
    factory = CoreFactory(canary_core)
    service = _local_service(factory, repository)
    tasks: list[asyncio.Task[SubmissionRunDetail]] = []

    try:
        async with asyncio.timeout(CONCURRENCY_TIMEOUT_SECONDS):
            canary = asyncio.create_task(
                service.submit_canary(ScanTarget(1, 11), 1)
            )
            tasks.append(canary)
            await canary_core.entered.wait()
            confirmation = asyncio.create_task(
                service.confirm_and_continue(7, "Reviewer")
            )
            tasks.append(confirmation)
            await repository.first_read.wait()
            repository.detail = _detail(SubmissionState.STOPPED)

            canary_core.release.set()
            await canary
            with pytest.raises(SubmissionConflict, match="not awaiting"):
                await confirmation

            assert repository.get_calls == 2
            assert factory.targets == [ScanTarget(1, 11)]
            assert not factory.unexpected_access.is_set()
    finally:
        await _cancel_pending(tasks)

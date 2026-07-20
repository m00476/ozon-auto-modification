import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from ozon_repair.domain.models import ScanTarget
from ozon_repair.orchestration.scheduler import (
    RunConflict,
    RunScheduler,
    should_offer_makeup_run,
)


def test_offers_makeup_when_today_schedule_was_missed() -> None:
    now = datetime(2026, 7, 14, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    assert should_offer_makeup_run(now=now, schedule_time="08:00", last_success_date="2026-07-13")


@pytest.mark.asyncio
async def test_same_account_manual_run_is_rejected_without_queueing() -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    calls: list[ScanTarget | None] = []

    async def runner(mode: str, target: ScanTarget | None) -> dict[str, object]:
        calls.append(target)
        entered.set()
        await release.wait()
        return {"state": "completed"}

    scheduler = RunScheduler(runner=runner, timezone="Asia/Shanghai")
    first = asyncio.create_task(scheduler.run_manual(ScanTarget(1, 1)))
    await entered.wait()

    with pytest.raises(RunConflict, match="^scan operation is already active$"):
        await scheduler.run_manual(ScanTarget(1, 2))

    assert calls == [ScanTarget(1, 1)]
    release.set()
    await first


@pytest.mark.asyncio
async def test_different_account_manual_runs_execute_concurrently() -> None:
    both_entered = asyncio.Event()
    release = asyncio.Event()
    active_accounts: set[int] = set()

    async def runner(_: str, target: ScanTarget | None) -> dict[str, object]:
        assert target is not None
        active_accounts.add(target.account_id)
        if active_accounts == {1, 2}:
            both_entered.set()
        await release.wait()
        return {"state": "completed"}

    scheduler = RunScheduler(runner=runner, timezone="Asia/Shanghai")
    first = asyncio.create_task(scheduler.run_manual(ScanTarget(1, 1)))
    second = asyncio.create_task(scheduler.run_manual(ScanTarget(2, 2)))
    await asyncio.wait_for(both_entered.wait(), timeout=0.5)

    release.set()
    await asyncio.gather(first, second)


@pytest.mark.asyncio
@pytest.mark.parametrize("scheduled_first", [True, False])
async def test_scheduled_and_manual_runs_reject_each_other(
    scheduled_first: bool,
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    async def runner(_: str, __: ScanTarget | None) -> dict[str, object]:
        entered.set()
        await release.wait()
        return {"state": "completed"}

    scheduler = RunScheduler(runner=runner, timezone="Asia/Shanghai")
    first = asyncio.create_task(
        scheduler.run_scheduled()
        if scheduled_first
        else scheduler.run_manual(ScanTarget(1, 1))
    )
    await entered.wait()

    with pytest.raises(RunConflict):
        if scheduled_first:
            await scheduler.run_manual(ScanTarget(2, 2))
        else:
            await scheduler.run_scheduled()

    release.set()
    await first


@pytest.mark.asyncio
async def test_repeated_scheduled_run_is_rejected() -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    async def runner(_: str, __: ScanTarget | None) -> dict[str, object]:
        entered.set()
        await release.wait()
        return {"state": "completed"}

    scheduler = RunScheduler(runner=runner, timezone="Asia/Shanghai")
    first = asyncio.create_task(scheduler.run_scheduled())
    await entered.wait()

    with pytest.raises(RunConflict):
        await scheduler.run_scheduled()

    release.set()
    await first


@pytest.mark.asyncio
async def test_cancel_active_stops_runner_before_later_work() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    reached_later_work = False

    async def runner(_: str, __: ScanTarget | None) -> dict[str, object]:
        nonlocal reached_later_work
        started.set()
        await release.wait()
        reached_later_work = True
        return {"state": "completed"}

    scheduler = RunScheduler(runner=runner, timezone="Asia/Shanghai")
    task = asyncio.create_task(scheduler.run_scheduled())
    await started.wait()

    assert await scheduler.cancel_active() is True
    assert task.cancelled()
    assert reached_later_work is False
    assert await scheduler.cancel_active() is False


@pytest.mark.asyncio
async def test_cancel_active_stops_all_other_active_runs() -> None:
    entered = asyncio.Event()
    entered_count = 0

    async def runner(_: str, __: ScanTarget | None) -> dict[str, object]:
        nonlocal entered_count
        entered_count += 1
        if entered_count == 2:
            entered.set()
        await asyncio.Event().wait()
        return {"state": "unreachable"}

    scheduler = RunScheduler(runner=runner, timezone="Asia/Shanghai")
    first = asyncio.create_task(scheduler.run_manual(ScanTarget(1, 1)))
    second = asyncio.create_task(scheduler.run_manual(ScanTarget(2, 2)))
    await entered.wait()

    assert await scheduler.cancel_active() is True
    assert first.cancelled()
    assert second.cancelled()


def test_registers_one_daily_job() -> None:
    async def runner(_: str, __: ScanTarget | None) -> dict[str, object]:
        return {"state": "completed"}

    scheduler = RunScheduler(runner=runner, timezone="Asia/Shanghai")
    scheduler.schedule_daily("08:30")

    jobs = scheduler.jobs
    assert len(jobs) == 1
    assert jobs[0].trigger.fields[5].expressions[0].first == 8
    scheduler.shutdown()

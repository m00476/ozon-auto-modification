import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from ozon_repair.orchestration.scheduler import RunScheduler, should_offer_makeup_run


def test_offers_makeup_when_today_schedule_was_missed() -> None:
    now = datetime(2026, 7, 14, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    assert should_offer_makeup_run(now=now, schedule_time="08:00", last_success_date="2026-07-13")


@pytest.mark.asyncio
async def test_manual_and_scheduled_runs_share_one_lock() -> None:
    calls: list[str] = []
    active = 0
    maximum = 0

    async def runner(mode: str) -> None:
        nonlocal active, maximum
        active += 1
        maximum = max(maximum, active)
        calls.append(mode)
        await asyncio.sleep(0)
        active -= 1

    scheduler = RunScheduler(runner=runner, timezone="Asia/Shanghai")
    await asyncio.gather(scheduler.run_manual(), scheduler.run_scheduled())

    assert calls == ["manual", "scheduled"]
    assert maximum == 1


@pytest.mark.asyncio
async def test_cancel_active_stops_runner_before_later_work() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    reached_later_work = False

    async def runner(_: str) -> None:
        nonlocal reached_later_work
        started.set()
        await release.wait()
        reached_later_work = True

    scheduler = RunScheduler(runner=runner, timezone="Asia/Shanghai")
    task = asyncio.create_task(scheduler.run_scheduled())
    await started.wait()

    assert await scheduler.cancel_active() is True
    assert task.cancelled()
    assert reached_later_work is False
    assert await scheduler.cancel_active() is False


def test_registers_one_daily_job() -> None:
    async def runner(_: str) -> None:
        return None

    scheduler = RunScheduler(runner=runner, timezone="Asia/Shanghai")
    scheduler.schedule_daily("08:30")

    jobs = scheduler.jobs
    assert len(jobs) == 1
    assert jobs[0].trigger.fields[5].expressions[0].first == 8

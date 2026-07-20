"""Daily scan-only scheduling with immediate run-conflict rejection."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from ozon_repair.domain.models import ScanTarget

Runner = Callable[[str, ScanTarget | None], Awaitable[object]]


class RunConflict(RuntimeError):
    """A conflicting scan is already active."""


def should_offer_makeup_run(
    *, now: datetime, schedule_time: str, last_success_date: str | None
) -> bool:
    hour, minute = (int(part) for part in schedule_time.split(":", maxsplit=1))
    scheduled = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return now >= scheduled and last_success_date != now.date().isoformat()


class RunScheduler:
    def __init__(self, *, runner: Runner, timezone: str) -> None:
        self._runner = runner
        self._active_tasks: dict[asyncio.Task[object], int | None] = {}
        self._scheduler = AsyncIOScheduler(timezone=ZoneInfo(timezone))

    async def run_manual(self, target: ScanTarget) -> object:
        return await self._run("manual", target)

    async def run_scheduled(self) -> None:
        await self._run("scheduled", None)

    def schedule_daily(self, schedule_time: str) -> None:
        hour, minute = (int(part) for part in schedule_time.split(":", maxsplit=1))
        self._scheduler.add_job(
            self.run_scheduled,
            trigger="cron",
            hour=hour,
            minute=minute,
            id="daily-scan-only",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )

    def start(self) -> None:
        if not self._scheduler.running:
            self._scheduler.start()

    def shutdown(self) -> None:
        if self._scheduler.running:
            self._scheduler.shutdown(wait=False)

    async def cancel_active(self) -> bool:
        current = asyncio.current_task()
        tasks = tuple(
            task
            for task in self._active_tasks
            if task is not current and not task.done()
        )
        if not tasks:
            return False
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        return True

    @property
    def jobs(self):  # type: ignore[no-untyped-def]
        return self._scheduler.get_jobs()

    async def _run(self, mode: str, target: ScanTarget | None) -> object:
        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("scan task is unavailable")
        account_id = target.account_id if target is not None else None
        active_accounts = self._active_tasks.values()
        conflict = (
            bool(self._active_tasks)
            if account_id is None
            else None in active_accounts or account_id in active_accounts
        )
        if task in self._active_tasks or conflict:
            raise RunConflict("scan operation is already active")
        self._active_tasks[task] = account_id
        try:
            return await self._runner(mode, target)
        finally:
            self._active_tasks.pop(task, None)

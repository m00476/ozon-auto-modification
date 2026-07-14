"""Daily scan-only scheduling with one shared run lock."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from ozon_repair.domain.models import ScanTarget

Runner = Callable[[str, ScanTarget | None], Awaitable[object]]


def should_offer_makeup_run(
    *, now: datetime, schedule_time: str, last_success_date: str | None
) -> bool:
    hour, minute = (int(part) for part in schedule_time.split(":", maxsplit=1))
    scheduled = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return now >= scheduled and last_success_date != now.date().isoformat()


class RunScheduler:
    def __init__(self, *, runner: Runner, timezone: str) -> None:
        self._runner = runner
        self._lock = asyncio.Lock()
        self._active_task: asyncio.Task[None] | None = None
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
        task = self._active_task
        if task is None or task.done() or task is asyncio.current_task():
            return False
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return True

    @property
    def jobs(self):  # type: ignore[no-untyped-def]
        return self._scheduler.get_jobs()

    async def _run(self, mode: str, target: ScanTarget | None) -> object:
        async with self._lock:
            task = asyncio.current_task()
            self._active_task = task
            try:
                return await self._runner(mode, target)
            finally:
                if self._active_task is task:
                    self._active_task = None

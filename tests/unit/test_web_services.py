from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from ozon_repair.db import create_connection_factory, migrate
from ozon_repair.repositories.accounts import AccountRepository
from ozon_repair.web.services import (
    FormalModeDisabled,
    LocalLoginService,
    LocalQueryService,
    LocalScanControlService,
)


def test_makeup_is_needed_after_today_schedule_when_only_yesterday_succeeded(tmp_path) -> None:
    factory = create_connection_factory(tmp_path / "repair.sqlite3")
    with factory() as connection:
        migrate(connection)
        with connection:
            connection.execute(
                "INSERT INTO runs(mode, started_at, ended_at, result) VALUES (?, ?, ?, ?)",
                (
                    "scheduled",
                    "2026-07-13T00:01:00+00:00",
                    "2026-07-13T00:01:00+00:00",
                    "succeeded",
                ),
            )
    service = LocalQueryService(
        factory,
        schedule_time="08:00",
        clock=lambda: datetime(2026, 7, 14, 10, tzinfo=ZoneInfo("Asia/Shanghai")),
    )

    assert service.makeup()["needed"] is True


def test_makeup_uses_shanghai_date_for_utc_cross_day_success(tmp_path) -> None:
    factory = create_connection_factory(tmp_path / "repair.sqlite3")
    with factory() as connection:
        migrate(connection)
        with connection:
            connection.execute(
                "INSERT INTO runs(mode, started_at, ended_at, result) VALUES (?, ?, ?, ?)",
                (
                    "scheduled",
                    "2026-07-13T16:30:00+00:00",
                    "2026-07-13T16:30:00+00:00",
                    "succeeded",
                ),
            )
    service = LocalQueryService(
        factory,
        schedule_time="00:00",
        clock=lambda: datetime(2026, 7, 14, 8, tzinfo=ZoneInfo("Asia/Shanghai")),
    )

    assert service.makeup()["needed"] is False


class FakePage:
    def __init__(self) -> None:
        self.url = ""
        self.visited: list[str] = []
        self.authenticated = False

    async def goto(self, url: str) -> None:
        self.url = url
        self.visited.append(url)

    async def has_visible_text(self, text: str) -> bool:
        return self.authenticated and text == "商品列表"


class FakeContext:
    def __init__(self) -> None:
        self.pages: list[FakePage] = []

    async def new_page(self) -> FakePage:
        page = FakePage()
        self.pages.append(page)
        return page


class FakeBrowserSessionManager:
    def __init__(self) -> None:
        self.account_ids: list[int] = []
        self.context = FakeContext()

    async def get_or_activate(self, *, account_id: int) -> FakeContext:
        if account_id not in self.account_ids:
            self.account_ids.append(account_id)
        return self.context


@pytest.mark.asyncio
async def test_login_service_uses_fake_browser_session_for_existing_account(tmp_path) -> None:
    factory = create_connection_factory(tmp_path / "repair.sqlite3")
    with factory() as connection:
        migrate(connection)
    repository = AccountRepository(factory)
    account = repository.create_account(
        account_code="operator", email_hint="a@example.test", user_data_dir="p"
    )
    sessions = FakeBrowserSessionManager()

    result = await LocalLoginService(repository, sessions).initialize(account.id)  # type: ignore[arg-type]

    assert result["status"] == "unknown"
    assert sessions.account_ids == [account.id]
    assert sessions.context.pages[0].visited

    sessions.context.pages[0].authenticated = True
    result = await LocalLoginService(repository, sessions).reverify(account.id)  # type: ignore[arg-type]

    assert result["status"] == "authenticated"
    assert sessions.account_ids == [account.id]


@pytest.mark.asyncio
async def test_formal_service_refuses_without_repair_or_submit_calls() -> None:
    service = LocalScanControlService()

    with pytest.raises(FormalModeDisabled):
        await service.formal()

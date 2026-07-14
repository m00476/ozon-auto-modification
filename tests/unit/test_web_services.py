from datetime import datetime
from zoneinfo import ZoneInfo

from ozon_repair.db import create_connection_factory, migrate
from ozon_repair.web.services import LocalQueryService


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

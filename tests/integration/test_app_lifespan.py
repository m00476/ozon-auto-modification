from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

import ozon_repair.main as main_module
from ozon_repair.config import AppSettings


def test_production_lifespan_wires_and_closes_native_chrome_sessions(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    chromium = object()
    created: dict[str, Any] = {}

    class FakePlaywright:
        def __init__(self) -> None:
            self.chromium = chromium
            self.stopped = False

        async def stop(self) -> None:
            self.stopped = True

    playwright = FakePlaywright()

    class FakePlaywrightStarter:
        async def start(self) -> FakePlaywright:
            return playwright

    class FakeLauncher:
        def __init__(self) -> None:
            created["launcher"] = self

    class FakeSessions:
        def __init__(self, **kwargs: Any) -> None:
            created["sessions"] = self
            created["session_kwargs"] = kwargs
            self.closed = False

        async def close_all(self) -> None:
            self.closed = True

    monkeypatch.setattr(main_module, "async_playwright", FakePlaywrightStarter)
    monkeypatch.setattr(main_module, "NativeChromeLauncher", FakeLauncher)
    monkeypatch.setattr(main_module, "BrowserSessionManager", FakeSessions)

    settings = AppSettings(data_dir=tmp_path)
    with TestClient(main_module.create_app(settings)) as client:
        assert client.get("/").status_code == 200

    assert created["session_kwargs"] == {
        "chromium": chromium,
        "profiles_dir": tmp_path / "profiles",
        "launcher": created["launcher"],
    }
    assert created["sessions"].closed is True
    assert playwright.stopped is True

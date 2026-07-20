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
            assert created["discovery_recovered"] is True
            return playwright

    class FakeLauncher:
        def __init__(self) -> None:
            created["launcher"] = self

    class FakeSessions:
        def __init__(self, **kwargs: Any) -> None:
            created["sessions"] = self
            created["session_kwargs"] = kwargs
            self.closed = False
            self.close_calls = 0

        async def close_all(self) -> None:
            self.closed = True
            self.close_calls += 1

    class FakeDiscovery:
        def __init__(self, **kwargs: Any) -> None:
            created["discovery"] = self
            self.sessions = kwargs.get("sessions")
            self.coordinator = kwargs.get("coordinator")

        def recover_interrupted(self) -> int:
            created["discovery_recovered"] = True
            return 1

        async def close(self) -> None:
            assert created["sessions"].closed is False
            created["discovery_closed"] = True

    monkeypatch.setattr(main_module, "async_playwright", FakePlaywrightStarter)
    monkeypatch.setattr(main_module, "NativeChromeLauncher", FakeLauncher)
    monkeypatch.setattr(main_module, "BrowserSessionManager", FakeSessions)
    monkeypatch.setattr(main_module, "ErrorContractDiscoveryService", FakeDiscovery)

    real_builder = main_module.build_production_dependencies

    def capture_dependencies(settings: AppSettings):
        dependencies = real_builder(settings)
        created["dependencies"] = dependencies
        return dependencies

    monkeypatch.setattr(
        main_module, "build_production_dependencies", capture_dependencies
    )

    settings = AppSettings(data_dir=tmp_path, submission_enabled=True)
    with TestClient(main_module.create_app(settings)) as client:
        assert created["discovery_recovered"] is True
        assert client.get("/").status_code == 200

    assert created["session_kwargs"] == {
        "chromium": chromium,
        "profiles_dir": tmp_path / "profiles",
        "launcher": created["launcher"],
    }
    assert created["sessions"].closed is True
    assert created["discovery_closed"] is True
    assert created["sessions"].close_calls == 1
    assert created["dependencies"].login.sessions is created["sessions"]
    assert created["dependencies"].control.sessions is created["sessions"]
    assert created["dependencies"].submissions.sessions is created["sessions"]
    assert created["discovery"].sessions is created["sessions"]
    coordinator = created["dependencies"].login.coordinator
    assert created["dependencies"].control.coordinator is coordinator
    assert created["dependencies"].submissions.coordinator is coordinator
    assert created["discovery"].coordinator is coordinator
    assert playwright.stopped is True


def test_injected_discovery_is_not_recovered_as_production_startup(
    tmp_path: Path,
) -> None:
    class InjectedDiscovery:
        def __init__(self) -> None:
            self.recover_calls = 0
            self.close_calls = 0

        def recover_interrupted(self) -> int:
            self.recover_calls += 1
            return 0

        async def close(self) -> None:
            self.close_calls += 1

    discovery = InjectedDiscovery()
    app = main_module.create_app(
        AppSettings(data_dir=tmp_path),
        main_module.AppDependencies(error_contract_discovery=discovery),
    )

    with TestClient(app) as client:
        assert client.get("/").status_code == 200

    assert discovery.recover_calls == 0
    assert discovery.close_calls == 1

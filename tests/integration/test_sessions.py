from pathlib import Path

import pytest

from ozon_repair.browser.sessions import (
    BrowserSessionError,
    BrowserSessionManager,
    DuplicateSessionError,
)


class FakeContext:
    pass


class FakeBrowser:
    def __init__(
        self,
        contexts: list[FakeContext] | None = None,
        *,
        close_error: Exception | None = None,
    ) -> None:
        self.contexts = [FakeContext()] if contexts is None else contexts
        self.close_error = close_error
        self.closed = False

    async def close(self) -> None:
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


class FakeLaunchedChrome:
    def __init__(
        self,
        endpoint_url: str = "http://127.0.0.1:43127",
        *,
        close_error: Exception | None = None,
    ) -> None:
        self.endpoint_url = endpoint_url
        self.close_error = close_error
        self.closed = False

    async def close(self) -> None:
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


class FakeLauncher:
    def __init__(self) -> None:
        self.profile_dirs: list[Path] = []
        self.launches: list[FakeLaunchedChrome] = []

    async def launch(self, *, profile_dir: Path, start_url: str) -> FakeLaunchedChrome:
        assert start_url == "https://seller.ozon.ru/"
        self.profile_dirs.append(profile_dir)
        launched = FakeLaunchedChrome()
        self.launches.append(launched)
        return launched


class FakeChromium:
    def __init__(
        self,
        *,
        browser: FakeBrowser | None = None,
        error: Exception | None = None,
    ) -> None:
        self.browser = browser or FakeBrowser()
        self.error = error
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def connect_over_cdp(self, endpoint_url: str, **kwargs: object) -> FakeBrowser:
        self.calls.append((endpoint_url, kwargs))
        if self.error is not None:
            raise self.error
        return self.browser


@pytest.mark.asyncio
async def test_manager_reuses_account_profile_and_refuses_duplicate_activation(
    tmp_path: Path,
) -> None:
    launcher = FakeLauncher()
    chromium = FakeChromium()
    manager = BrowserSessionManager(
        chromium=chromium,
        profiles_dir=tmp_path / "profiles",
        launcher=launcher,
    )

    first = await manager.activate(account_id=42)
    profile_dir = manager.user_data_dir(42)

    assert first is chromium.browser.contexts[0]
    assert launcher.profile_dirs == [profile_dir]
    assert chromium.calls == [("http://127.0.0.1:43127", {"timeout": 30_000})]
    assert not hasattr(chromium, "launch_persistent_context")
    with pytest.raises(DuplicateSessionError):
        await manager.activate(account_id=42)

    await manager.close(account_id=42)

    assert chromium.browser.closed is True
    assert launcher.launches[0].closed is True
    chromium.browser = FakeBrowser()
    await manager.activate(account_id=42)
    assert launcher.profile_dirs == [profile_dir, profile_dir]


@pytest.mark.asyncio
async def test_manager_cleans_native_chrome_after_cdp_connection_failure(
    tmp_path: Path,
) -> None:
    launcher = FakeLauncher()
    chromium = FakeChromium(error=RuntimeError("CDP failed"))
    manager = BrowserSessionManager(
        chromium=chromium,
        profiles_dir=tmp_path / "profiles",
        launcher=launcher,
    )

    with pytest.raises(RuntimeError, match="CDP failed"):
        await manager.activate(account_id=42)

    assert launcher.launches[0].closed is True
    assert manager.get_context(account_id=42) is None


@pytest.mark.asyncio
async def test_manager_rejects_missing_default_context_and_cleans_process(
    tmp_path: Path,
) -> None:
    launcher = FakeLauncher()
    browser = FakeBrowser(contexts=[])
    manager = BrowserSessionManager(
        chromium=FakeChromium(browser=browser),
        profiles_dir=tmp_path / "profiles",
        launcher=launcher,
    )

    with pytest.raises(BrowserSessionError, match="default browser context"):
        await manager.activate(account_id=42)

    assert launcher.launches[0].closed is True
    assert manager.get_context(account_id=42) is None


@pytest.mark.asyncio
async def test_manager_clears_all_caches_when_browser_and_process_close_fail(
    tmp_path: Path,
) -> None:
    launcher = FakeLauncher()
    browser = FakeBrowser(close_error=RuntimeError("browser close failed"))
    manager = BrowserSessionManager(
        chromium=FakeChromium(browser=browser),
        profiles_dir=tmp_path / "profiles",
        launcher=launcher,
    )
    await manager.activate(account_id=42)
    launcher.launches[0].close_error = RuntimeError("process close failed")

    with pytest.raises(RuntimeError, match="process close failed"):
        await manager.close(account_id=42)

    assert browser.closed is True
    assert launcher.launches[0].closed is True
    assert manager.get_context(account_id=42) is None
    assert manager._contexts == {}
    assert manager._browsers == {}
    assert manager._launched == {}
    assert manager._closing == set()

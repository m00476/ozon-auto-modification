from pathlib import Path
from typing import Any

import pytest

from ozon_repair.browser.native_chrome import NativeChromeLauncher, NativeChromeLaunchError

SELLER_URL = "https://seller.ozon.ru/"


class FakeProcess:
    def __init__(self) -> None:
        self.returncode: int | None = None
        self.terminated = False
        self.killed = False

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.killed = True

    async def wait(self) -> int:
        self.returncode = -1
        return self.returncode


@pytest.mark.asyncio
async def test_launcher_uses_minimal_arguments_and_discovers_loopback_endpoint(
    tmp_path: Path,
) -> None:
    chrome_path = tmp_path / "chrome.exe"
    chrome_path.write_bytes(b"")
    profile = tmp_path / "profiles" / "account-1"
    profile.mkdir(parents=True)
    port_file = profile / "DevToolsActivePort"
    port_file.write_text("9999\n/stale", encoding="utf-8")
    process = FakeProcess()
    captured_args: tuple[str, ...] = ()
    captured_kwargs: dict[str, Any] = {}

    async def process_factory(*args: str, **kwargs: Any) -> FakeProcess:
        nonlocal captured_args, captured_kwargs
        assert not port_file.exists()
        captured_args = args
        captured_kwargs = kwargs
        return process

    async def expose_endpoint(_: float) -> None:
        port_file.write_text("43127\n/devtools/browser/test-id\n", encoding="utf-8")

    launcher = NativeChromeLauncher(
        chrome_path=chrome_path,
        process_factory=process_factory,
        sleep=expose_endpoint,
    )

    launched = await launcher.launch(profile_dir=profile, start_url=SELLER_URL)

    assert launched.process is process
    assert launched.endpoint_url == "http://127.0.0.1:43127"
    assert captured_args == (
        str(chrome_path),
        f"--user-data-dir={profile}",
        "--remote-debugging-address=127.0.0.1",
        "--remote-debugging-port=0",
        SELLER_URL,
    )
    assert set(captured_kwargs) == {"stdin", "stdout", "stderr"}


@pytest.mark.asyncio
async def test_launcher_rejects_missing_chrome(tmp_path: Path) -> None:
    launcher = NativeChromeLauncher(chrome_path=tmp_path / "missing.exe")

    with pytest.raises(NativeChromeLaunchError, match="Chrome executable was not found"):
        await launcher.launch(profile_dir=tmp_path / "profile", start_url=SELLER_URL)


@pytest.mark.asyncio
async def test_launcher_timeout_closes_started_process(tmp_path: Path) -> None:
    chrome_path = tmp_path / "chrome.exe"
    chrome_path.write_bytes(b"")
    process = FakeProcess()

    async def process_factory(*_: str, **__: Any) -> FakeProcess:
        return process

    launcher = NativeChromeLauncher(
        chrome_path=chrome_path,
        timeout_seconds=0,
        process_factory=process_factory,
    )

    with pytest.raises(
        NativeChromeLaunchError, match="Chrome debugging endpoint was not ready"
    ):
        await launcher.launch(profile_dir=tmp_path / "profile", start_url=SELLER_URL)

    assert process.terminated is True
    assert process.killed is False


@pytest.mark.asyncio
async def test_launcher_rejects_invalid_debugging_port_and_closes_process(
    tmp_path: Path,
) -> None:
    chrome_path = tmp_path / "chrome.exe"
    chrome_path.write_bytes(b"")
    profile = tmp_path / "profile"
    process = FakeProcess()

    async def process_factory(*_: str, **__: Any) -> FakeProcess:
        return process

    async def expose_invalid_endpoint(_: float) -> None:
        (profile / "DevToolsActivePort").write_text("invalid\n", encoding="utf-8")

    launcher = NativeChromeLauncher(
        chrome_path=chrome_path,
        process_factory=process_factory,
        sleep=expose_invalid_endpoint,
    )

    with pytest.raises(
        NativeChromeLaunchError, match="Chrome debugging endpoint was invalid"
    ):
        await launcher.launch(profile_dir=profile, start_url=SELLER_URL)

    assert process.terminated is True

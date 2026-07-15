"""Launch a normal local Chrome and expose only its loopback CDP endpoint."""

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class LaunchedChrome:
    """A native Chrome process started by this application."""

    process: Any
    endpoint_url: str

    async def close(self, timeout_seconds: float = 5.0) -> None:
        if self.process.returncode is not None:
            return
        self.process.terminate()
        try:
            await asyncio.wait_for(self.process.wait(), timeout_seconds)
        except TimeoutError:
            self.process.kill()
            await self.process.wait()


class NativeChromeLaunchError(RuntimeError):
    """Raised when native Chrome cannot expose a safe local CDP endpoint."""


class NativeChromeLauncher:
    """Start installed Chrome with a dedicated profile and loopback-only CDP."""

    def __init__(
        self,
        *,
        chrome_path: Path = Path(
            r"C:\Program Files\Google\Chrome\Application\chrome.exe"
        ),
        timeout_seconds: float = 30.0,
        poll_seconds: float = 0.1,
        process_factory: Any = asyncio.create_subprocess_exec,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._chrome_path = chrome_path
        self._timeout_seconds = timeout_seconds
        self._poll_seconds = poll_seconds
        self._process_factory = process_factory
        self._sleep = sleep

    async def launch(self, *, profile_dir: Path, start_url: str) -> LaunchedChrome:
        if not self._chrome_path.is_file():
            raise NativeChromeLaunchError("Chrome executable was not found")
        profile_dir.mkdir(parents=True, exist_ok=True)
        port_file = profile_dir / "DevToolsActivePort"
        port_file.unlink(missing_ok=True)
        process = await self._process_factory(
            str(self._chrome_path),
            f"--user-data-dir={profile_dir}",
            "--remote-debugging-address=127.0.0.1",
            "--remote-debugging-port=0",
            start_url,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        launched = LaunchedChrome(process=process, endpoint_url="")
        deadline = time.monotonic() + self._timeout_seconds
        while time.monotonic() < deadline:
            if process.returncode is not None:
                await launched.close()
                raise NativeChromeLaunchError("Chrome exited before debugging was ready")
            if port_file.is_file():
                try:
                    port = int(port_file.read_text(encoding="utf-8").splitlines()[0])
                    if not 1 <= port <= 65535:
                        raise ValueError
                except (IndexError, ValueError) as exc:
                    await launched.close()
                    raise NativeChromeLaunchError(
                        "Chrome debugging endpoint was invalid"
                    ) from exc
                launched.endpoint_url = f"http://127.0.0.1:{port}"
                return launched
            await self._sleep(self._poll_seconds)
        await launched.close()
        raise NativeChromeLaunchError("Chrome debugging endpoint was not ready")

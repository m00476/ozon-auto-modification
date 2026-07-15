"""Persistent Chrome contexts isolated by local account ID."""

from contextlib import suppress
from pathlib import Path
from typing import Any

from ozon_repair.browser.native_chrome import LaunchedChrome, NativeChromeLauncher

SELLER_ROOT = "https://seller.ozon.ru/"


class BrowserSessionError(RuntimeError):
    """Raised when a native Chrome session cannot expose a usable context."""


class DuplicateSessionError(RuntimeError):
    """Raised when an account already has a live managed browser context."""


class BrowserSessionManager:
    """Create at most one visible persistent Chrome context for each account."""

    def __init__(
        self,
        *,
        chromium: Any,
        profiles_dir: Path,
        launcher: NativeChromeLauncher,
        timeout_ms: int = 30_000,
    ) -> None:
        self._chromium = chromium
        self._profiles_dir = profiles_dir
        self._launcher = launcher
        self._timeout_ms = timeout_ms
        self._contexts: dict[int, Any] = {}
        self._browsers: dict[int, Any] = {}
        self._launched: dict[int, LaunchedChrome] = {}
        self._activating: set[int] = set()
        self._closing: set[int] = set()

    def user_data_dir(self, account_id: int) -> Path:
        if account_id < 1:
            raise ValueError("account_id must be positive")
        return self._profiles_dir / f"account-{account_id}"

    def get_context(self, *, account_id: int) -> Any | None:
        return self._contexts.get(account_id)

    async def get_or_activate(self, *, account_id: int) -> Any:
        return self.get_context(account_id=account_id) or await self.activate(account_id=account_id)

    async def activate(self, *, account_id: int) -> Any:
        is_active = account_id in self._contexts or account_id in self._activating
        if is_active or account_id in self._closing:
            raise DuplicateSessionError(
                f"account {account_id} already has an active browser session"
            )

        profile_dir = self.user_data_dir(account_id)
        profile_dir.mkdir(parents=True, exist_ok=True)
        self._activating.add(account_id)
        launched = None
        browser = None
        try:
            launched = await self._launcher.launch(
                profile_dir=profile_dir,
                start_url=SELLER_ROOT,
            )
            browser = await self._chromium.connect_over_cdp(
                launched.endpoint_url,
                timeout=self._timeout_ms,
            )
            if not browser.contexts:
                raise BrowserSessionError(
                    "Chrome did not expose a default browser context"
                )
            context = browser.contexts[0]
        except Exception:
            if browser is not None:
                with suppress(Exception):
                    await browser.close()
            if launched is not None:
                with suppress(Exception):
                    await launched.close()
            raise
        else:
            self._contexts[account_id] = context
            self._browsers[account_id] = browser
            self._launched[account_id] = launched
            return context
        finally:
            self._activating.discard(account_id)

    async def close(self, *, account_id: int) -> None:
        context = self._contexts.get(account_id)
        if context is None:
            return
        self._closing.add(account_id)
        browser = self._browsers.get(account_id)
        launched = self._launched.get(account_id)
        try:
            if browser is not None:
                try:
                    await browser.close()
                finally:
                    if launched is not None:
                        await launched.close()
            elif launched is not None:
                await launched.close()
        finally:
            self._contexts.pop(account_id, None)
            self._browsers.pop(account_id, None)
            self._launched.pop(account_id, None)
            self._closing.discard(account_id)

    async def close_all(self) -> None:
        """Close every local browser context during application shutdown."""
        for account_id in list(self._contexts):
            await self.close(account_id=account_id)

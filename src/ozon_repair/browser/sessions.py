"""Persistent Chrome contexts isolated by local account ID."""

from pathlib import Path
from typing import Any


class DuplicateSessionError(RuntimeError):
    """Raised when an account already has a live managed browser context."""


class BrowserSessionManager:
    """Create at most one visible persistent Chrome context for each account."""

    def __init__(
        self,
        *,
        chromium: Any,
        profiles_dir: Path,
        timeout_ms: int = 30_000,
    ) -> None:
        self._chromium = chromium
        self._profiles_dir = profiles_dir
        self._timeout_ms = timeout_ms
        self._contexts: dict[int, Any] = {}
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
        try:
            context = await self._chromium.launch_persistent_context(
                str(profile_dir),
                channel="chrome",
                headless=False,
                timeout=self._timeout_ms,
            )
        except Exception:
            raise
        else:
            self._contexts[account_id] = context
            return context
        finally:
            self._activating.discard(account_id)

    async def close(self, *, account_id: int) -> None:
        context = self._contexts.get(account_id)
        if context is None:
            return
        self._closing.add(account_id)
        try:
            await context.close()
        finally:
            self._contexts.pop(account_id, None)
            self._closing.discard(account_id)

    async def close_all(self) -> None:
        """Close every local browser context during application shutdown."""
        for account_id in list(self._contexts):
            await self.close(account_id=account_id)

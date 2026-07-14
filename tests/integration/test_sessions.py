from pathlib import Path

import pytest

from ozon_repair.browser.sessions import BrowserSessionManager, DuplicateSessionError


class FakeContext:
    async def close(self) -> None:
        return None


class FakeChromium:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def launch_persistent_context(self, user_data_dir: str, **kwargs: object) -> FakeContext:
        self.calls.append((user_data_dir, kwargs))
        Path(user_data_dir).mkdir(parents=True, exist_ok=True)
        (Path(user_data_dir) / "local-page.html").write_text(
            "<main>local test page</main>", encoding="utf-8"
        )
        return FakeContext()


@pytest.mark.asyncio
async def test_manager_reuses_account_profile_and_refuses_duplicate_activation(
    tmp_path: Path,
) -> None:
    chromium = FakeChromium()
    manager = BrowserSessionManager(chromium=chromium, profiles_dir=tmp_path / "profiles")

    first = await manager.activate(account_id=42)
    profile_dir = manager.user_data_dir(42)

    assert first is not None
    assert (profile_dir / "local-page.html").read_text(
        encoding="utf-8"
    ) == "<main>local test page</main>"
    with pytest.raises(DuplicateSessionError):
        await manager.activate(account_id=42)

    await manager.close(account_id=42)
    await manager.activate(account_id=42)

    assert [call[0] for call in chromium.calls] == [str(profile_dir), str(profile_dir)]
    assert chromium.calls[0][1]["channel"] == "chrome"
    assert chromium.calls[0][1]["headless"] is False

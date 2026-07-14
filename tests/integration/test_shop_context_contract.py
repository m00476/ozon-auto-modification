import os
from pathlib import Path

import pytest

from ozon_repair.browser.company_observer import ListRequestCompanyObserver

_SKIP_REASON = "Ozon contract profile not configured"
_ACCOUNT_ID = os.getenv("OZON_TEST_ACCOUNT_ID")
_COMPANY_ID = os.getenv("OZON_TEST_COMPANY_ID")


@pytest.mark.skipif(not (_ACCOUNT_ID and _COMPANY_ID), reason=_SKIP_REASON)
@pytest.mark.asyncio
async def test_preinitialized_profile_company_context_contract() -> None:
    """Verify a configured profile without copying cookies outside Playwright."""
    from playwright.async_api import async_playwright

    data_dir = Path(os.getenv("OZON_TEST_DATA_DIR", "data"))
    profile_dir = data_dir / "profiles" / f"account-{_ACCOUNT_ID}"
    if not profile_dir.is_dir():
        pytest.fail(f"Ozon test profile is missing: {profile_dir}")

    async with async_playwright() as playwright:
        context = await playwright.chromium.launch_persistent_context(
            str(profile_dir), channel="chrome", headless=False
        )
        try:
            page = context.pages[0] if context.pages else await context.new_page()
            observed = await ListRequestCompanyObserver(timeout_ms=30_000).observe(page)
            assert observed == _COMPANY_ID
        finally:
            await context.close()

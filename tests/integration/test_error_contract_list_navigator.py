from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from playwright.async_api import async_playwright

from ozon_repair.error_contract.service import SellerErrorListNavigator


@asynccontextmanager
async def seller_page(html: str, *, cursor: str) -> AsyncIterator[object]:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        page = await browser.new_page()

        async def fulfill(route) -> None:  # type: ignore[no-untyped-def]
            await route.fulfill(status=200, content_type="text/html", body=html)

        await page.route("https://seller.ozon.ru/**", fulfill)
        await page.goto(f"https://seller.ozon.ru/app/products/?cursor={cursor}")
        try:
            yield page
        finally:
            await browser.close()


@pytest.mark.asyncio
async def test_default_navigator_signature_uses_verified_cursor_without_dom_guessing() -> None:
    html = """
    <html lang="zh-Hans"><body>
      <div role="alert">title-error candidate must not define page identity</div>
    </body></html>
    """
    async with seller_page(html, cursor="next%20cursor") as page:
        signature = await SellerErrorListNavigator().page_signature(page)

    assert signature == "https://seller.ozon.ru/app/products/?cursor=next+cursor"
    assert "title-error" not in signature


@pytest.mark.asyncio
async def test_default_navigator_signature_fails_without_cursor_or_verified_reader() -> None:
    html = """
    <html lang="zh-Hans"><body>
      <div>Seller list without a verified pagination identity</div>
    </body></html>
    """
    async with seller_page(html, cursor="") as page:
        with pytest.raises(RuntimeError, match="stable identity is unavailable"):
            await SellerErrorListNavigator().page_signature(page)

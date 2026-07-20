import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from playwright.async_api import async_playwright

from ozon_repair.error_contract.service import SellerErrorListNavigator


@asynccontextmanager
async def seller_page(html: str, *, url: str) -> AsyncIterator[object]:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            headless=True,
            env={**os.environ, "CHROME_LOG_FILE": os.devnull},
        )
        page = await browser.new_page()

        async def fulfill(route) -> None:  # type: ignore[no-untyped-def]
            await route.fulfill(status=200, content_type="text/html", body=html)

        await page.route("https://seller.ozon.ru/**", fulfill)
        await page.goto(url)
        try:
            yield page
        finally:
            await browser.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["cursor=next", "__rr=123", "anything=changes"])
async def test_default_navigator_never_treats_unknown_query_as_page_identity(
    query: str,
) -> None:
    html = """
    <html lang="zh-Hans"><body>
      <div role="alert">title-error candidate must not define page identity</div>
    </body></html>
    """
    async with seller_page(
        html,
        url=f"https://seller.ozon.ru/app/products/?{query}",
    ) as page:
        with pytest.raises(RuntimeError, match="stable identity is unavailable"):
            await SellerErrorListNavigator().page_signature(
                page, after_sequence=0
            )


@pytest.mark.asyncio
async def test_default_navigator_signature_fails_without_verified_reader() -> None:
    html = """
    <html lang="zh-Hans"><body>
      <div>Seller list without a verified pagination identity</div>
    </body></html>
    """
    async with seller_page(
        html,
        url="https://seller.ozon.ru/app/products/?filter=errors",
    ) as page:
        with pytest.raises(RuntimeError, match="stable identity is unavailable"):
            await SellerErrorListNavigator().page_signature(
                page, after_sequence=0
            )

import pytest
from playwright.async_api import Route, async_playwright

from ozon_repair.error_contract.models import ResponseCandidate
from ozon_repair.error_contract.page_reader import (
    PageEvidenceError,
    SellerPageEvidenceReader,
)

TARGET_URL = "https://seller.ozon.ru/app/products/12345/edit/general-info"


@pytest.mark.asyncio
async def test_real_playwright_waits_and_reads_only_disclosure_controlled_overlay() -> None:
    html = """
    <!doctype html>
    <html lang="zh">
      <head><meta charset="utf-8"></head>
      <body>
        <div role="dialog" aria-label="error unrelated">
          <div role="alert">无关弹窗错误</div>
        </div>
        <div id="offer" hidden>.*[]()</div>
        <button id="disclosure" hidden aria-controls="controlled-errors">
          商品中的错误:2
        </button>
        <section id="controlled-errors" hidden>
          <div role="alert">  名称　错误 </div>
          <button role="alert">不应读取的控制节点</button>
          <div role="listitem">尺寸\n错误</div>
        </section>
        <script>
          setTimeout(() => {
            document.querySelector('#offer').hidden = false;
            document.querySelector('#disclosure').hidden = false;
          }, 30);
          document.querySelector('#disclosure').addEventListener('click', () => {
            setTimeout(() => {
              document.querySelector('#controlled-errors').hidden = false;
            }, 30);
          });
        </script>
      </body>
    </html>
    """

    async def fulfill(route: Route) -> None:
        await route.fulfill(status=200, content_type="text/html", body=html)

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        page = await browser.new_page()
        await page.route("https://seller.ozon.ru/**", fulfill)
        evidence = await SellerPageEvidenceReader(timeout_ms=3_000).read(
            page,
            ResponseCandidate(
                item_id="12345",
                offer_id=".*[]()",
                error_text="名称错误",
                response_method="GET",
                response_path="/api/items/12345/errors",
                response_field_path="result.errors[0].message",
            ),
        )
        await browser.close()

    assert evidence.visible_error_texts == ("名称 错误", "尺寸 错误")


@pytest.mark.asyncio
async def test_real_playwright_rejects_aria_describedby_help_as_error_container() -> None:
    html = """
    <!doctype html>
    <html lang="zh">
      <head><meta charset="utf-8"></head>
      <body>
        <div>offer-7</div>
        <button aria-describedby="help-text"
                onclick="document.body.dataset.clicked = 'yes'">商品中的错误</button>
        <aside id="help-text" role="tooltip">
          <div role="alert">帮助提示，不是商品错误</div>
        </aside>
      </body>
    </html>
    """

    async def fulfill(route: Route) -> None:
        await route.fulfill(status=200, content_type="text/html", body=html)

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        page = await browser.new_page()
        await page.route("https://seller.ozon.ru/**", fulfill)
        with pytest.raises(PageEvidenceError, match="error container is unavailable"):
            await SellerPageEvidenceReader(timeout_ms=3_000).read(
                page,
                ResponseCandidate(
                    item_id="12345",
                    offer_id="offer-7",
                    error_text="名称错误",
                    response_method="GET",
                    response_path="/api/items/12345/errors",
                    response_field_path="result.errors[0].message",
                ),
            )
        assert await page.locator("body").get_attribute("data-clicked") is None
        await browser.close()

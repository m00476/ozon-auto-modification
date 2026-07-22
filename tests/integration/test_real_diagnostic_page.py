import asyncio
import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from playwright.async_api import async_playwright

from ozon_repair.repair.contract_observer import RealContractObserver
from ozon_repair.repair.input_evidence import InputStabilityFailed
from ozon_repair.repair.real_diagnostic import (
    RealSubmissionOutcomeUnknown,
    RealTitleSubmitter,
)
from ozon_repair.repositories.submissions import SubmissionRepository

ITEM_ID = "5481494754"
OFFER_ID = "CJB2731A3@#839"
OLD_TITLE = (
    "Милый бант Котенок Карандаш Сумка Портативная вышивка "
    "Минималистичный держатель канцелярских товаров"
)
NEW_TITLE = "Пеналы"


@contextmanager
def diagnostic_page_server(
    *,
    persist_update: bool = True,
    rewrite_title_after_input: bool = False,
    update_delay_seconds: float = 0.0,
) -> Iterator[tuple[str, dict]]:
    app = FastAPI()
    state: dict[str, object] = {
        "title": OLD_TITLE,
        "under_review": False,
        "update_started": False,
        "readback_titles": [],
        "writes": [],
    }

    @app.get("/app/products/{item_id}/edit/general-info", response_class=HTMLResponse)
    async def edit_page(item_id: str) -> str:
        assert item_id == ITEM_ID
        if state["update_started"]:
            state["readback_titles"].append(state["title"])  # type: ignore[union-attr]
        moderation = "<p id='moderation'>审核中</p>" if state["under_review"] else ""
        return f"""<!doctype html>
        <html><body>
          {moderation}
          <label for='offer'>货号 *</label>
          <input id='offer' name='offerId' value='{OFFER_ID}' readonly>
          <label for='name'>名称</label>
          <input id='name' name='name' value='{state["title"]}'>
          <label for='category'>类目和类型 *</label>
          <input id='category' name='descriptionCategoryId'
                 value='' readonly>
          <label for='price'>您的价格，¥ *</label>
          <input id='price' name='price' value='19.86' readonly>
          <label for='original-price'>折扣前价格，¥</label>
          <input id='original-price' name='oldPrice' value='39.72' readonly>
          <label for='length'>包装长度，毫米 *</label>
          <input id='length' name='depth' value='260' readonly>
          <label for='width'>包装宽度，毫米 *</label>
          <input id='width' name='width' value='100' readonly>
          <label for='height'>包装高度，毫米 *</label>
          <input id='height' name='height' value='30' readonly>
          <label for='weight'>含包装重量，克 *</label>
          <input id='weight' name='weight' value='165' readonly>
          <button id='submit'>发送进行审核</button>
          <script>
            window.categoryInteractions = 0;
            window.submitClicks = 0;
            const category = document.getElementById('category');
            const nameInput = document.getElementById('name');
            setTimeout(() => category.value = '文具 > 笔盒 > 铅笔盒', 200);
            category.addEventListener('focus', () => window.categoryInteractions += 1);
            category.addEventListener('click', () => window.categoryInteractions += 1);
            if ({str(rewrite_title_after_input).lower()}) {{
              nameInput.addEventListener('input', () => {{
                setTimeout(() => nameInput.value = '{OLD_TITLE}', 0);
              }});
            }}
            document.getElementById('submit').addEventListener('click', async () => {{
              window.submitClicks += 1;
              const title = document.getElementById('name').value;
              const headers = {{
                'content-type': 'application/json',
                'authorization': 'Bearer must-not-persist',
                'x-o3-company-id': '3510821'
              }};
              await fetch('/api/analytics/background', {{
                method: 'POST', headers, body: JSON.stringify({{title}})
              }});
              await fetch('/api/v1/item/update', {{
                method: 'POST', headers,
                body: JSON.stringify({{item_id: '{ITEM_ID}', name: title}})
              }});
              await fetch('/api/draft_storage/complete', {{
                method: 'POST', headers, body: JSON.stringify({{guid: 'draft-1'}})
              }});
            }});
          </script>
        </body></html>"""

    async def record(path: str, request: Request) -> dict[str, object]:
        payload = await request.json()
        state["writes"].append((path, payload))  # type: ignore[union-attr]
        return {"ok": True, "item_id": ITEM_ID}

    @app.post("/api/analytics/background")
    async def background(request: Request) -> dict[str, object]:
        return await record("/api/analytics/background", request)

    @app.post("/api/v1/item/update")
    async def update(request: Request) -> dict[str, object]:
        payload = await request.json()
        state["writes"].append(("/api/v1/item/update", payload))  # type: ignore[union-attr]
        state["update_started"] = True
        if update_delay_seconds:
            await asyncio.sleep(update_delay_seconds)
        if persist_update:
            state["title"] = payload["name"]
            state["under_review"] = True
        return {"ok": True, "item_id": ITEM_ID}

    @app.post("/api/draft_storage/complete")
    async def complete(request: Request) -> dict[str, object]:
        await record("/api/draft_storage/complete", request)
        return {}

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        import time

        time.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{port}", state
    finally:
        server.should_exit = True
        thread.join(timeout=5)


async def verify_company(company_id: str) -> None:
    assert company_id == "3510821"


@pytest.mark.asyncio
async def test_real_page_edits_title_once_and_observes_redacted_contract() -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        context = await browser.new_context()
        page = await context.new_page()
        evidence: list[dict[str, object]] = []
        with diagnostic_page_server() as (base_url, state):
            submitter = RealTitleSubmitter(
                page=page,
                verify_company=verify_company,
                observer_factory=lambda observed_page: RealContractObserver(
                    observed_page, expected_origin=base_url
                ),
                on_diagnostic_observed=evidence.append,
                seller_base_url=base_url,
                reconciliation_timeout_ms=1000,
                reconciliation_interval_ms=50,
            )

            result = await submitter.run(
                item_id=ITEM_ID,
                offer_id=OFFER_ID,
                expected_old_name=OLD_TITLE,
                new_name=NEW_TITLE,
                company_id="3510821",
            )

            assert result.after.title == NEW_TITLE
            assert [path for path, _ in state["writes"]] == [
                "/api/analytics/background",
                "/api/v1/item/update",
                "/api/draft_storage/complete",
            ]
            first_two_payloads = [payload for _, payload in state["writes"][:2]]
            assert all(
                payload.get("title", payload.get("name")) == NEW_TITLE
                for payload in first_two_payloads
            )
            assert await page.evaluate("window.categoryInteractions") == 0
            assert await page.evaluate("window.submitClicks") == 1
            assert len(context.pages) == 1
            request_paths = [
                event.path for event in result.contract.events if event.kind == "request"
            ]
            assert request_paths == [path for path, _ in state["writes"]]
            SubmissionRepository._validate_evidence(evidence[0])
            assert "authorization" not in str(evidence[0]).casefold()
        await browser.close()


@pytest.mark.asyncio
async def test_unstable_real_input_never_clicks_or_posts() -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        context = await browser.new_context()
        page = await context.new_page()
        with diagnostic_page_server(rewrite_title_after_input=True) as (
            base_url,
            state,
        ):
            submitter = RealTitleSubmitter(
                page=page,
                verify_company=verify_company,
                observer_factory=lambda observed_page: RealContractObserver(
                    observed_page, expected_origin=base_url
                ),
                seller_base_url=base_url,
                reconciliation_timeout_ms=1000,
                reconciliation_interval_ms=50,
            )

            with pytest.raises(InputStabilityFailed) as raised:
                await submitter.run(
                    item_id=ITEM_ID,
                    offer_id=OFFER_ID,
                    expected_old_name=OLD_TITLE,
                    new_name=NEW_TITLE,
                    company_id="3510821",
                )

            assert raised.value.evidence["submit_clicked"] is False
            assert await page.evaluate("window.categoryInteractions") == 0
            assert await page.evaluate("window.submitClicks") == 0
            assert state["writes"] == []
        await browser.close()


@pytest.mark.asyncio
async def test_remote_mismatch_is_uncertain_without_second_click() -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        context = await browser.new_context()
        page = await context.new_page()
        with diagnostic_page_server(persist_update=False) as (base_url, state):
            submitter = RealTitleSubmitter(
                page=page,
                verify_company=verify_company,
                observer_factory=lambda observed_page: RealContractObserver(
                    observed_page, expected_origin=base_url
                ),
                seller_base_url=base_url,
                reconciliation_timeout_ms=1000,
                reconciliation_interval_ms=50,
            )

            with pytest.raises(RealSubmissionOutcomeUnknown, match="not updated"):
                await submitter.run(
                    item_id=ITEM_ID,
                    offer_id=OFFER_ID,
                    expected_old_name=OLD_TITLE,
                    new_name=NEW_TITLE,
                    company_id="3510821",
                )

            await asyncio.sleep(0.1)
            assert await page.evaluate("window.submitClicks") == 1
            assert [path for path, _ in state["writes"]].count(
                "/api/v1/item/update"
            ) == 1
        await browser.close()


@pytest.mark.asyncio
async def test_delayed_update_is_reconciled_while_contract_listener_stays_open() -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        context = await browser.new_context()
        page = await context.new_page()
        evidence: list[dict[str, object]] = []
        with diagnostic_page_server(update_delay_seconds=0.25) as (base_url, state):
            submitter = RealTitleSubmitter(
                page=page,
                verify_company=verify_company,
                observer_factory=lambda observed_page: RealContractObserver(
                    observed_page, expected_origin=base_url
                ),
                on_diagnostic_observed=evidence.append,
                seller_base_url=base_url,
                reconciliation_timeout_ms=1500,
                reconciliation_interval_ms=50,
            )

            result = await submitter.run(
                item_id=ITEM_ID,
                offer_id=OFFER_ID,
                expected_old_name=OLD_TITLE,
                new_name=NEW_TITLE,
                company_id="3510821",
            )

            assert result.after.title == NEW_TITLE
            assert [path for path, _ in state["writes"]].count("/api/v1/item/update") == 1
            assert [path for path, _ in state["writes"]].count(
                "/api/draft_storage/complete"
            ) == 1
            readback_titles = state["readback_titles"]
            assert OLD_TITLE in readback_titles
            assert NEW_TITLE in readback_titles
            assert readback_titles.index(OLD_TITLE) < readback_titles.index(NEW_TITLE)
            verification = evidence[0]["verification"]
            assert verification["attempt_count"] > 1
            assert verification["terminal_reason"] == "verified"
            assert verification["acknowledgements"] == {
                "update_ack": True,
                "complete_ack": True,
            }
            assert await page.evaluate("window.submitClicks") == 1
            assert await page.evaluate("window.categoryInteractions") == 0
            assert len(context.pages) == 1
            SubmissionRepository._validate_evidence(evidence[0])
        await browser.close()

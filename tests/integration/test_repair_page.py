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

from ozon_repair.repair.worker import RepairWorker, SubmissionResult


@contextmanager
def local_edit_server() -> Iterator[tuple[str, dict[str, object]]]:
    app = FastAPI()
    state: dict[str, object] = {
        "draft_payload": None,
        "update_payload": None,
        "complete_calls": 0,
    }

    @app.get("/app/products/{item_id}/edit/general-info", response_class=HTMLResponse)
    async def edit_page(item_id: str) -> str:
        return """<!doctype html>
        <label for='name'>名称</label><input id='name' maxlength='120' value='Original'>
        <label for='price'>Price</label><input id='price' value='100'>
        <label for='dimensions'>Dimensions</label><input id='dimensions' value='10x20x30'>
        <label for='images'>Images</label><input id='images' value='image-1,image-2'>
        <label for='attributes'>Attributes</label><input id='attributes' value='colour=blue'>
        <button id='submit'>发送进行审核</button>
        <script>
        document.getElementById('name').addEventListener('change', async () => {
          await fetch('/api/draft_storage/update', {
            method: 'POST', headers: {'content-type': 'application/json'},
            body: JSON.stringify({name: document.getElementById('name').value})});
        });
        document.getElementById('submit').addEventListener('click', async () => {
          await fetch('/api/v1/item/update', {
            method: 'POST', headers: {'content-type': 'application/json'},
            body: JSON.stringify({item_id: 'item-1',
              name: document.getElementById('name').value})});
          await fetch('/api/draft_storage/complete', {method: 'POST'});
        });
        </script>"""

    @app.post("/api/draft_storage/update")
    async def draft_update(request: Request) -> dict[str, object]:
        state["draft_payload"] = await request.json()
        return {}

    @app.post("/api/v1/item/update")
    async def update(request: Request) -> list[dict[str, str]]:
        state["update_payload"] = await request.json()
        return [{"item_id": "item-1"}]

    @app.post("/api/draft_storage/complete")
    async def complete() -> dict[str, object]:
        state["complete_calls"] = int(state["complete_calls"]) + 1
        return {}

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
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


@pytest.mark.asyncio
async def test_local_edit_page_changes_only_name() -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        page = await browser.new_page()
        with local_edit_server() as (base_url, state):
            worker = RepairWorker(
                page=page,
                verify_company=lambda company_id: asyncio.sleep(0),
                seller_base_url=base_url,
            )
            result = await worker.submit(
                item_id="item-1",
                expected_old_name="Original",
                new_name="Новый заголовок",
                company_id="company-1",
            )

            assert result is SubmissionResult.ACCEPTED
            assert await page.locator("#name").input_value() == "Новый заголовок"
            assert await page.locator("#price").input_value() == "100"
            assert await page.locator("#dimensions").input_value() == "10x20x30"
            assert await page.locator("#images").input_value() == "image-1,image-2"
            assert await page.locator("#attributes").input_value() == "colour=blue"
            assert state["draft_payload"] == {"name": "Новый заголовок"}
            assert state["update_payload"] == {"item_id": "item-1", "name": "Новый заголовок"}
            assert state["complete_calls"] == 1
        await browser.close()

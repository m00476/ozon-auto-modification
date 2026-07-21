import asyncio
import json
import socket
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from typing import Any
from urllib.parse import urlsplit

import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from playwright.async_api import async_playwright

from ozon_repair.repair.browser_requests import (
    BrowserRequestTransport,
    CapturedBrowserRequest,
    CapturedTemplates,
    ResponseContractMismatch,
)
from ozon_repair.repair.worker import RepairWorker, SubmissionResult
from ozon_repair.submissions.errors import (
    SubmissionContractChanged,
    SubmissionRejected,
)


class DelayedCaptureTransport(BrowserRequestTransport):
    """Delay local capture acknowledgements before the production handler fulfills."""

    def __init__(
        self,
        page: Any,
        *,
        expected_origin: str,
        delay: float,
    ) -> None:
        super().__init__(page, expected_origin=expected_origin)
        self._capture_delay = delay
        self.delayed_paths: list[str] = []
        self.responses_fulfilled = 0

    @asynccontextmanager
    async def capture_templates(
        self, *, item_id: str
    ) -> AsyncIterator[CapturedTemplates]:
        async with super().capture_templates(item_id=item_id) as templates:
            async def delay_response(route: Any, request: Any) -> None:
                method = str(request.method).upper()
                path = urlsplit(str(request.url)).path
                if method == "POST" and path in {
                    self.UPDATE_PATH,
                    self.COMPLETE_PATH,
                }:
                    self.delayed_paths.append(path)
                    await asyncio.sleep(self._capture_delay)
                await route.fallback()
                if method == "POST" and path in {
                    self.UPDATE_PATH,
                    self.COMPLETE_PATH,
                }:
                    self.responses_fulfilled += 1

            await self._page.route("**/*", delay_response)
            try:
                yield templates
            finally:
                await self._page.unroute("**/*", delay_response)


@contextmanager
def local_edit_server(
    *,
    update_ack_item_id: str = "item-1",
    emit_draft_on_submit: bool = True,
    emit_unknown_write: bool = False,
    emit_tail_unknown_write: bool = False,
    update_response_delay: float = 0.0,
    complete_response_delay: float = 0.0,
    redirect_update_status: int | None = None,
) -> Iterator[tuple[str, dict[str, object]]]:
    app = FastAPI()
    state: dict[str, object] = {
        "draft_payload": None,
        "draft_title": "Original",
        "update_payload": None,
        "complete_calls": 0,
        "unknown_calls": 0,
        "trap_calls": 0,
        "received_cookie": None,
        "edit_page_calls": 0,
        "server_writes": [],
        "tail_waiting": threading.Event(),
        "tail_release": threading.Event(),
    }

    @app.get("/app/products/{item_id}/edit/general-info", response_class=HTMLResponse)
    async def edit_page(item_id: str) -> str:
        state["edit_page_calls"] = int(state["edit_page_calls"]) + 1
        page = """<!doctype html>
        <label for='name'>名称</label><input id='name' maxlength='120' value='__TITLE__'>
        <label for='price'>Price</label><input id='price' value='100'>
        <label for='dimensions'>Dimensions</label><input id='dimensions' value='10x20x30'>
        <label for='images'>Images</label><input id='images' value='image-1,image-2'>
        <label for='attributes'>Attributes</label><input id='attributes' value='colour=blue'>
        <button id='submit'>发送进行审核</button>
        <script>
        document.getElementById('submit').addEventListener('click', async () => {
          const payload = {
            item_id: 'item-1',
            name: document.getElementById('name').value,
            price: document.getElementById('price').value,
            dimensions: document.getElementById('dimensions').value,
            images: document.getElementById('images').value,
            attributes: document.getElementById('attributes').value,
          };
          if (__EMIT_UNKNOWN__) {
            await fetch('/api/unknown/write', {
              method: 'POST',
              headers: {'content-type': 'application/json', 'x-o3-company-id': 'company-1'},
              body: JSON.stringify({item_id: 'item-1'}),
            });
          }
          if (__EMIT_DRAFT__) {
            await fetch('/api/draft_storage/update', {
              method: 'POST',
              headers: {'content-type': 'application/json', 'x-o3-company-id': 'company-1'},
              body: JSON.stringify({name: document.getElementById('name').value}),
            });
          }
          await fetch('/api/v1/item/update', {
            method: 'POST',
            headers: {'content-type': 'application/json', 'x-o3-company-id': 'company-1'},
            body: JSON.stringify(payload),
          });
          await fetch('/api/draft_storage/complete', {
            method: 'POST',
            headers: {'content-type': 'application/json', 'x-o3-company-id': 'company-1'},
            body: JSON.stringify({guid: 'draft-1'}),
          });
          if (__EMIT_TAIL_UNKNOWN__) {
            await fetch('/control/tail-release');
            await fetch('/api/unknown/write', {
              method: 'POST',
              headers: {'content-type': 'application/json', 'x-o3-company-id': 'company-1'},
              body: JSON.stringify({item_id: 'item-1'}),
            });
          }
        });
        </script>"""
        page = page.replace("__TITLE__", str(state["draft_title"]))
        page = page.replace("__EMIT_DRAFT__", json.dumps(emit_draft_on_submit))
        page = page.replace("__EMIT_UNKNOWN__", json.dumps(emit_unknown_write))
        return page.replace(
            "__EMIT_TAIL_UNKNOWN__", json.dumps(emit_tail_unknown_write)
        )

    @app.get("/control/tail-release")
    async def wait_for_tail_release() -> dict[str, object]:
        tail_waiting = state["tail_waiting"]
        tail_release = state["tail_release"]
        assert isinstance(tail_waiting, threading.Event)
        assert isinstance(tail_release, threading.Event)
        tail_waiting.set()
        await asyncio.to_thread(tail_release.wait, 2.0)
        return {}

    @app.post("/api/draft_storage/update")
    async def draft_update(request: Request) -> dict[str, object]:
        payload = await request.json()
        state["received_cookie"] = request.cookies.get("ozon-session")
        state["draft_payload"] = payload
        state["draft_title"] = payload["name"]
        state["server_writes"].append(  # type: ignore[union-attr]
            "/api/draft_storage/update"
        )
        return {}

    @app.post("/api/v1/item/update", response_model=None)
    async def update(request: Request) -> object:
        if update_response_delay:
            await asyncio.sleep(update_response_delay)
        payload = await request.json()
        state["update_payload"] = payload
        state["draft_title"] = payload["name"]
        state["server_writes"].append("/api/v1/item/update")  # type: ignore[union-attr]
        if redirect_update_status is not None:
            return RedirectResponse(
                "/api/redirect-trap",
                status_code=redirect_update_status,
            )
        return [{"item_id": update_ack_item_id}]

    @app.post("/api/redirect-trap")
    async def redirect_trap() -> dict[str, object]:
        state["trap_calls"] = int(state["trap_calls"]) + 1
        return {}

    @app.post("/api/unknown/write")
    async def unknown_write() -> dict[str, object]:
        state["unknown_calls"] = int(state["unknown_calls"]) + 1
        state["server_writes"].append("/api/unknown/write")  # type: ignore[union-attr]
        return {}

    @app.post("/api/draft_storage/complete")
    async def complete() -> dict[str, object]:
        if complete_response_delay:
            await asyncio.sleep(complete_response_delay)
        state["complete_calls"] = int(state["complete_calls"]) + 1
        state["server_writes"].append(  # type: ignore[union-attr]
            "/api/draft_storage/complete"
        )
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
            assert state["edit_page_calls"] == 1
            assert await page.locator("#name").input_value() == "Original"
            assert await page.locator("#price").input_value() == "100"
            assert await page.locator("#dimensions").input_value() == "10x20x30"
            assert await page.locator("#images").input_value() == "image-1,image-2"
            assert await page.locator("#attributes").input_value() == "colour=blue"
            assert state["draft_payload"] == {"name": "Новый заголовок"}
            assert state["update_payload"] == {
                "item_id": "item-1",
                "name": "Новый заголовок",
                "price": "100",
                "dimensions": "10x20x30",
                "images": "image-1,image-2",
                "attributes": "colour=blue",
            }
            assert state["complete_calls"] == 1
            assert state["server_writes"] == [
                "/api/draft_storage/update",
                "/api/v1/item/update",
                "/api/draft_storage/complete",
            ]
        await browser.close()


@pytest.mark.asyncio
async def test_local_edit_page_submits_without_draft_request() -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        page = await browser.new_page()
        checkpoints: list[tuple[str, list[str]]] = []
        with local_edit_server(emit_draft_on_submit=False) as (base_url, state):
            worker = RepairWorker(
                page=page,
                verify_company=lambda company_id: asyncio.sleep(0),
                seller_base_url=base_url,
                on_draft_saved=lambda evidence: checkpoints.append(
                    ("draft", list(state["server_writes"]))  # type: ignore[arg-type]
                ),
                on_submission_started=lambda evidence: checkpoints.append(
                    ("submission", list(state["server_writes"]))  # type: ignore[arg-type]
                ),
            )

            result = await worker.submit(
                item_id="item-1",
                expected_old_name="Original",
                new_name="Новый заголовок",
                company_id="company-1",
            )

            assert result is SubmissionResult.ACCEPTED
            assert checkpoints == [("submission", [])]
            assert state["draft_payload"] is None
            assert state["server_writes"] == [
                "/api/v1/item/update",
                "/api/draft_storage/complete",
            ]
        await browser.close()


@pytest.mark.asyncio
async def test_local_edit_page_captures_click_before_delayed_replay() -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        page = await browser.new_page()
        checkpoints: list[tuple[str, list[str]]] = []
        capture_counts: list[int] = []
        transports: list[DelayedCaptureTransport] = []
        with local_edit_server(
            update_response_delay=0.1,
            complete_response_delay=0.1,
        ) as (base_url, state):
            def transport_factory(
                target_page: object, *, expected_origin: str
            ) -> DelayedCaptureTransport:
                transport = DelayedCaptureTransport(
                    target_page,
                    expected_origin=expected_origin,
                    delay=0.1,
                )
                transports.append(transport)
                return transport

            def record_draft(evidence: dict[str, object]) -> None:
                checkpoints.append(("draft", list(state["server_writes"])))  # type: ignore[arg-type]
                capture_counts.append(transports[0].responses_fulfilled)

            def record_submission(evidence: dict[str, object]) -> None:
                checkpoints.append(("submission", list(state["server_writes"])))  # type: ignore[arg-type]
                capture_counts.append(transports[0].responses_fulfilled)

            worker = RepairWorker(
                page=page,
                verify_company=lambda company_id: asyncio.sleep(0),
                seller_base_url=base_url,
                request_transport_factory=transport_factory,
                on_draft_saved=record_draft,
                on_submission_started=record_submission,
            )

            result = await worker.submit(
                item_id="item-1",
                expected_old_name="Original",
                new_name="Новый заголовок",
                company_id="company-1",
            )

            assert result is SubmissionResult.ACCEPTED
            assert checkpoints == [
                ("draft", ["/api/draft_storage/update"]),
                ("submission", ["/api/draft_storage/update"]),
            ]
            assert state["server_writes"] == [
                "/api/draft_storage/update",
                "/api/v1/item/update",
                "/api/draft_storage/complete",
            ]
            assert len(transports) == 1
            assert transports[0].delayed_paths == [
                BrowserRequestTransport.UPDATE_PATH,
                BrowserRequestTransport.COMPLETE_PATH,
            ]
            assert transports[0].responses_fulfilled == 2
            assert capture_counts == [2, 2]
            assert state["draft_payload"] == {"name": "Новый заголовок"}
            assert state["update_payload"] == {
                "item_id": "item-1",
                "name": "Новый заголовок",
                "price": "100",
                "dimensions": "10x20x30",
                "images": "image-1,image-2",
                "attributes": "colour=blue",
            }
            assert state["edit_page_calls"] == 1
            assert await page.locator("#name").input_value() == "Original"
        await browser.close()


@pytest.mark.asyncio
async def test_local_edit_page_blocks_unknown_write_before_replay() -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        page = await browser.new_page()
        with local_edit_server(emit_unknown_write=True) as (base_url, state):
            worker = RepairWorker(
                page=page,
                verify_company=lambda company_id: asyncio.sleep(0),
                seller_base_url=base_url,
            )

            with pytest.raises(
                SubmissionContractChanged, match="template is invalid"
            ):
                await worker.submit(
                    item_id="item-1",
                    expected_old_name="Original",
                    new_name="Новый заголовок",
                    company_id="company-1",
                )

            assert state["unknown_calls"] == 0
            assert state["server_writes"] == []
        await browser.close()


@pytest.mark.asyncio
async def test_local_edit_page_blocks_controlled_tail_write_before_replay() -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        page = await browser.new_page()
        checkpoints: list[str] = []
        with local_edit_server(emit_tail_unknown_write=True) as (base_url, state):
            def transport_factory(
                target_page: object, *, expected_origin: str
            ) -> BrowserRequestTransport:
                return BrowserRequestTransport(
                    target_page,
                    expected_origin=expected_origin,
                    capture_quiet_interval=0.2,
                    capture_drain_timeout=1.0,
                )

            worker = RepairWorker(
                page=page,
                verify_company=lambda company_id: asyncio.sleep(0),
                seller_base_url=base_url,
                request_transport_factory=transport_factory,
                on_draft_saved=lambda evidence: checkpoints.append("draft"),
                on_submission_started=lambda evidence: checkpoints.append("submission"),
            )
            submit_task = asyncio.create_task(
                worker.submit(
                    item_id="item-1",
                    expected_old_name="Original",
                    new_name="Новый заголовок",
                    company_id="company-1",
                )
            )
            tail_waiting = state["tail_waiting"]
            tail_release = state["tail_release"]
            assert isinstance(tail_waiting, threading.Event)
            assert isinstance(tail_release, threading.Event)
            assert await asyncio.wait_for(
                asyncio.to_thread(tail_waiting.wait, 1.0),
                timeout=2.0,
            )
            tail_release.set()

            with pytest.raises(
                SubmissionContractChanged, match="template is invalid"
            ):
                await submit_task

            assert checkpoints == []
            assert state["unknown_calls"] == 0
            assert state["server_writes"] == []
        await browser.close()


@pytest.mark.asyncio
async def test_wrong_update_ack_never_completes_submission() -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        page = await browser.new_page()
        with local_edit_server(update_ack_item_id="wrong-item") as (base_url, state):
            worker = RepairWorker(
                page=page,
                verify_company=lambda company_id: asyncio.sleep(0),
                seller_base_url=base_url,
            )

            with pytest.raises(ResponseContractMismatch, match="item id acknowledgement"):
                await worker.submit(
                    item_id="item-1",
                    expected_old_name="Original",
                    new_name="Новый заголовок",
                    company_id="company-1",
                )

            assert state["server_writes"] == [
                "/api/draft_storage/update",
                "/api/v1/item/update",
            ]
            assert state["complete_calls"] == 0
        await browser.close()


@pytest.mark.asyncio
async def test_context_cookie_replay_bypasses_persistent_page_guard() -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        context = await browser.new_context()
        with local_edit_server() as (base_url, state):
            await context.add_cookies(
                [
                    {
                        "name": "ozon-session",
                        "value": "cookie-from-browser-context",
                        "url": base_url,
                    }
                ]
            )
            page = await context.new_page()
            await page.goto(f"{base_url}/app/products/item-1/edit/general-info")
            transport = BrowserRequestTransport(
                page,
                expected_origin=base_url,
                capture_quiet_interval=0.01,
            )
            async with transport.capture_templates(item_id="item-1"):
                pass

            blocked_status = await page.evaluate(
                """async () => {
                  const response = await fetch('/api/unknown/write', {
                    method: 'POST',
                    headers: {'content-type': 'application/json'},
                    body: JSON.stringify({item_id: 'item-1'}),
                  });
                  return response.status;
                }"""
            )
            response = await transport.replay_draft(
                CapturedBrowserRequest(
                    path=BrowserRequestTransport.DRAFT_PATH,
                    method="POST",
                    headers={
                        "content-type": "application/json",
                        "x-o3-company-id": "company-1",
                    },
                    payload={"name": "Новый заголовок"},
                ),
                company_id="company-1",
            )
            blocked_again_status = await page.evaluate(
                """async () => {
                  const response = await fetch('/api/unknown/write', {
                    method: 'POST',
                    headers: {'content-type': 'application/json'},
                    body: JSON.stringify({item_id: 'item-1'}),
                  });
                  return response.status;
                }"""
            )

            assert response.ok is True
            assert blocked_status == 409
            assert blocked_again_status == 409
            assert state["received_cookie"] == "cookie-from-browser-context"
            assert state["unknown_calls"] == 0
            assert state["server_writes"] == [BrowserRequestTransport.DRAFT_PATH]
        await context.close()
        await browser.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("redirect_status", [307, 308])
async def test_context_replay_never_follows_approved_endpoint_redirect(
    redirect_status: int,
) -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        page = await browser.new_page()
        with local_edit_server(
            redirect_update_status=redirect_status,
        ) as (base_url, state):
            await page.goto(f"{base_url}/app/products/item-1/edit/general-info")
            transport = BrowserRequestTransport(
                page,
                expected_origin=base_url,
                capture_quiet_interval=0.01,
            )
            async with transport.capture_templates(item_id="item-1"):
                pass
            headers = {
                "content-type": "application/json",
                "x-o3-company-id": "company-1",
            }

            with pytest.raises(
                SubmissionRejected,
                match=f"item update was rejected with status {redirect_status}",
            ):
                await transport.replay_final(
                    CapturedBrowserRequest(
                        path=BrowserRequestTransport.UPDATE_PATH,
                        method="POST",
                        headers=headers,
                        payload={"item_id": "item-1", "name": "Новый заголовок"},
                    ),
                    CapturedBrowserRequest(
                        path=BrowserRequestTransport.COMPLETE_PATH,
                        method="POST",
                        headers=headers,
                        payload={"guid": "draft-1"},
                    ),
                    item_id="item-1",
                    company_id="company-1",
                )

            assert state["trap_calls"] == 0
            assert state["complete_calls"] == 0
            assert state["server_writes"] == [BrowserRequestTransport.UPDATE_PATH]
        await browser.close()

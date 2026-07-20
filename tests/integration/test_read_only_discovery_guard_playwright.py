from __future__ import annotations

from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import Any

import pytest
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

from ozon_repair.error_contract.guard import (
    ReadOnlyDiscoveryGuard,
    WriteRequestBlocked,
)


class _Server(ThreadingHTTPServer):
    counters: dict[str, int]
    paths: list[str]


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def do_GET(self) -> None:  # noqa: N802
        self.server.paths.append(self.path)
        if self.path == "/":
            self._send(
                200,
                "text/html",
                b"""<!doctype html><script>
                navigator.serviceWorker.register('/sw.js');
                </script>""",
            )
            return
        if self.path == "/sw.js":
            self._send(
                200,
                "application/javascript",
                b"""self.addEventListener('fetch', event => {
                  if (new URL(event.request.url).pathname === '/sw-probe') {
                    event.respondWith(new Response('service-worker'));
                  }
                });""",
            )
            return
        if self.path == "/sw-probe":
            self.server.counters["sw_probe"] += 1
            self._send(200, "text/plain", b"network")
            return
        if self.path == "/api/v1/items/update":
            self.server.counters["redirect_target"] += 1
            self._send(200, "text/plain", b"target")
            return
        self._send(404, "text/plain", b"missing")

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("content-length", "0"))
        self.rfile.read(length)
        self.server.paths.append(self.path)
        if self.path == "/api/v1/products/list-by-filter":
            self.server.counters["allowlisted"] += 1
            if self.headers.get("x-test-redirect") == "yes":
                self.send_response(307)
                self.send_header("Location", "/api/v1/items/update")
                self.end_headers()
                return
            self._send(200, "application/json", b"{}")
            return
        if self.path == "/api/v1/items/update":
            self.server.counters["redirect_target"] += 1
            self._send(200, "text/plain", b"target")
            return
        self._send(404, "text/plain", b"missing")

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _send(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def local_server() -> Iterator[tuple[str, _Server]]:
    server = _Server(("127.0.0.1", 0), _Handler)
    server.counters = {
        "allowlisted": 0,
        "redirect_target": 0,
        "sw_probe": 0,
    }
    server.paths = []
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", server
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def _treat_local_server_as_seller(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        ReadOnlyDiscoveryGuard,
        "_is_seller_origin",
        staticmethod(lambda parsed: True),
    )


@pytest.mark.asyncio
async def test_real_chromium_bypasses_existing_service_worker_before_request(
    local_server: tuple[str, _Server],
) -> None:
    base_url, server = local_server
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        context = await browser.new_context()
        page = await context.new_page()
        await page.goto(base_url)
        await page.evaluate("navigator.serviceWorker.ready")
        await page.reload()
        await page.wait_for_function("navigator.serviceWorker.controller !== null")
        assert await page.evaluate("fetch('/sw-probe').then(r => r.text())") == (
            "service-worker"
        )
        assert server.counters["sw_probe"] == 0

        async with ReadOnlyDiscoveryGuard().protect(page):
            response_text = await page.evaluate(
                "fetch('/sw-probe').then(r => r.text())"
            )

        await browser.close()

    assert response_text == "network"
    assert server.counters["sw_probe"] == 1


@pytest.mark.asyncio
async def test_real_chromium_does_not_follow_allowlisted_post_redirect(
    local_server: tuple[str, _Server],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_url, server = local_server
    _treat_local_server_as_seller(monkeypatch)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        page = await browser.new_page()
        await page.goto(base_url)
        with pytest.raises(
            WriteRequestBlocked,
            match="write_request_blocked: redirect_response",
        ):
            async with ReadOnlyDiscoveryGuard().protect(page):
                with pytest.raises(PlaywrightError):
                    await page.evaluate(
                        """fetch('/api/v1/products/list-by-filter', {
                          method: 'POST',
                          headers: {'x-test-redirect': 'yes'},
                          body: '{}'
                        })"""
                    )
        await browser.close()

    assert server.counters["allowlisted"] == 1
    assert server.counters["redirect_target"] == 0


@pytest.mark.asyncio
async def test_real_chromium_guard_uses_final_normalized_dot_path(
    local_server: tuple[str, _Server],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_url, server = local_server
    _treat_local_server_as_seller(monkeypatch)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        page = await browser.new_page()
        await page.goto(base_url)
        async with ReadOnlyDiscoveryGuard().protect(page):
            status = await page.evaluate(
                """fetch('/api/v1/products/./list-by-filter', {
                  method: 'POST', body: '{}'
                }).then(r => r.status)"""
            )
        await browser.close()

    assert status == 200
    assert server.counters["allowlisted"] == 1
    assert "/api/v1/products/./list-by-filter" not in server.paths
    assert "/api/v1/products/list-by-filter" in server.paths


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/products//list-by-filter",
        "/api/v1/products/%256cist-by-filter",
    ],
)
async def test_real_chromium_blocks_exposed_ambiguous_post_path(
    path: str,
    local_server: tuple[str, _Server],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_url, server = local_server
    _treat_local_server_as_seller(monkeypatch)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        page = await browser.new_page()
        await page.goto(base_url)
        with pytest.raises(
            WriteRequestBlocked,
            match="write_request_blocked: ambiguous_path",
        ):
            async with ReadOnlyDiscoveryGuard().protect(page):
                with pytest.raises(PlaywrightError):
                    await page.evaluate(
                        """path => fetch(path, {
                          method: 'POST', body: '{}'
                        })""",
                        path,
                    )
        await browser.close()

    assert server.counters["allowlisted"] == 0
    assert server.counters["redirect_target"] == 0
    assert path not in server.paths

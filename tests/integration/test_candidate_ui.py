import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest
from playwright.sync_api import Browser, Page, Route, expect, sync_playwright

ROOT = Path(__file__).parents[2]
INDEX_HTML = ROOT / "src" / "ozon_repair" / "web" / "templates" / "index.html"
APP_JS = ROOT / "src" / "ozon_repair" / "web" / "static" / "app.js"
STYLES_CSS = ROOT / "src" / "ozon_repair" / "web" / "static" / "styles.css"
MALICIOUS = (
    '<img src=x onerror="window.domInjected=true">'
    "<script>window.scriptInjected=true</script>"
)


@dataclass
class LocalApi:
    candidate_post_status: int = 200
    candidate_get_status: int = 200
    requests: list[dict[str, Any]] = field(default_factory=list)
    outside_requests: list[str] = field(default_factory=list)

    def handle(self, route: Route) -> None:
        request = route.request
        parsed = urlparse(request.url)
        if parsed.hostname != "local.test":
            self.outside_requests.append(request.url)
            route.abort()
            return

        path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        body = request.post_data_json if request.post_data else None
        self.requests.append({"method": request.method, "path": path, "body": body})

        if parsed.path == "/":
            html = INDEX_HTML.read_text(encoding="utf-8").replace(
                "{{ csrf_token }}", "ui-test-csrf"
            )
            route.fulfill(status=200, content_type="text/html", body=html)
        elif parsed.path == "/static/app.js":
            route.fulfill(
                status=200,
                content_type="application/javascript",
                body=APP_JS.read_text(encoding="utf-8"),
            )
        elif parsed.path == "/static/styles.css":
            route.fulfill(
                status=200,
                content_type="text/css",
                body=STYLES_CSS.read_text(encoding="utf-8"),
            )
        elif parsed.path == "/api/accounts" and request.method == "GET":
            self._json(route, [{"id": 1, "account_code": "account-1"}])
        elif parsed.path == "/api/accounts/1/shops":
            self._json(route, [{"id": 1, "display_name": "shop-1"}])
        elif parsed.path == "/api/control/candidates":
            self._json(
                route,
                {"tasks": 1} if self.candidate_post_status == 200 else {"error": "POST failed"},
                self.candidate_post_status,
            )
        elif parsed.path == "/api/candidates":
            preview = {
                "notice": "尚未批准提交",
                "vocabulary_version": MALICIOUS,
                "summary": [
                    {
                        "chinese_category": MALICIOUS,
                        "proposed_name": "Предложенное название",
                        "task_count": 1,
                    }
                ],
                "tasks": [
                    {
                        "task_id": 41,
                        "item_id": "item-9",
                        "current_name": "Current title",
                        "chinese_category": MALICIOUS,
                        "proposed_name": "Предложенное название",
                        "status": "awaiting_translation",
                    }
                ],
            }
            self._json(
                route,
                preview if self.candidate_get_status == 200 else {"error": "GET failed"},
                self.candidate_get_status,
            )
        elif parsed.path == "/api/control/scan":
            self._json(route, {"result": "scanned"})
        elif parsed.path in {
            "/api/stats",
            "/api/makeup",
            "/api/history",
            "/api/tasks/history",
        }:
            self._json(route, [])
        else:
            self._json(route, {"error": f"unexpected local request: {path}"}, 404)

    @staticmethod
    def _json(route: Route, body: object, status: int = 200) -> None:
        route.fulfill(
            status=status,
            content_type="application/json",
            body=json.dumps(body, ensure_ascii=False),
        )

    def api_requests(self, path: str) -> list[dict[str, Any]]:
        return [request for request in self.requests if request["path"].startswith(path)]


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", headless=True)
        yield browser
        browser.close()


@pytest.fixture
def open_ui(browser: Browser) -> Iterator[Callable[[LocalApi], Page]]:
    contexts = []

    def open_page(api: LocalApi) -> Page:
        context = browser.new_context()
        contexts.append(context)
        page = context.new_page()
        page.route("**/*", api.handle)
        page.goto("http://local.test/")
        expect(page.locator("#scan-account option")).to_have_count(2)
        return page

    yield open_page
    for context in contexts:
        context.close()


def select_target(page: Page) -> None:
    page.locator("#scan-account").select_option("1")
    expect(page.locator("#scan-shop option")).to_have_count(2)
    page.locator("#scan-shop").select_option("1")


def test_initial_load_and_candidate_click_requires_explicit_target(
    open_ui: Callable[[LocalApi], Page],
) -> None:
    api = LocalApi()
    page = open_ui(api)

    expect(page.locator("#scan-account")).to_contain_text("account-1")
    page.locator('[data-control="candidates"]').click()

    expect(page.locator("#output")).to_have_text("请先选择账号和店铺")
    assert api.api_requests("/api/control/candidates") == []
    assert api.api_requests("/api/candidates") == []
    assert api.outside_requests == []


def test_candidate_post_precedes_preview_and_renders_untrusted_fields_as_text(
    open_ui: Callable[[LocalApi], Page],
) -> None:
    api = LocalApi()
    page = open_ui(api)
    select_target(page)

    page.locator('[data-control="candidates"]').click()
    expect(page.locator("#candidate-tasks tbody tr")).to_have_count(1)

    candidate_requests = [
        request
        for request in api.requests
        if request["path"].startswith("/api/control/candidates")
        or request["path"].startswith("/api/candidates")
    ]
    assert candidate_requests == [
        {
            "method": "POST",
            "path": "/api/control/candidates",
            "body": {"mode": "candidate", "account_id": 1, "shop_id": 1},
        },
        {
            "method": "GET",
            "path": "/api/candidates?account_id=1&shop_id=1",
            "body": None,
        },
    ]
    expect(page.locator("#candidate-summary")).to_contain_text(MALICIOUS)
    expect(page.locator("#candidate-summary")).to_contain_text("Предложенное название")
    expect(page.locator("#candidate-summary")).to_contain_text("1")
    expect(page.locator("#candidate-tasks")).to_contain_text("41")
    expect(page.locator("#candidate-tasks")).to_contain_text("item-9")
    expect(page.locator("#candidate-tasks")).to_contain_text("Current title")
    expect(page.locator("#candidate-tasks")).to_contain_text(MALICIOUS)
    expect(page.locator("#candidate-tasks")).to_contain_text("Предложенное название")
    expect(page.locator("#candidate-tasks")).to_contain_text("awaiting_translation")
    assert page.locator("#candidate-summary img, #candidate-summary script").count() == 0
    assert page.locator("#candidate-tasks img, #candidate-tasks script").count() == 0
    assert page.evaluate("() => Boolean(window.domInjected || window.scriptInjected)") is False
    assert api.outside_requests == []


@pytest.mark.parametrize(
    ("post_status", "get_status", "expected_error", "expected_preview_requests"),
    [
        (500, 200, "POST failed", 0),
        (200, 500, "GET failed", 1),
    ],
)
def test_candidate_errors_restore_button_and_post_failure_stops_preview(
    open_ui: Callable[[LocalApi], Page],
    post_status: int,
    get_status: int,
    expected_error: str,
    expected_preview_requests: int,
) -> None:
    api = LocalApi(candidate_post_status=post_status, candidate_get_status=get_status)
    page = open_ui(api)
    select_target(page)

    page.locator('[data-control="candidates"]').click()

    expect(page.locator("#output")).to_contain_text(expected_error)
    expect(page.locator('[data-control="candidates"]')).to_be_enabled()
    assert len(api.api_requests("/api/candidates")) == expected_preview_requests
    assert api.outside_requests == []


def test_scan_and_refresh_keep_existing_request_contracts(
    open_ui: Callable[[LocalApi], Page],
) -> None:
    api = LocalApi()
    page = open_ui(api)
    select_target(page)

    page.locator('[data-control="scan"]').click()
    expect(page.locator("#output")).to_contain_text("scanned")
    page.locator("#refresh").click()
    expect(page.locator("#output")).to_contain_text('"tasks": []')

    assert api.api_requests("/api/control/scan") == [
        {
            "method": "POST",
            "path": "/api/control/scan",
            "body": {"mode": "scan", "account_id": 1, "shop_id": 1},
        }
    ]
    requested_paths = {request["path"] for request in api.requests}
    assert {
        "/api/accounts",
        "/api/accounts/1/shops",
        "/api/stats",
        "/api/makeup",
        "/api/history",
        "/api/tasks/history",
    }.issubset(requested_paths)
    assert api.outside_requests == []


def test_candidate_ui_has_no_submission_control_or_request(
    open_ui: Callable[[LocalApi], Page],
) -> None:
    api = LocalApi()
    page = open_ui(api)
    select_target(page)
    page.locator('[data-control="candidates"]').click()
    expect(page.locator("#candidate-tasks tbody tr")).to_have_count(1)

    forbidden = ("approval", "ready", "repair", "submit")
    controls = page.locator("[data-control]").evaluate_all(
        "elements => elements.map(element => element.dataset.control)"
    )
    assert set(controls).isdisjoint(forbidden)
    assert all(
        not any(name in request["path"].lower() for name in forbidden)
        for request in api.requests
    )
    assert api.outside_requests == []

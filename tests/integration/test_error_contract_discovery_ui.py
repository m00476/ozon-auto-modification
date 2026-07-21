import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from playwright.sync_api import Route, expect, sync_playwright

ROOT = Path(__file__).parents[2]
INDEX_HTML = ROOT / "src" / "ozon_repair" / "web" / "templates" / "index.html"
APP_JS = ROOT / "src" / "ozon_repair" / "web" / "static" / "app.js"
STYLES_CSS = ROOT / "src" / "ozon_repair" / "web" / "static" / "styles.css"
MALICIOUS = '<img src=x onerror="window.contractInjected=true">'
LONG_TEXT = "名称 " + "很长的人工核对文字" * 80


def _detail() -> dict[str, object]:
    return {
        "run": {
            "id": 17,
            "state": "validated",
            "stage": "finished",
            "requested_samples": 30,
            "observed_response_count": 31,
            "candidate_count": 30,
            "valid_sample_count": 30,
            "matched_count": 29,
            "mismatch_count": 1,
            "missing_count": 0,
            "contract_method": "POST",
            "contract_path": "/api/products/list",
            "response_field_path": "$.errors[0].message",
            "blocked_request_method": "POST",
            "blocked_request_path": "/api/example",
            "error_message": MALICIOUS,
        },
        "samples": [
            {
                "sample_order": 1,
                "item_id": "5481494754",
                "offer_id": "CJB2731A3@#839",
                "response_method": "POST",
                "response_path": "/api/products/list",
                "response_field_path": "$.errors[0].message",
                "interface_error_text": MALICIOUS,
                "page_error_text": None,
                "comparison_result": "page_missing",
                "contains_title_keyword": True,
                "error_code": "name_error",
                "attribute_id": "4180",
                "error_field": "name",
                "interface_text_sha256": "not-presented",
                "page_text_sha256": "not-presented",
            },
            {
                "sample_order": 2,
                "item_id": "5481494755",
                "offer_id": "LONG-OFFER",
                "interface_error_text": LONG_TEXT,
                "page_error_text": LONG_TEXT,
                "comparison_result": "matched",
            },
        ],
    }


def _serve(route: Route, requests: list[dict[str, Any]]) -> None:
    request = route.request
    path = urlparse(request.url).path
    body = request.post_data_json if request.post_data else None
    requests.append({"method": request.method, "path": path, "body": body})
    if path == "/":
        html = INDEX_HTML.read_text(encoding="utf-8").replace(
            "{{ csrf_token }}", "contract-ui-csrf"
        )
        route.fulfill(status=200, content_type="text/html", body=html)
    elif path == "/static/app.js":
        route.fulfill(
            status=200,
            content_type="application/javascript",
            body=APP_JS.read_text(encoding="utf-8"),
        )
    elif path == "/static/styles.css":
        route.fulfill(
            status=200,
            content_type="text/css",
            body=STYLES_CSS.read_text(encoding="utf-8"),
        )
    elif path == "/api/accounts":
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps([{"id": 1, "account_code": "account-1"}]),
        )
    elif path == "/api/accounts/1/shops":
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps([{"id": 1, "display_name": "Ozon-839"}]),
        )
    elif path == "/api/error-contract-discoveries" and request.method == "POST":
        route.fulfill(
            status=202,
            content_type="application/json",
            body=json.dumps(
                {
                    "run": {
                        "id": 17,
                        "state": "running",
                        "stage": "listening",
                        "observed_response_count": 0,
                        "candidate_count": 0,
                        "valid_sample_count": 0,
                    },
                    "samples": [],
                }
            ),
        )
    elif path == "/api/error-contract-discoveries/17":
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(_detail(), ensure_ascii=False),
        )
    else:
        route.fulfill(
            status=404,
            content_type="application/json",
            body=json.dumps({"error": f"unexpected request {path}"}),
        )


def test_discovery_region_order_copy_and_buttons_are_unambiguous() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")

    shadow = html.index('class="seller-api-shadow"')
    discovery = html.index('data-error-contract-discovery="start"')
    candidates = html.index('class="candidate-preview"')
    assert shadow < discovery < candidates
    assert "页面错误契约发现（只读）" in html
    assert "不修改" in html
    assert "不提交" in html
    assert "固定 30 个样本" in html

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(html.replace("{{ csrf_token }}", "test-csrf"))
        section = page.locator('[data-error-contract-discovery="region"]')
        buttons = section.locator("button")
        expect(buttons).to_have_count(1)
        expect(buttons).to_have_attribute("type", "button")
        expect(buttons).to_have_text("开始页面契约发现（只读，30 个）")
        button_text = buttons.inner_text().casefold()
        for forbidden in (
            "candidate",
            "approve",
            "save",
            "submit",
            "retry",
            "候选",
            "批准",
            "保存",
            "提交",
            "重试",
            "кандидат",
            "одобр",
            "сохран",
            "отправ",
            "повтор",
        ):
            assert forbidden not in button_text
        expect(page.locator("#error-contract-status")).to_have_attribute(
            "aria-live", "polite"
        )
        expect(page.locator("#error-contract-summary")).to_have_attribute(
            "aria-live", "polite"
        )
        expect(page.locator("#error-contract-samples")).to_have_attribute(
            "aria-live", "polite"
        )
        browser.close()


def test_discovery_posts_fixed_target_and_renders_only_safe_text_fields() -> None:
    requests: list[dict[str, Any]] = []
    confirmations: list[str] = []

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.route("**/*", lambda route: _serve(route, requests))
        page.on(
            "dialog",
            lambda dialog: (confirmations.append(dialog.message), dialog.accept()),
        )
        page.goto("http://local.test/")
        page.select_option("#scan-account", "1")
        expect(page.locator("#scan-shop option")).to_have_count(2)
        page.select_option("#scan-shop", "1")

        page.locator('[data-error-contract-discovery="start"]').click()

        expect(page.locator("#error-contract-status")).to_contain_text("validated")
        expect(page.locator("#error-contract-summary")).to_contain_text("POST")
        expect(page.locator("#error-contract-summary")).to_contain_text(
            "/api/products/list"
        )
        expect(page.locator("#error-contract-summary")).to_contain_text(
            "$.errors[0].message"
        )
        expect(page.locator("#error-contract-summary")).to_contain_text("29")
        expect(page.locator("#error-contract-summary")).to_contain_text(
            "被阻断请求"
        )
        expect(page.locator("#error-contract-summary")).to_contain_text(
            "POST /api/example"
        )
        assert page.locator("#error-contract-summary a").count() == 0
        expect(page.locator("#error-contract-samples")).to_contain_text(MALICIOUS)
        expect(page.locator("#error-contract-samples")).to_contain_text(LONG_TEXT)
        expect(page.locator("#error-contract-samples")).to_contain_text(
            "页面未显示对应错误"
        )
        expect(page.locator("#error-contract-samples")).to_contain_text(
            "CJB2731A3@#839"
        )
        assert page.evaluate("Boolean(window.contractInjected)") is False
        assert "innerHTML" not in APP_JS.read_text(encoding="utf-8")
        visible = page.locator('[data-error-contract-discovery="region"]').inner_text()
        assert "not-presented" not in visible
        assert "error_message" not in visible

        malicious_detail = _detail()
        malicious_detail["run"]["blocked_request_path"] = MALICIOUS  # type: ignore[index]
        page.evaluate("detail => renderErrorContractDiscovery(detail)", malicious_detail)
        expect(page.locator("#error-contract-summary")).to_contain_text(MALICIOUS)
        assert page.evaluate("Boolean(window.contractInjected)") is False

        no_diagnostic = _detail()
        no_diagnostic["run"]["blocked_request_method"] = None  # type: ignore[index]
        no_diagnostic["run"]["blocked_request_path"] = None  # type: ignore[index]
        page.evaluate("detail => renderErrorContractDiscovery(detail)", no_diagnostic)
        expect(page.locator("#error-contract-summary")).not_to_contain_text(
            "被阻断请求"
        )
        browser.close()

    assert len(confirmations) == 1
    assert "不修改" in confirmations[0]
    assert "不提交" in confirmations[0]
    assert "固定 30 个样本" in confirmations[0]

    discovery_requests = [
        request
        for request in requests
        if request["path"] == "/api/error-contract-discoveries"
    ]
    assert discovery_requests == [
        {
            "method": "POST",
            "path": "/api/error-contract-discoveries",
            "body": {
                "account_id": 1,
                "shop_id": 1,
                "requested_samples": 30,
                "confirmed": True,
            },
        }
    ]


def test_discovery_disables_only_its_button_and_clears_on_target_change() -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        requests: list[dict[str, Any]] = []
        pending_discoveries: list[Route] = []
        page_errors: list[str] = []

        def handle(route: Route) -> None:
            if urlparse(route.request.url).path == "/api/error-contract-discoveries":
                pending_discoveries.append(route)
                return
            _serve(route, requests)

        page.route("**/*", handle)
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.on("dialog", lambda dialog: dialog.accept())
        page.goto("http://local.test/")
        page.select_option("#scan-account", "1")
        expect(page.locator("#scan-shop option")).to_have_count(2)
        page.select_option("#scan-shop", "1")

        discovery = page.locator('[data-error-contract-discovery="start"]')
        discovery.click()
        expect(discovery).to_be_disabled()
        assert len(pending_discoveries) == 1
        expect(page.locator('[data-seller-api-shadow="scan"]')).to_be_enabled()
        expect(page.locator('[data-control="candidates"]')).to_be_enabled()

        page.select_option("#scan-shop", "")
        expect(page.locator("#error-contract-status")).to_contain_text("已切换")
        expect(discovery).to_be_enabled()

        pending_discoveries[0].fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(_detail(), ensure_ascii=False),
        )
        expect(discovery).to_be_enabled()
        expect(page.locator("#error-contract-status")).to_contain_text("已切换")
        expect(page.locator("#error-contract-summary")).not_to_contain_text(
            "/api/products/list"
        )
        expect(page.locator("#error-contract-samples")).to_contain_text("尚无")
        expect(page.locator("#error-contract-samples")).not_to_contain_text(MALICIOUS)
        assert page_errors == []
        browser.close()


def test_discovery_polls_progress_until_terminal_without_blocking_post() -> None:
    requests: list[dict[str, Any]] = []
    poll_count = 0

    def handle(route: Route) -> None:
        nonlocal poll_count
        path = urlparse(route.request.url).path
        if path == "/api/error-contract-discoveries" and route.request.method == "POST":
            requests.append({"method": "POST", "path": path})
            route.fulfill(
                status=202,
                content_type="application/json",
                body=json.dumps({
                    "run": {"id": 17, "state": "running", "stage": "listening",
                            "observed_response_count": 1, "candidate_count": 0,
                            "valid_sample_count": 0},
                    "samples": [],
                }),
            )
            return
        if path == "/api/error-contract-discoveries/17":
            poll_count += 1
            if poll_count == 1:
                run = {"id": 17, "state": "running", "stage": "filtering",
                       "observed_response_count": 3, "candidate_count": 8,
                       "valid_sample_count": 0}
            elif poll_count == 2:
                run = {"id": 17, "state": "running", "stage": "page_comparison",
                       "observed_response_count": 5, "candidate_count": 30,
                       "valid_sample_count": 12, "matched_count": 12,
                       "mismatch_count": 0, "missing_count": 0}
            else:
                terminal = _detail()
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps(terminal, ensure_ascii=False))
                return
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"run": run, "samples": []}))
            return
        _serve(route, requests)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.route("**/*", handle)
        page.on("dialog", lambda dialog: dialog.accept())
        page.goto("http://local.test/")
        page.select_option("#scan-account", "1")
        expect(page.locator("#scan-shop option")).to_have_count(2)
        page.select_option("#scan-shop", "1")
        button = page.locator('[data-error-contract-discovery="start"]')
        button.click()

        expect(page.locator("#error-contract-status")).to_contain_text("监听")
        expect(button).to_be_disabled()
        expect(page.locator("#error-contract-status")).to_contain_text("筛选", timeout=2500)
        expect(page.locator("#error-contract-status")).to_contain_text("页面对照", timeout=2500)
        expect(page.locator("#error-contract-summary")).to_contain_text("12/30")
        expect(page.locator("#error-contract-status")).to_contain_text("validated", timeout=2500)
        expect(button).to_be_enabled()
        browser.close()

    assert poll_count == 3


def test_target_change_invalidates_an_inflight_old_poll_response() -> None:
    pending_gets: list[Route] = []
    requests: list[dict[str, Any]] = []

    def handle(route: Route) -> None:
        path = urlparse(route.request.url).path
        if path == "/api/error-contract-discoveries" and route.request.method == "POST":
            route.fulfill(status=202, content_type="application/json", body=json.dumps({
                "run": {"id": 17, "state": "running", "stage": "listening",
                        "observed_response_count": 0, "candidate_count": 0,
                        "valid_sample_count": 0}, "samples": []}))
            return
        if path == "/api/error-contract-discoveries/17":
            pending_gets.append(route)
            return
        _serve(route, requests)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.route("**/*", handle)
        page.on("dialog", lambda dialog: dialog.accept())
        page.goto("http://local.test/")
        page.select_option("#scan-account", "1")
        expect(page.locator("#scan-shop option")).to_have_count(2)
        page.select_option("#scan-shop", "1")
        button = page.locator('[data-error-contract-discovery="start"]')
        button.click()
        expect(page.locator("#error-contract-status")).to_contain_text("监听")
        for _ in range(30):
            if pending_gets:
                break
            page.wait_for_timeout(50)
        assert len(pending_gets) == 1

        page.select_option("#scan-shop", "")
        expect(page.locator("#error-contract-status")).to_contain_text("已切换")
        expect(button).to_be_enabled()
        pending_gets[0].fulfill(status=200, content_type="application/json",
                                body=json.dumps(_detail(), ensure_ascii=False))
        page.wait_for_timeout(100)
        expect(page.locator("#error-contract-status")).to_contain_text("已切换")
        expect(page.locator("#error-contract-summary")).not_to_contain_text(
            "/api/products/list"
        )
        browser.close()


def test_poll_network_error_stops_safely_and_restores_button() -> None:
    requests: list[dict[str, Any]] = []

    def handle(route: Route) -> None:
        path = urlparse(route.request.url).path
        if path == "/api/error-contract-discoveries" and route.request.method == "POST":
            route.fulfill(status=202, content_type="application/json", body=json.dumps({
                "run": {"id": 17, "state": "running", "stage": "listening",
                        "observed_response_count": 0, "candidate_count": 0,
                        "valid_sample_count": 0}, "samples": []}))
            return
        if path == "/api/error-contract-discoveries/17":
            route.fulfill(status=503, content_type="application/json",
                          body=json.dumps({"error": "temporary"}))
            return
        _serve(route, requests)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.route("**/*", handle)
        page.on("dialog", lambda dialog: dialog.accept())
        page.goto("http://local.test/")
        page.select_option("#scan-account", "1")
        expect(page.locator("#scan-shop option")).to_have_count(2)
        page.select_option("#scan-shop", "1")
        button = page.locator('[data-error-contract-discovery="start"]')
        button.click()

        expect(page.locator("#error-contract-status")).to_contain_text(
            "进度读取失败", timeout=2500
        )
        expect(button).to_be_enabled()
        browser.close()

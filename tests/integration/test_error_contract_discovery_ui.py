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


def _detail() -> dict[str, object]:
    return {
        "run": {
            "id": 17,
            "state": "validated",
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
                "comparison_result": MALICIOUS,
                "contains_title_keyword": True,
                "error_code": "name_error",
                "attribute_id": "4180",
                "error_field": "name",
                "interface_text_sha256": "not-presented",
                "page_text_sha256": "not-presented",
            }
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
    elif path == "/api/error-contract-discoveries":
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
        expect(page.locator("#error-contract-samples")).to_contain_text(MALICIOUS)
        assert page.evaluate("Boolean(window.contractInjected)") is False
        visible = page.locator('[data-error-contract-discovery="region"]').inner_text()
        assert "not-presented" not in visible
        assert "error_message" not in visible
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
        page.route("**/*", lambda route: _serve(route, requests))
        page.on("dialog", lambda dialog: dialog.accept())
        page.goto("http://local.test/")
        page.select_option("#scan-account", "1")
        expect(page.locator("#scan-shop option")).to_have_count(2)
        page.select_option("#scan-shop", "1")

        page.evaluate(
            """
            () => {
              const originalFetch = window.fetch;
              window.releaseDiscovery = null;
              window.fetch = (path, options) => {
                if (String(path) === '/api/error-contract-discoveries') {
                  return new Promise(resolve => {
                    window.releaseDiscovery = () => resolve(new Response(
                      JSON.stringify({run:{id:17,state:'validated'},samples:[]}),
                      {status:200,headers:{'Content-Type':'application/json'}}
                    ));
                  });
                }
                return originalFetch(path, options);
              };
            }
            """
        )
        discovery = page.locator('[data-error-contract-discovery="start"]')
        discovery.click()
        expect(discovery).to_be_disabled()
        expect(page.locator('[data-seller-api-shadow="scan"]')).to_be_enabled()
        expect(page.locator('[data-control="candidates"]')).to_be_enabled()
        page.evaluate("window.releaseDiscovery()")
        expect(discovery).to_be_enabled()
        expect(page.locator("#error-contract-status")).to_contain_text("validated")

        page.select_option("#scan-shop", "")
        expect(page.locator("#error-contract-status")).to_contain_text("已切换")
        expect(page.locator("#error-contract-summary")).not_to_contain_text("validated")
        expect(page.locator("#error-contract-samples")).to_contain_text("尚无")
        browser.close()

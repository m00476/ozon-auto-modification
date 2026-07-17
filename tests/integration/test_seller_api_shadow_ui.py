import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from playwright.sync_api import Route, expect, sync_playwright

ROOT = Path(__file__).parents[2]
INDEX_HTML = ROOT / "src" / "ozon_repair" / "web" / "templates" / "index.html"
APP_JS = ROOT / "src" / "ozon_repair" / "web" / "static" / "app.js"
STYLES_CSS = ROOT / "src" / "ozon_repair" / "web" / "static" / "styles.css"
MALICIOUS = '<img src=x onerror="window.domInjected=true">'


def test_shadow_button_posts_explicit_target_and_renders_as_text() -> None:
    requests: list[dict[str, Any]] = []

    def handle(route: Route) -> None:
        request = route.request
        parsed = urlparse(request.url)
        path = parsed.path
        body = request.post_data_json if request.post_data else None
        requests.append({"method": request.method, "path": path, "body": body})
        if path == "/":
            html = INDEX_HTML.read_text(encoding="utf-8").replace(
                "{{ csrf_token }}", "shadow-ui-csrf"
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
        elif path == "/api/seller-api-shadow-scans":
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {
                        "run": {
                            "id": 9,
                            "state": "completed",
                            "list_item_count": 2,
                            "info_item_count": 2,
                            "explicit_error_item_count": 1,
                            "status_fallback_item_count": 1,
                            "total_error_count": 1,
                            "has_next_page": True,
                        },
                        "products": [
                            {
                                "product_id": "product-1",
                                "offer_id": "offer-1",
                                "error_source": "errors",
                            }
                        ],
                        "errors": [
                            {
                                "product_id": "product-1",
                                "source": "errors",
                                "code": "name_error",
                                "field": "name",
                                "message": MALICIOUS,
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
            )
        else:
            route.fulfill(
                status=404,
                content_type="application/json",
                body=json.dumps({"error": f"unexpected request {path}"}),
            )

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.route("**/*", handle)
        page.on("dialog", lambda dialog: dialog.accept())
        page.goto("http://local.test/")
        expect(page.locator("#scan-account option")).to_have_count(2)
        page.select_option("#scan-account", "1")
        expect(page.locator("#scan-shop option")).to_have_count(2)
        page.select_option("#scan-shop", "1")

        page.locator('[data-seller-api-shadow="scan"]').click()

        expect(page.locator("#seller-api-shadow-status")).to_contain_text("completed")
        expect(page.locator("#seller-api-shadow-errors")).to_contain_text(MALICIOUS)
        assert page.evaluate("Boolean(window.domInjected)") is False
        browser.close()

    shadow_requests = [
        request
        for request in requests
        if request["path"] == "/api/seller-api-shadow-scans"
    ]
    assert shadow_requests == [
        {
            "method": "POST",
            "path": "/api/seller-api-shadow-scans",
            "body": {
                "account_id": 1,
                "shop_id": 1,
                "limit": 100,
                "confirmed": True,
            },
        }
    ]

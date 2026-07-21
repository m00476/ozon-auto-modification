import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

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
    defer_candidate_post: bool = False
    defer_candidate_get: bool = False
    defer_review_prepare: bool = False
    submission_enabled: bool = False
    real_contract_diagnostic: bool = False
    current_review: dict[str, object] | None = None
    deferred_current_review_shops: set[int] = field(default_factory=set)
    deferred_shop_accounts: set[int] = field(default_factory=set)
    requests: list[dict[str, Any]] = field(default_factory=list)
    outside_requests: list[str] = field(default_factory=list)
    pending_candidate_posts: list[Route] = field(default_factory=list)
    pending_candidate_gets: list[Route] = field(default_factory=list)
    pending_review_prepares: list[Route] = field(default_factory=list)
    pending_current_reviews: dict[int, list[Route]] = field(default_factory=dict)
    pending_shop_requests: dict[int, list[Route]] = field(default_factory=dict)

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
            html = html.replace(
                "{{ 'true' if submission_enabled else 'false' }}",
                str(self.submission_enabled).lower(),
            ).replace(
                "{{ 'true' if real_contract_diagnostic else 'false' }}",
                str(self.real_contract_diagnostic).lower(),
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
            self._json(
                route,
                [
                    {"id": 1, "account_code": "account-1"},
                    {"id": 2, "account_code": "account-2"},
                ],
            )
        elif parsed.path in {"/api/accounts/1/shops", "/api/accounts/2/shops"}:
            account_id = int(parsed.path.split("/")[3])
            if account_id in self.deferred_shop_accounts:
                self.pending_shop_requests.setdefault(account_id, []).append(route)
            else:
                self.fulfill_shops(account_id, route)
        elif parsed.path == "/api/control/candidates":
            if self.defer_candidate_post:
                self.pending_candidate_posts.append(route)
            else:
                self.fulfill_candidate_post(route)
        elif parsed.path == "/api/candidates":
            if self.defer_candidate_get:
                self.pending_candidate_gets.append(route)
            else:
                self.fulfill_candidate_get(route)
        elif parsed.path == "/api/candidate-reviews/prepare":
            if self.defer_review_prepare:
                self.pending_review_prepares.append(route)
            else:
                self.fulfill_review_prepare(route)
        elif parsed.path == "/api/candidate-reviews/current":
            shop_id = int(parse_qs(parsed.query)["shop_id"][0])
            if shop_id in self.deferred_current_review_shops:
                self.pending_current_reviews.setdefault(shop_id, []).append(route)
            else:
                self._json(route, self.current_review)
        elif parsed.path == "/api/candidate-reviews/17/approve":
            self._json(
                route,
                {
                    "batch_id": 17,
                    "status": "approved",
                    "approved_tasks": 64,
                    "reviewer_name": body["reviewer_name"],
                    "approved_at": "2026-07-15T12:00:00+00:00",
                    "samples": self.review_samples(confirmed=True),
                },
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

    def fulfill_candidate_post(self, route: Route | None = None) -> None:
        pending = route or self.pending_candidate_posts.pop(0)
        self._json(
            pending,
            {"tasks": 1} if self.candidate_post_status == 200 else {"error": "POST failed"},
            self.candidate_post_status,
        )

    def fulfill_candidate_get(self, route: Route | None = None) -> None:
        pending = route or self.pending_candidate_gets.pop(0)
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
            pending,
            preview if self.candidate_get_status == 200 else {"error": "GET failed"},
            self.candidate_get_status,
        )

    @staticmethod
    def review_samples(*, confirmed: bool = False) -> list[dict[str, object]]:
        return [
            {
                "task_id": 100 + index,
                "item_id": f"item-{100 + index}",
                "current_name": f"Current {index}",
                "chinese_category": MALICIOUS if index == 0 else f"类目-{index}",
                "proposed_name": f"Название {index}",
                "sample_order": index + 1,
                "confirmed_at": "2026-07-15T12:00:00+00:00" if confirmed else None,
            }
            for index in range(11)
        ]

    def fulfill_review_prepare(self, route: Route | None = None) -> None:
        pending = route or self.pending_review_prepares.pop(0)
        self._json(
            pending,
            {
                "batch_id": 17,
                "status": "pending",
                "task_count": 64,
                "vocabulary_version": "manual-v1",
                "sample_policy_version": "category-spread-v1",
                "candidate_digest": "a" * 64,
                "reviewer_name": None,
                "approved_at": None,
                "samples": self.review_samples(),
            },
        )

    def fulfill_current_review(
        self, shop_id: int, review: dict[str, object] | None = None
    ) -> None:
        pending = self.pending_current_reviews[shop_id].pop(0)
        self._json(pending, self.current_review if review is None else review)

    def approved_review(self) -> dict[str, object]:
        return {
            "batch_id": 17,
            "status": "approved",
            "task_count": 64,
            "vocabulary_version": "manual-v1",
            "sample_policy_version": "category-spread-v1",
            "candidate_digest": "a" * 64,
            "reviewer_name": "employee-17",
            "approved_at": "2026-07-15T12:00:00+00:00",
            "samples": self.review_samples(confirmed=True),
        }

    def fulfill_shops(self, account_id: int, route: Route | None = None) -> None:
        pending = route or self.pending_shop_requests[account_id].pop(0)
        shops = (
            [
                {"id": 1, "display_name": "shop-1"},
                {"id": 2, "display_name": "shop-2"},
            ]
            if account_id == 1
            else [{"id": 3, "display_name": "shop-3"}]
        )
        self._json(pending, shops)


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
        expect(page.locator("#scan-account option")).to_have_count(3)
        return page

    yield open_page
    for context in contexts:
        context.close()


def select_target(page: Page) -> None:
    page.locator("#scan-account").select_option("1")
    expect(page.locator("#scan-shop option")).to_have_count(3)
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


def test_switching_target_clears_rendered_candidate_preview(
    open_ui: Callable[[LocalApi], Page],
) -> None:
    api = LocalApi()
    page = open_ui(api)
    select_target(page)
    page.locator('[data-control="candidates"]').click()
    expect(page.locator("#candidate-tasks tbody tr")).to_have_count(1)

    page.locator("#scan-shop").select_option("2")

    expect(page.locator("#candidate-summary tbody tr")).to_have_count(0)
    expect(page.locator("#candidate-tasks tbody tr")).to_have_count(0)
    expect(page.locator("#candidate-summary")).not_to_contain_text(MALICIOUS)
    expect(page.locator("#candidate-tasks")).not_to_contain_text("item-9")


def test_switch_during_candidate_post_never_requests_or_renders_stale_preview(
    open_ui: Callable[[LocalApi], Page],
) -> None:
    api = LocalApi(defer_candidate_post=True)
    page = open_ui(api)
    select_target(page)

    with page.expect_request("**/api/control/candidates"):
        page.locator('[data-control="candidates"]').click()
    expect(page.locator('[data-control="candidates"]')).to_be_disabled()
    assert len(api.pending_candidate_posts) == 1

    page.locator("#scan-shop").select_option("2")
    api.fulfill_candidate_post()

    expect(page.locator('[data-control="candidates"]')).to_be_enabled()
    assert api.api_requests("/api/candidates") == []
    expect(page.locator("#candidate-summary tbody tr")).to_have_count(0)
    expect(page.locator("#candidate-tasks tbody tr")).to_have_count(0)


def test_switch_during_candidate_get_discards_stale_response(
    open_ui: Callable[[LocalApi], Page],
) -> None:
    api = LocalApi(defer_candidate_get=True)
    page = open_ui(api)
    select_target(page)

    with page.expect_request("**/api/candidates?account_id=1&shop_id=1"):
        page.locator('[data-control="candidates"]').click()
    expect(page.locator('[data-control="candidates"]')).to_be_disabled()
    assert len(api.pending_candidate_gets) == 1

    page.locator("#scan-account").select_option("2")
    expect(page.locator("#scan-shop option")).to_have_count(2)
    api.fulfill_candidate_get()

    expect(page.locator('[data-control="candidates"]')).to_be_enabled()
    expect(page.locator("#candidate-summary tbody tr")).to_have_count(0)
    expect(page.locator("#candidate-tasks tbody tr")).to_have_count(0)
    expect(page.locator("#candidate-summary")).not_to_contain_text(MALICIOUS)
    expect(page.locator("#candidate-tasks")).not_to_contain_text("item-9")


def test_delayed_old_account_shops_never_append_after_new_account_shops(
    open_ui: Callable[[LocalApi], Page],
) -> None:
    api = LocalApi(deferred_shop_accounts={1, 2})
    page = open_ui(api)

    page.locator("#scan-account").select_option("1")
    expect(page.locator("#scan-shop option")).to_have_count(1)
    assert len(api.pending_shop_requests[1]) == 1

    page.locator("#scan-account").select_option("2")
    expect(page.locator("#scan-shop option")).to_have_count(1)
    assert len(api.pending_shop_requests[2]) == 1

    api.fulfill_shops(2)
    expect(page.locator("#scan-shop option")).to_have_count(2)
    expect(page.locator("#scan-shop")).to_contain_text("shop-3")

    api.fulfill_shops(1)
    expect(page.locator("#scan-shop option")).to_have_count(2)
    expect(page.locator("#scan-shop")).to_contain_text("shop-3")
    expect(page.locator("#scan-shop")).not_to_contain_text("shop-1")
    expect(page.locator("#scan-shop")).not_to_contain_text("shop-2")
    assert api.outside_requests == []


def test_review_requires_target_all_samples_reviewer_and_confirmation(
    open_ui: Callable[[LocalApi], Page],
) -> None:
    api = LocalApi()
    page = open_ui(api)

    page.locator('[data-review="prepare"]').click()
    expect(page.locator("#output")).to_have_text("请先选择账号和店铺")
    assert api.api_requests("/api/candidate-reviews") == []

    select_target(page)
    page.locator('[data-review="prepare"]').click()
    expect(page.locator("#review-samples tbody tr")).to_have_count(11)
    expect(page.locator('[data-review="approve"]')).to_be_disabled()
    expect(page.locator("#review-samples")).to_contain_text(MALICIOUS)
    assert page.locator("#review-samples img, #review-samples script").count() == 0
    assert page.evaluate("() => Boolean(window.domInjected || window.scriptInjected)") is False

    page.locator("#reviewer-name").fill("员工-17")
    expect(page.locator('[data-review="approve"]')).to_be_disabled()
    boxes = page.locator('input[data-review-sample]')
    for index in range(boxes.count()):
        boxes.nth(index).check()
    expect(page.locator('[data-review="approve"]')).to_be_enabled()
    assert page.evaluate("() => localStorage.getItem('ozon-reviewer-name-v1')") == "员工-17"

    page.once("dialog", lambda dialog: dialog.dismiss())
    page.locator('[data-review="approve"]').click()
    assert api.api_requests("/api/candidate-reviews/17/approve") == []

    page.once("dialog", lambda dialog: dialog.accept())
    page.locator('[data-review="approve"]').click()
    expect(page.locator("#review-status")).to_contain_text("ready=64")
    approvals = api.api_requests("/api/candidate-reviews/17/approve")
    assert approvals == [
        {
            "method": "POST",
            "path": "/api/candidate-reviews/17/approve",
            "body": {
                "account_id": 1,
                "shop_id": 1,
                "reviewer_name": "员工-17",
                "confirmed_sample_ids": list(range(100, 111)),
                "confirmed": True,
            },
        }
    ]
    assert api.outside_requests == []


def test_selecting_shop_restores_approved_review_and_enables_pilot_preview(
    open_ui: Callable[[LocalApi], Page],
) -> None:
    api = LocalApi(submission_enabled=True, real_contract_diagnostic=True)
    api.current_review = api.approved_review()
    page = open_ui(api)

    select_target(page)

    expect(page.locator("#review-status")).to_contain_text("ready=64")
    expect(page.locator('[data-submission="preview-three-item-pilot"]')).to_be_enabled()
    requests = api.api_requests("/api/candidate-reviews/current")
    assert requests == [
        {
            "method": "GET",
            "path": "/api/candidate-reviews/current?account_id=1&shop_id=1",
            "body": None,
        }
    ]
    assert api.outside_requests == []


def test_delayed_current_review_for_old_shop_is_discarded(
    open_ui: Callable[[LocalApi], Page],
) -> None:
    api = LocalApi(deferred_current_review_shops={1})
    page = open_ui(api)
    page.locator("#scan-account").select_option("1")
    expect(page.locator("#scan-shop option")).to_have_count(3)
    with page.expect_request(
        "**/api/candidate-reviews/current?account_id=1&shop_id=1"
    ):
        page.locator("#scan-shop").select_option("1")
    expect(page.locator("#review-status")).to_have_text(
        "正在恢复当前店铺的审核批次…"
    )
    assert len(api.pending_current_reviews[1]) == 1

    page.locator("#scan-shop").select_option("2")
    api.fulfill_current_review(1, api.approved_review())

    expect(page.locator("#review-samples tbody tr")).to_have_count(0)
    expect(page.locator('[data-submission="preview-three-item-pilot"]')).to_be_disabled()
    assert api.outside_requests == []


def test_switch_target_clears_review_and_discards_delayed_prepare(
    open_ui: Callable[[LocalApi], Page],
) -> None:
    api = LocalApi(defer_review_prepare=True)
    page = open_ui(api)
    select_target(page)

    with page.expect_request("**/api/candidate-reviews/prepare"):
        page.locator('[data-review="prepare"]').click()
    assert len(api.pending_review_prepares) == 1

    page.locator("#scan-shop").select_option("2")
    api.fulfill_review_prepare()

    expect(page.locator("#review-samples tbody tr")).to_have_count(0)
    expect(page.locator("#review-status")).to_contain_text("暂无审核批次")
    expect(page.locator('[data-review="approve"]')).to_be_disabled()
    assert api.outside_requests == []


def test_rapid_candidate_requests_only_allow_latest_generation_to_render(
    open_ui: Callable[[LocalApi], Page],
) -> None:
    api = LocalApi(defer_candidate_post=True)
    page = open_ui(api)
    select_target(page)

    page.evaluate(
        """() => {
            const button = document.querySelector('[data-control="candidates"]');
            void button.onclick();
            void button.onclick();
        }"""
    )
    expect(page.locator('[data-control="candidates"]')).to_be_disabled()
    assert len(api.pending_candidate_posts) == 2
    first, second = api.pending_candidate_posts
    api.pending_candidate_posts.clear()

    api.fulfill_candidate_post(second)
    expect(page.locator("#candidate-tasks tbody tr")).to_have_count(1)
    expect(page.locator('[data-control="candidates"]')).to_be_disabled()
    api.fulfill_candidate_post(first)

    expect(page.locator('[data-control="candidates"]')).to_be_enabled()
    assert len(api.api_requests("/api/candidates")) == 1
    expect(page.locator("#candidate-tasks")).to_contain_text("item-9")


@pytest.mark.parametrize(("post_status", "get_status"), [(500, 200), (200, 500)])
def test_candidate_failure_clears_previous_preview_and_restores_button(
    open_ui: Callable[[LocalApi], Page],
    post_status: int,
    get_status: int,
) -> None:
    api = LocalApi()
    page = open_ui(api)
    select_target(page)
    page.locator('[data-control="candidates"]').click()
    expect(page.locator("#candidate-tasks tbody tr")).to_have_count(1)
    previous_gets = len(api.api_requests("/api/candidates"))

    api.candidate_post_status = post_status
    api.candidate_get_status = get_status
    page.locator('[data-control="candidates"]').click()

    expect(page.locator('[data-control="candidates"]')).to_be_enabled()
    expect(page.locator("#candidate-summary tbody tr")).to_have_count(0)
    expect(page.locator("#candidate-tasks tbody tr")).to_have_count(0)
    expect(page.locator("#candidate-summary")).not_to_contain_text(MALICIOUS)
    expect(page.locator("#candidate-tasks")).not_to_contain_text("item-9")
    expected_new_gets = 0 if post_status != 200 else 1
    assert len(api.api_requests("/api/candidates")) == previous_gets + expected_new_gets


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

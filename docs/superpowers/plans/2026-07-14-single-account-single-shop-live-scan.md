# Single-Account Single-Shop Live Scan Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Connect one explicitly selected local account and shop to one supervised, first-page-only Ozon validation-error scan without translating, editing, or submitting products.

**Architecture:** Observe the Ozon Seller page's own `list-by-filter` POST to prove the active `company_id`, then reuse `PageFetchTransport`, `ProductScanner`, `ScanRunner`, and SQLite repositories. The web route passes an explicit account/shop target through the existing mutual-exclusion scheduler; all ambiguous login, ownership, company, or response states fail closed.

**Tech Stack:** Python 3.13, FastAPI, Playwright async API, SQLite, pytest/pytest-asyncio, Ruff, vanilla JavaScript.

---

## File map

- Create `src/ozon_repair/browser/company_observer.py`: observe and validate only the page-generated company request.
- Modify `src/ozon_repair/domain/models.py`: define the shared immutable `ScanTarget` value.
- Modify `src/ozon_repair/ozon/scanner.py`: add an explicit, reusable page-count limit while preserving unlimited default behavior.
- Modify `src/ozon_repair/orchestration/runner.py`: report distinct scanned error-product count in the summary.
- Create `src/ozon_repair/repositories/errors.py`: production persistence for `ProductError` snapshots.
- Modify `src/ozon_repair/web/services.py`: replace the production scan placeholder with a target-aware, read-only scan service.
- Modify `src/ozon_repair/orchestration/scheduler.py`: carry one explicit scan target through the existing lock.
- Modify `src/ozon_repair/main.py`: assemble the live service after Playwright starts and require account/shop IDs at the API boundary.
- Modify `src/ozon_repair/web/templates/index.html` and `src/ozon_repair/web/static/app.js`: explicit account/shop selection and supervised scan flow.
- Add focused unit/integration tests without deleting existing coverage.

### Task 1: Observe the page-generated company request

**Files:**
- Create: `src/ozon_repair/browser/company_observer.py`
- Create: `tests/unit/test_company_observer.py`

- [ ] **Step 1: Write the failing observer tests**

Create fakes exposing the documented Playwright `request.method`, `request.url`, and `request.post_data_json` properties plus `page.expect_request()` and `page.goto()` behavior. Cover successful extraction, unrelated requests, missing JSON, missing `company_id`, and timeout wrapping.

```python
@pytest.mark.asyncio
async def test_observer_reads_company_from_page_generated_list_request() -> None:
    page = FakeObserverPage(
        FakeRequest(
            method="POST",
            url="https://seller.ozon.ru/api/v1/products/list-by-filter",
            post_data_json={"company_id": "3258007", "limit": 100},
        )
    )

    observed = await ListRequestCompanyObserver(timeout_ms=500).observe(page)

    assert observed == "3258007"
    assert page.visited == [SELLER_ERROR_PRODUCTS_PAGE]
    assert page.saved_headers == []


@pytest.mark.asyncio
async def test_observer_fails_closed_when_company_is_missing() -> None:
    page = FakeObserverPage(
        FakeRequest(
            method="POST",
            url="https://seller.ozon.ru/api/v1/products/list-by-filter",
            post_data_json={"limit": 100},
        )
    )

    with pytest.raises(CompanyObservationFailed, match="company"):
        await ListRequestCompanyObserver(timeout_ms=500).observe(page)
```

- [ ] **Step 2: Run the tests and verify RED**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_company_observer.py -q -p no:cacheprovider --basetemp .pytest-observer-red
```

Expected: collection fails because `ozon_repair.browser.company_observer` does not exist.

- [ ] **Step 3: Implement the minimal observer**

Use Playwright's installed async API exactly as typed in `.venv/Lib/site-packages/playwright/async_api/_generated.py`: `page.expect_request(...)` and the `Request.post_data_json` property.

```python
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

SELLER_ERROR_PRODUCTS_PAGE = (
    "https://seller.ozon.ru/app/products/?filter=validation_state_fail"
)
_LIST_PATH = "/api/v1/products/list-by-filter"


class CompanyObservationFailed(RuntimeError):
    """The active seller company could not be proven from a page request."""


@dataclass(frozen=True)
class ListRequestCompanyObserver:
    timeout_ms: int = 30_000

    async def observe(self, page: Any) -> str:
        def matches(request: Any) -> bool:
            return (
                request.method == "POST"
                and urlparse(str(request.url)).path == _LIST_PATH
            )

        try:
            async with page.expect_request(matches, timeout=self.timeout_ms) as pending:
                await page.goto(SELLER_ERROR_PRODUCTS_PAGE, wait_until="domcontentloaded")
            request = await pending.value
        except Exception as exc:
            raise CompanyObservationFailed(
                "Ozon active company request was not observed"
            ) from exc

        body = request.post_data_json
        if not isinstance(body, dict) or not str(body.get("company_id") or ""):
            raise CompanyObservationFailed(
                "Ozon active company request did not contain company_id"
            )
        return str(body["company_id"])
```

Do not store headers or the full request body.

- [ ] **Step 4: Run the observer tests and verify GREEN**

Run the Step 2 command again. Expected: all observer tests pass.

- [ ] **Step 5: Commit Task 1**

```powershell
git add src/ozon_repair/browser/company_observer.py tests/unit/test_company_observer.py
git commit -m "feat: verify company from seller request"
```

### Task 2: Add an explicit first-page scanner limit

**Files:**
- Modify: `src/ozon_repair/ozon/scanner.py`
- Modify: `tests/unit/test_scanner.py`

- [ ] **Step 1: Write the failing single-page test**

```python
@pytest.mark.asyncio
async def test_scanner_page_limit_stops_before_following_cursor(fake_transport) -> None:
    fake_transport.queue_fixture("list_by_filter_page_1.json")
    fake_transport.queue_fixture("list_by_filter_page_2.json")

    products = [
        item
        async for item in ProductScanner(fake_transport, max_pages=1).scan(
            company_id="shop-1"
        )
    ]

    assert [item.item_id for item in products] == ["item-1"]
    assert len(fake_transport.requests) == 1
    assert fake_transport.requests[0]["limit"] == 100
```

Also add `test_scanner_rejects_non_positive_page_limit` asserting `ValueError` for `0` and `-1`.

- [ ] **Step 2: Run focused tests and verify RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_scanner.py -q -p no:cacheprovider --basetemp .pytest-scanner-red
```

Expected: `ProductScanner.__init__()` rejects the unknown `max_pages` argument.

- [ ] **Step 3: Implement the page limit without changing the default**

```python
class ProductScanner:
    def __init__(self, transport: OzonTransport, *, max_pages: int | None = None) -> None:
        if max_pages is not None and max_pages < 1:
            raise ValueError("max_pages must be positive")
        self._transport = transport
        self._max_pages = max_pages

    async def scan(self, *, company_id: str) -> AsyncIterator[ProductError]:
        cursor = ""
        seen_cursors: set[str] = set()
        pages_read = 0
        while True:
            response = await self._transport.post_list_by_filter(
                self._request_body(company_id=company_id, cursor=cursor),
                company_id=company_id,
            )
            pages_read += 1
            payload = self._payload(response)
            products = payload.get("products") or []
            if not products:
                return
            for product in products:
                self._verify_product_company(product, company_id)
                for error in self._parse_product(product):
                    yield error
            if self._max_pages is not None and pages_read >= self._max_pages:
                return
            next_cursor = str(payload.get("cursor") or "")
            if not next_cursor:
                return
            if next_cursor in seen_cursors:
                raise CursorLoopError("Ozon product scan returned a repeated cursor")
            seen_cursors.add(next_cursor)
            cursor = next_cursor
```

Preserve the existing `_request_body`, parsing, and company verification methods unchanged.

- [ ] **Step 4: Run all scanner tests**

Run the Step 2 command. Expected: existing pagination tests and new single-page tests all pass.

- [ ] **Step 5: Commit Task 2**

```powershell
git add src/ozon_repair/ozon/scanner.py tests/unit/test_scanner.py
git commit -m "feat: limit supervised scan to one page"
```

### Task 3: Add production error-snapshot persistence

**Files:**
- Create: `src/ozon_repair/repositories/errors.py`
- Create: `tests/unit/test_error_repository.py`

- [ ] **Step 1: Write failing repository tests**

Create a migrated temporary database with one account and one shop. Insert the same `ProductError` twice with a later `discovered_at` and changed description.

```python
def test_error_repository_upserts_one_snapshot_per_error_identity(db_factory) -> None:
    repository = ProductErrorRepository(db_factory)
    first = make_error(description="first")
    second = replace(first, description="second", discovered_at=first.discovered_at + timedelta(1))

    repository.upsert(first)
    repository.upsert(second)

    with closing(db_factory()) as connection:
        rows = connection.execute(
            "SELECT description, first_seen_at, last_seen_at FROM product_errors"
        ).fetchall()
    assert len(rows) == 1
    assert rows[0]["description"] == "second"
    assert rows[0]["first_seen_at"] == first.discovered_at.isoformat()
    assert rows[0]["last_seen_at"] == second.discovered_at.isoformat()
```

Add a second test proving two different `attribute_id` values create two rows.

- [ ] **Step 2: Run tests and verify RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_error_repository.py -q -p no:cacheprovider --basetemp .pytest-errors-red
```

Expected: import failure for the new repository.

- [ ] **Step 3: Implement `ProductErrorRepository`**

Use one configured connection per operation and close it with `closing`.

```python
class ProductErrorRepository:
    def __init__(self, connection_factory: Callable[[], sqlite3.Connection]) -> None:
        self._factory = connection_factory

    def upsert(self, error: ProductError) -> None:
        identity = (
            error.shop_id,
            error.item_id,
            error.error_code,
            error.attribute_id or "",
        )
        now = error.discovered_at.isoformat()
        with closing(self._factory()) as connection, connection:
            row = connection.execute(
                "SELECT id FROM product_errors WHERE shop_id=? AND item_id=? "
                "AND error_code=? AND COALESCE(attribute_id, '')=? ORDER BY id LIMIT 1",
                identity,
            ).fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO product_errors "
                    "(shop_id,item_id,offer_id,current_name,chinese_category,error_code,"
                    "attribute_id,attribute_name,description,first_seen_at,last_seen_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        error.shop_id, error.item_id, error.offer_id, error.current_name,
                        error.chinese_category, error.error_code, error.attribute_id,
                        error.attribute_name, error.description, now, now,
                    ),
                )
            else:
                connection.execute(
                    "UPDATE product_errors SET offer_id=?, current_name=?, chinese_category=?, "
                    "attribute_name=?, description=?, last_seen_at=? WHERE id=?",
                    (
                        error.offer_id, error.current_name, error.chinese_category,
                        error.attribute_name, error.description, now, row["id"],
                    ),
                )
```

- [ ] **Step 4: Run focused repository and scan-runner tests**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_error_repository.py tests\unit\test_scan_runner.py -q -p no:cacheprovider --basetemp .pytest-errors-green
```

Expected: all pass.

- [ ] **Step 5: Commit Task 3**

```powershell
git add src/ozon_repair/repositories/errors.py tests/unit/test_error_repository.py
git commit -m "feat: persist scanned product errors"
```

### Task 4: Implement the target-aware read-only scan service

**Files:**
- Modify: `src/ozon_repair/domain/models.py`
- Modify: `src/ozon_repair/orchestration/runner.py`
- Modify: `src/ozon_repair/web/services.py`
- Create: `tests/unit/test_live_scan_service.py`
- Modify: `tests/unit/test_scan_runner.py`

- [ ] **Step 1: Write failing service tests with zero-call spies**

Define `ScanTarget(account_id=1, shop_id=1)`, a repository containing enabled records, a fake authenticated page/context, a company observer spy, and scanner-runner factories. Cover:

```python
@pytest.mark.asyncio
async def test_live_scan_runs_one_verified_shop(service_deps) -> None:
    summary = await service_deps.service.scan(ScanTarget(account_id=1, shop_id=1))

    assert summary == {
        "state": "completed",
        "account_code": "operator-1",
        "shop": "Test shop",
        "products_seen": 3,
        "errors_seen": 3,
        "tasks_created": 1,
    }
    assert service_deps.observer.calls == 1
    assert service_deps.scanner_factory.max_pages == [1]


@pytest.mark.asyncio
async def test_company_mismatch_stops_before_transport_or_runner(service_deps) -> None:
    service_deps.observer.company_id = "other-company"

    with pytest.raises(CompanyMismatch):
        await service_deps.service.scan(ScanTarget(account_id=1, shop_id=1))

    assert service_deps.transport_factory.calls == 0
    assert service_deps.runner_factory.calls == 0


@pytest.mark.asyncio
async def test_login_required_stops_before_company_observation(service_deps) -> None:
    service_deps.login_state = LoginState.LOGIN_REQUIRED

    with pytest.raises(LoginRequiredForScan):
        await service_deps.service.scan(ScanTarget(account_id=1, shop_id=1))

    assert service_deps.observer.calls == 0
```

Also cover disabled account, disabled shop, and shop/account ownership mismatch. For every failure, assert observer/transport/runner calls remain zero at the appropriate boundary.

Add retry classification tests: `AuthenticationRequired` becomes `LoginRequiredForScan`; `RateLimited` is not retried; `ServerUnavailable` and `TimeoutError` are retried exactly once with the injected sleep. Assert two transport calls for the retryable cases and one for rate limiting.

- [ ] **Step 2: Run focused tests and verify RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_live_scan_service.py -q -p no:cacheprovider --basetemp .pytest-service-red
```

Expected: missing `ScanTarget` and target-aware service behavior.

- [ ] **Step 3: Implement explicit types and service validation**

Add the shared target value to `domain/models.py` so the scheduler and web service can depend on the domain layer without a cycle:

```python
@dataclass(frozen=True)
class ScanTarget:
    account_id: int
    shop_id: int
```

Add these service errors to `web/services.py`:

```python


class LoginRequiredForScan(RuntimeError):
    """The employee must complete login in the managed Chrome window."""


class ScanTargetRejected(RuntimeError):
    """The selected account/shop target is disabled or unrelated."""
```

Change `ScanControlService.scan` and `simulate` to accept `target: ScanTarget`. Expand `LocalScanControlService` with injected repository, connection factory, observer, and mutable `sessions: BrowserSessionManager | None`. Its scan flow must be:

```python
async def scan(self, target: ScanTarget) -> dict[str, object]:
    account = self.repository.get_account(target.account_id)
    shop = self.repository.get_shop(target.shop_id)
    if not account.enabled or not shop.enabled or shop.account_id != account.id:
        raise ScanTargetRejected("selected account and shop are not an enabled pair")
    if self.sessions is None:
        raise ContractProfileUnavailable("Ozon browser session is not configured")

    context = await self.sessions.get_or_activate(account_id=account.id)
    page = context.pages[0] if context.pages else await context.new_page()
    if await detect_login_state(page) is not LoginState.AUTHENTICATED:
        raise LoginRequiredForScan("Ozon login requires employee verification")

    observed = await self.observer.observe(page)
    verify_company(expected=shop.company_id, observed=observed)
    summary = await self._scan_with_retry(page=page, shop=shop)
    return {
        "state": "completed",
        "account_code": account.account_code,
        "shop": shop.display_name,
        "products_seen": summary.products_seen,
        "errors_seen": summary.errors_seen,
        "tasks_created": summary.tasks_created,
    }
```

Use constructor-injected factories and `sleep` in tests so zero-call and retry assertions remain possible. `_scan_with_retry` creates `ProductScanner(PageFetchTransport(page), max_pages=1)` and the real `ScanRunner`. It catches `AuthenticationRequired` and raises `LoginRequiredForScan`; it never retries `RateLimited`; it retries `ServerUnavailable` and `TimeoutError` once after `await sleep(1.0)`, then re-raises.

Extend `ScanSummary` in `orchestration/runner.py` with `products_seen`. In `scan_shop`, add each yielded error's `item_id` to a set and return its size. This produces a deterministic count of distinct error products without changing the scanner protocol:

```python
@dataclass(frozen=True)
class ScanSummary:
    products_seen: int
    errors_seen: int
    tasks_created: int

# inside scan_shop
product_ids: set[str] = set()
async for error in self._scanner.scan(company_id=company_id):
    product_ids.add(error.item_id)
    # preserve existing snapshot/classification code
return ScanSummary(
    products_seen=len(product_ids),
    errors_seen=errors_seen,
    tasks_created=tasks_created,
)
```

Update existing `test_scan_runner.py` assertions to prove duplicate errors for one item do not inflate `products_seen`. Keep `formal()` rejecting and keep pause/resume/stop state-only.

- [ ] **Step 4: Run service and existing web-service tests**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_live_scan_service.py tests\unit\test_web_services.py tests\unit\test_scan_runner.py -q -p no:cacheprovider --basetemp .pytest-service-green
```

Expected: all pass; update old placeholder tests to assert missing sessions fail explicitly rather than expecting every scan to be permanently unavailable.

- [ ] **Step 5: Commit Task 4**

```powershell
git add src/ozon_repair/domain/models.py src/ozon_repair/orchestration/runner.py src/ozon_repair/web/services.py tests/unit/test_live_scan_service.py tests/unit/test_web_services.py tests/unit/test_scan_runner.py
git commit -m "feat: add supervised live scan service"
```

### Task 5: Carry the explicit target through scheduler and API

**Files:**
- Modify: `src/ozon_repair/orchestration/scheduler.py`
- Modify: `src/ozon_repair/main.py`
- Modify: `tests/unit/test_scheduler.py`
- Modify: `tests/integration/test_web_routes.py`

- [ ] **Step 1: Write failing scheduler and route tests**

Scheduler test:

```python
@pytest.mark.asyncio
async def test_manual_run_passes_explicit_target_under_shared_lock() -> None:
    calls: list[tuple[str, ScanTarget | None]] = []

    async def runner(mode: str, target: ScanTarget | None) -> dict[str, object]:
        calls.append((mode, target))
        return {"state": "completed"}

    scheduler = RunScheduler(runner=runner, timezone="Asia/Shanghai")
    target = ScanTarget(account_id=7, shop_id=9)
    result = await scheduler.run_manual(target)

    assert calls == [("manual", target)]
    assert result == {"state": "completed"}
```

Route tests must prove missing IDs return 422, selected IDs reach the service, and formal/repair/submit remain zero calls:

```python
response = client.post(
    "/api/control/scan",
    headers=headers,
    json={"mode": "scan", "account_id": 7, "shop_id": 9},
)
assert response.status_code == 200
assert spy.targets == [ScanTarget(account_id=7, shop_id=9)]
```

- [ ] **Step 2: Run focused tests and verify RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_scheduler.py tests\integration\test_web_routes.py -q -p no:cacheprovider --basetemp .pytest-api-red
```

Expected: `run_manual` does not accept a target and `ControlRequest` ignores/rejects the required selection contract.

- [ ] **Step 3: Change the scheduler runner contract**

```python
Runner = Callable[[str, ScanTarget | None], Awaitable[dict[str, object]]]

async def run_manual(self, target: ScanTarget) -> dict[str, object]:
    return await self._run("manual", target)

async def run_scheduled(self) -> None:
    await self._run("scheduled", None)

async def _run(self, mode: str, target: ScanTarget | None) -> dict[str, object]:
    async with self._lock:
        task = asyncio.current_task()
        self._active_task = task
        try:
            return await self._runner(mode, target)
        finally:
            if self._active_task is task:
                self._active_task = None
```

Import `ScanTarget` from `ozon_repair.domain.models` in both the scheduler and web service. Do not duplicate the dataclass.

- [ ] **Step 4: Require IDs at the API boundary and assemble sessions**

Extend the request model:

```python
class ControlRequest(BaseModel):
    mode: str = "scan"
    account_id: int | None = Field(default=None, ge=1)
    shop_id: int | None = Field(default=None, ge=1)
```

Update `scheduled_run(mode, target)` to reject `target is None` with a safe `ContractProfileUnavailable` during this supervised phase. For scan/simulate routes:

```python
if payload.account_id is None or payload.shop_id is None:
    raise HTTPException(422, "account_id and shop_id are required")
target = ScanTarget(payload.account_id, payload.shop_id)
return await scheduler.run_manual(target)
```

In lifespan, assign the same `BrowserSessionManager` to both `LocalLoginService.sessions` and `LocalScanControlService.sessions`. Never launch a second browser manager.

- [ ] **Step 5: Run scheduler and route tests**

Run the Step 2 command. Expected: all pass, including cancellation, mutual exclusion, CSRF, redaction, and zero-call formal guards.

- [ ] **Step 6: Commit Task 5**

```powershell
git add src/ozon_repair/orchestration/scheduler.py src/ozon_repair/main.py tests/unit/test_scheduler.py tests/integration/test_web_routes.py
git commit -m "feat: route explicit shop scans safely"
```

### Task 6: Add explicit supervised-scan controls to the page

**Files:**
- Modify: `src/ozon_repair/web/templates/index.html`
- Modify: `src/ozon_repair/web/static/app.js`
- Modify: `src/ozon_repair/web/static/styles.css`
- Create: `tests/integration/test_dashboard_contract.py`

- [ ] **Step 1: Write failing dashboard contract tests**

```python
def test_dashboard_requires_explicit_account_and_shop_for_scan(tmp_path) -> None:
    app = create_app(AppSettings(data_dir=tmp_path))
    response = TestClient(app).get("/")

    assert response.status_code == 200
    assert 'id="scan-account"' in response.text
    assert 'id="scan-shop"' in response.text
    assert 'data-control="scan"' in response.text
    assert "只读扫描" in response.text
    assert "送审" not in response.text
```

- [ ] **Step 2: Run the dashboard test and verify RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\integration\test_dashboard_contract.py -q -p no:cacheprovider --basetemp .pytest-dashboard-red
```

Expected: account/shop selection elements are missing.

- [ ] **Step 3: Implement explicit selects and guarded JavaScript**

Add two required `<select>` elements and label the action `只读扫描（最多 100 个商品）`. Populate accounts via `/api/accounts`; when the account changes, populate only its shops via `/api/accounts/{id}/shops`.

The scan click must send exactly:

```javascript
const accountId = Number(document.querySelector('#scan-account').value);
const shopId = Number(document.querySelector('#scan-shop').value);
if (!Number.isInteger(accountId) || !Number.isInteger(shopId)) {
  out.textContent = '请先选择账号和店铺';
  return;
}
await api('/api/control/scan', 'POST', {
  mode: 'scan',
  account_id: accountId,
  shop_id: shopId,
});
```

Disable the scan button while the request is active and restore it in `finally`. Do not add any repair or submit button.

- [ ] **Step 4: Run dashboard and route tests**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\integration\test_dashboard_contract.py tests\integration\test_web_routes.py -q -p no:cacheprovider --basetemp .pytest-dashboard-green
```

Expected: all pass.

- [ ] **Step 5: Commit Task 6**

```powershell
git add src/ozon_repair/web/templates/index.html src/ozon_repair/web/static/app.js src/ozon_repair/web/static/styles.css tests/integration/test_dashboard_contract.py
git commit -m "feat: add supervised scan selection"
```

### Task 7: Prove end-to-end local safety and prepare the supervised run

**Files:**
- Modify: `tests/integration/test_shop_context_contract.py`
- Modify: `tests/integration/test_web_routes.py`
- Create: `docs/model-collaboration/conversations/2026-07-14-live-scan-verification-runbook.md`

- [ ] **Step 1: Replace the bootstrap-script test dependency with observed-request proof**

The opt-in real test must continue to use `OZON_TEST_ACCOUNT_ID`, `OZON_TEST_COMPANY_ID`, and `OZON_TEST_DATA_DIR`, but remove `OZON_TEST_BOOTSTRAP_COMPANY_SCRIPT`. Launch the persistent profile, call `ListRequestCompanyObserver.observe(page)`, and assert the observed value equals `OZON_TEST_COMPANY_ID`. Do not call `ProductScanner` in this contract-only test.

```python
observed = await ListRequestCompanyObserver(timeout_ms=30_000).observe(page)
assert observed == _COMPANY_ID
```

The test remains skipped with the exact reason `Ozon contract profile not configured` when account/company variables are absent.

- [ ] **Step 2: Add a full fake production-path integration test**

Use the real app, migrated SQLite repositories, fake browser session manager, fake company observer, fake page transport response, and the real `ProductScanner`, `ScanRunner`, `ProductErrorRepository`, and `TaskRepository`. Assert:

```python
assert response.status_code == 200
assert response.json()["state"] == "completed"
assert product_error_count == 3
assert supported_title_task_count == 1
assert fake_page.fetch_calls == 1
assert action_spy.repair_calls == 0
assert action_spy.submit_calls == 0
```

Keep the existing sensitive log/API/history test and formal zero-dispatch test.

- [ ] **Step 3: Run all automated verification**

```powershell
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp .pytest-live-scan
.\.venv\Scripts\python.exe -m ruff check src tests
.\.venv\Scripts\python.exe -m compileall -q src tests
git diff --check
```

Expected: all non-environment tests pass; exactly the opt-in real-profile test may skip when variables are absent. Ruff, compileall, and diff check produce no errors.

- [ ] **Step 4: Run localhost fake smoke**

Start the app with a fresh temporary data directory, create one account and shop through the API using the page CSRF token, confirm the dashboard renders the selections, and confirm a scan without an active managed session returns a redacted non-success response. Stop the process and remove only the verified temporary smoke directory.

- [ ] **Step 5: Write the real-run checklist**

The runbook must state these exact gates:

1. User creates one test account and one shop in the local page.
2. User opens the managed Chrome and completes email verification.
3. User verifies the selected shop display name and company ID.
4. User explicitly authorizes the one-page read-only scan.
5. Operator keeps DevTools Network open and filters `list-by-filter`, `update`, `complete`, `repair`, and `submit`.
6. After scanning, verify exactly one list request from the automation and zero modifying requests.
7. Compare at least three local results with the Ozon page.
8. Record only counts and masked identifiers; never paste Cookie or Token values.

- [ ] **Step 6: Commit Task 7**

```powershell
git add tests/integration/test_shop_context_contract.py tests/integration/test_web_routes.py docs/model-collaboration/conversations/2026-07-14-live-scan-verification-runbook.md
git commit -m "test: verify supervised live scan path"
```

### Task 8: Final review and handoff

**Files:**
- Modify only files needed to correct findings from review.

- [ ] **Step 1: Review the complete diff against the design**

Confirm every design requirement maps to code and tests. Search for forbidden production calls and leaked credentials:

```powershell
rg -n "item/update|draft_storage/complete|repair|submit|Authorization|Cookie|__Secure-" src tests
git diff 09a811e..HEAD --stat
git diff --check
```

Expected: update/complete references exist only in intentionally disabled or test-only code; no new hard-coded secrets or captured tokens exist.

- [ ] **Step 2: Run final verification from a clean process**

Repeat Task 7 Step 3. Do not reuse a still-running localhost process.

- [ ] **Step 3: Confirm repository state**

```powershell
git status --short --branch
git log --oneline 09a811e..HEAD
```

Expected: no uncommitted files. Do not push.

- [ ] **Step 4: Stop before real network execution**

Return the commit list, test output, localhost smoke evidence, and the runbook to Codex. The actual Ozon test starts only after the employee has logged into the managed Chrome and separately confirms authorization for the one-page read-only scan.

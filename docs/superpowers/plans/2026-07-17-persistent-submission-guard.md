# Persistent Submission Guard Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Remove every page-route teardown window while preserving authenticated API replay and account-owned browser cleanup.

**Architecture:** Give every submitted item a fresh dedicated page with one persistent deny/capture route. Replay validated requests with the page's context-associated `APIRequestContext`, close the page immediately after the item's acknowledgements, and delegate whole-account retirement to `BrowserSessionManager` only when page close fails.

**Tech Stack:** Python 3.13, asyncio, Playwright 1.61, FastAPI service layer, pytest.

---

### Task 1: Replace route teardown with a persistent deny/capture guard

**Execution note:** Tasks 1 and 2 are one atomic implementation checkpoint. A persistent page guard intentionally blocks the old `page.evaluate(fetch(...))` replay, so do not create an intermediate commit or claim integration-green status until Task 2 replaces replay with `APIRequestContext`.

**Files:**
- Modify: `src/ozon_repair/repair/browser_requests.py`
- Modify: `tests/unit/test_browser_requests.py`
- Modify: `tests/integration/test_repair_page.py`

- [ ] **Step 1: Write failing persistent-guard tests**

Add a deterministic test with the existing fake page that completes `capture_templates()` and asserts:

```python
assert page.route_calls == 1
assert page.unroute_calls == 0
assert len(page.routes) == 1
```

Emit an unknown POST immediately after capture, when the transport is in deny-only mode. It must receive local 409 and leave `remote_write_calls == []`. Repeat with all three normally approved paths and assert that each also receives 409 instead of a capture acknowledgement. Add an event-gated test that emits the POST while the capture context is exiting and assert there is no interval with zero routes.

- [ ] **Step 2: Verify RED**

Run:

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_browser_requests.py -k "persistent or deny_only or never_unroute"
```

Expected: failures show that the current transport calls `unroute()` or allows a post-capture write to reach `remote_write_calls`.

- [ ] **Step 3: Implement the minimal persistent state machine**

Keep one handler on the page and represent capture state explicitly:

```python
@dataclass
class _ActiveCapture:
    item_id: str
    templates: CapturedTemplates
    activity: _CaptureActivity
```

Add `_guard_installed` and `_active_capture` fields to `BrowserRequestTransport`. `_ensure_guard()` installs the route once. The handler continues non-mutating methods, locally blocks mutating methods when `_active_capture is None`, and otherwise applies the existing origin/path/payload capture contract.

`capture_templates()` must:

```python
await self._ensure_guard()
self._active_capture = active
try:
    yield templates
    await self._drain_capture(active.activity)
finally:
    self._active_capture = None  # deny-only mode; never unroute
```

Preserve captured-error precedence and cancellation propagation. Remove `CaptureTeardownError`, `_await_unroute_cleanup()`, `_restore_guard_or_retire()`, direct context/browser close fallbacks, and their obsolete tests.

- [ ] **Step 4: Verify GREEN and focused regressions**

Run:

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_browser_requests.py -k "capture or persistent or deny_only or never_unroute" --basetemp=pytest-temp-persistent-guard-task1
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m ruff check src/ozon_repair/repair/browser_requests.py tests/unit/test_browser_requests.py tests/integration/test_repair_page.py
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m compileall -q src/ozon_repair/repair/browser_requests.py tests/unit/test_browser_requests.py tests/integration/test_repair_page.py
git diff --check
```

Expected: the capture-only tests pass, Ruff reports `All checks passed!`, compileall and diff check exit zero. Replay/integration verification is intentionally deferred to Task 2 in the same atomic checkpoint.

- [ ] **Step 5: Continue directly to Task 2 without committing**

Do not leave or publish the branch at this intermediate state. The old page-evaluate replay is incompatible with the persistent guard and must be replaced before the checkpoint commit.

### Task 2: Complete the atomic checkpoint with browser-context API replay

**Files:**
- Modify: `src/ozon_repair/repair/browser_requests.py`
- Modify: `tests/unit/test_browser_requests.py`
- Modify: `tests/integration/test_repair_page.py`

- [ ] **Step 1: Write failing API replay tests**

Extend the fake page with a fake `request.fetch()` response and make `page.evaluate()` raise immediately. Assert replay sends:

```python
assert fetch_call == {
    "url": "https://seller.ozon.ru/api/v1/item/update",
    "method": "POST",
    "headers": expected_headers,
    "data": expected_payload,
    "fail_on_status_code": False,
    "max_redirects": 0,
    "max_retries": 0,
}
assert api_response.dispose_calls == 1
assert page.evaluate_calls == []
```

Add a localhost Playwright test with a cookie set on the browser context. Keep the page guard installed, prove a page-originated unknown POST is locally blocked, then call replay and assert the local API endpoint receives the context cookie while the page route remains installed. Add an approved endpoint that returns 307/308 to a trap endpoint; assert the trap receives zero calls, replay raises, and the next complete request is never sent.

- [ ] **Step 2: Verify RED**

Run:

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_browser_requests.py tests/integration/test_repair_page.py -k "api_request or context_cookie or never_evaluate"
```

Expected: failures show that current `_fetch()` calls `page.evaluate()` and cannot replay while the persistent page route is installed.

- [ ] **Step 3: Implement APIRequestContext replay**

Use an injected request client when supplied, otherwise `page.request`. Build only the validated absolute Seller URL:

```python
response = await self._api_request.fetch(
    f"{self._expected_origin}{request.path}",
    method=request.method,
    headers=request.headers,
    data=request.payload,
    fail_on_status_code=False,
    max_redirects=0,
    max_retries=0,
)
```

Read `response.text()`, decode JSON when possible, construct `BrowserResponse`, and always `await response.dispose()` in `finally`. Do not forward cookies, authorization, access tokens, `sec-*`, or captured user-agent headers. Do not add redirects or retries.

- [ ] **Step 4: Verify GREEN and regressions**

Run the focused files from Task 1, Ruff, compileall, and `git diff --check`. Repeat the localhost test twice to catch route/request-client ordering flakiness.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/repair/browser_requests.py tests/unit/test_browser_requests.py tests/integration/test_repair_page.py
git commit -m "fix: replay submissions through context request"
```

### Task 3: Own a guarded dedicated page for each submitted item

**Files:**
- Modify: `src/ozon_repair/repair/worker.py`
- Modify: `src/ozon_repair/web/services.py`
- Modify: `tests/unit/test_repair_worker.py`
- Modify: `tests/unit/test_local_submission_service.py`
- Modify: `tests/integration/test_sessions.py`
- Modify: `tests/integration/test_submission_routes.py`

- [ ] **Step 1: Write failing ownership and cleanup tests**

Add event-gated service tests proving:

- the existing control page performs login/company verification, is never routed, and remains open on the normal path;
- each worker `submit()` calls `context.new_page()` and receives a new dedicated page and transport;
- two items in one confirmed batch use different pages and transports;
- every dedicated page closes after success and ordinary failure;
- if dedicated-page close raises, `sessions.close(account_id=...)` is called and manager caches are cleared;
- after account retirement, the adapter propagates failure, the current item enters the repository's existing failure/uncertain path, the run stops, and `claim_next` plus later worker creation are never called;
- two or more cancellations during cleanup do not finish the public service call until cleanup completes, and the first cancellation is propagated.

Add a worker test that forbids a second `page.goto()` after replay and accepts success only from the validated update/complete acknowledgements.

- [ ] **Step 2: Verify RED**

Run:

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_repair_worker.py tests/unit/test_local_submission_service.py tests/integration/test_sessions.py tests/integration/test_submission_routes.py
```

Expected: failures show production reuses `context.pages[0]`, refreshes the guarded page after replay, and has no per-item manager-owned page-close fallback.

- [ ] **Step 3: Inject one shared transport into `RepairWorker`**

Add an optional `request_transport` constructor parameter while retaining `request_transport_factory` for isolated tests:

```python
transport = self._request_transport or self._request_transport_factory(
    self._page,
    expected_origin=self._seller_base_url,
)
```

Production must pass the per-item instance directly to its inner worker; tests that intentionally supply a factory remain supported.

After `replay_final()` returns valid acknowledgements, return `SubmissionResult.ACCEPTED` directly. Remove the second `page.goto(edit_url)` and `_wait_for_expected_name(..., new_name)`; do not introduce a replacement read API.

- [ ] **Step 4: Add a dedicated-page service scope**

Keep control-page login/company verification in `_service_for()`. Make its worker factory return a small managed worker adapter. The adapter's asynchronous `submit()` owns one item lifecycle:

```python
page = await context.new_page()
transport = BrowserRequestTransport(page)
worker = RepairWorker(page=page, request_transport=transport, ...)
try:
    return await worker.submit(...)
finally:
    await close_page_or_retire_account(page, account.id)
```

In `finally`, run a strongly referenced cleanup task that closes only that item's dedicated page. If that close raises, call `self.sessions.close(account_id=account.id)`; do not directly close context/browser/native Chrome elsewhere. Whole-account retirement is allowed to close the control page on this fault path.

When repeated cancellation is received, continue `asyncio.shield(cleanup_task)` until cleanup completes, then propagate the first `CancelledError`. If an item forces whole-account retirement, the submission run must stop rather than constructing another worker from the captured closed context.

- [ ] **Step 5: Verify GREEN and focused regressions**

Run the four focused files from Step 2, `tests/unit/test_browser_requests.py`, `tests/integration/test_repair_page.py`, Ruff on touched files, compileall, and `git diff --check`.

- [ ] **Step 6: Commit**

```powershell
git add src/ozon_repair/repair/worker.py src/ozon_repair/web/services.py tests/unit/test_repair_worker.py tests/unit/test_local_submission_service.py tests/integration/test_sessions.py tests/integration/test_submission_routes.py
git commit -m "fix: own guarded submission page lifecycle"
```

### Task 4: Independent reviews and final local verification

**Files:**
- No production changes expected unless review finds a verified defect.

- [ ] **Step 1: Specification review**

Review Tasks 1-3 against `docs/superpowers/specs/2026-07-17-persistent-submission-guard-design.md`. Reject the implementation if any live dedicated page can have zero guards after capture starts, if replay uses `page.evaluate`, or if whole-account retirement bypasses `BrowserSessionManager`.

- [ ] **Step 2: Code-quality and concurrency review**

Run deterministic reproductions for inactive-mode writes, the post-capture transition, redirect trap zero-calls, repeated cancellation, per-item page isolation, page-close failure, manager-close failure, API response disposal, no post-replay UI refresh, and control-page normal/fault behavior. Fix every P0/P1 and re-review.

- [ ] **Step 3: Fresh full verification**

Run:

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest -q -p no:cacheprovider --basetemp=pytest-temp-persistent-guard-final
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m ruff check src tests
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m compileall -q src tests
rg -n "page\.evaluate|page\.unroute|CaptureTeardownError|_restore_guard_or_retire" src/ozon_repair/repair src/ozon_repair/web
git diff --check
git status --short
```

Expected: pytest has zero failures; Ruff, compileall, and diff check exit zero; the legacy-path scan has zero production matches; status contains no uncommitted source or test changes.

- [ ] **Step 4: Keep the real canary gated**

Do not open, modify, or submit any real Ozon product. After all local checks and reviews pass, report readiness and request a new explicit approval for one real canary.

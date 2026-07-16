# Submission Safety Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Prevent same-account page races and prevent late page writes from escaping the submission capture guard.

**Architecture:** Serialize the complete browser submission operation per account in `LocalSubmissionService`. Keep the page-wide capture route installed through a condition-based mutating-request drain; fail closed and retire the page on timeout or cancellation.

**Tech Stack:** Python 3.13, asyncio, FastAPI service layer, Playwright, pytest.

---

### Task 1: Serialize submissions per account

**Files:**
- Modify: `src/ozon_repair/web/services.py`
- Test: `tests/unit/test_local_submission_service.py`

- [ ] **Step 1: Write failing concurrency tests**

Add deterministic event-gated tests proving that two targets with the same `account_id` cannot both enter `_service_for()`/the fake core, while two different accounts can enter concurrently. Add tests proving ordinary exceptions and `CancelledError` release the lock. Add a queued-confirmation test that changes the run state while waiting and asserts state is re-read before account/browser access.

- [ ] **Step 2: Verify RED**

Run:

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_local_submission_service.py
```

Expected: the same-account overlap and queued-state tests fail against the unlocked service.

- [ ] **Step 3: Implement the minimal account lock**

Add a non-init dataclass field:

```python
_account_locks: dict[int, asyncio.Lock] = field(
    default_factory=dict, init=False, repr=False
)
```

Use a stable `_account_lock(account_id)` helper. Wrap `submit_canary()` and the complete `confirm_and_continue()` browser operation in `async with`; re-read and revalidate the confirmation state after acquiring the lock. Do not lock `get()` or `request_stop()`.

- [ ] **Step 4: Verify GREEN and regressions**

Run the focused test file, `tests/integration/test_submission_routes.py`, Ruff on the touched files, compileall, and `git diff --check`.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/web/services.py tests/unit/test_local_submission_service.py
git commit -m "fix: serialize submissions per account"
```

### Task 2: Drain late mutating requests before unroute

**Files:**
- Modify: `src/ozon_repair/repair/browser_requests.py`
- Modify: `tests/unit/test_browser_requests.py`
- Modify: `tests/conftest.py`
- Modify: `tests/unit/test_repair_worker.py`
- Modify: `tests/integration/test_repair_page.py`

- [ ] **Step 1: Write failing drain and tail-write tests**

Add unit tests that hold a route handler in flight, emit a late unknown POST inside the quiet window, force a drain timeout, and cancel the capture body. Assert the route is not removed early, unknown writes never reach the network, timeout/cancellation retire the page or retain the guard, and replay/callback lists remain empty. Add a localhost Playwright page option that issues an unknown POST after complete while replay endpoints are delayed; assert `unknown_calls == 0` and no server replay writes occur.

- [ ] **Step 2: Verify RED**

Run:

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_browser_requests.py tests/unit/test_repair_worker.py tests/integration/test_repair_page.py
```

Expected: tests fail because `capture_templates()` currently unroutes immediately after the expected responses.

- [ ] **Step 3: Implement activity tracking and bounded drain**

Add `CaptureDrainTimeout(UnexpectedWriteRequest)` and internal capture state with an event, generation, in-flight count, and last activity timestamp. Count every mutating request before its first await and finish it in `finally`. On context exit, wait until `in_flight == 0` and the generation is unchanged for the quiet interval, bounded by the maximum timeout. Keep the route installed during this process.

On timeout or cancellation, attempt to close the page under `asyncio.shield`; only unroute after a successful normal drain. Preserve the existing captured-error precedence and never catch or translate `CancelledError` in the worker.

- [ ] **Step 4: Verify GREEN and regressions**

Run the focused files above, then the entire pytest suite, Ruff on `src tests`, compileall, the legacy-path `rg` scan, `git diff --check`, and `git status --short`.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/repair/browser_requests.py tests/unit/test_browser_requests.py tests/conftest.py tests/unit/test_repair_worker.py tests/integration/test_repair_page.py
git commit -m "fix: drain captured writes before replay"
```

### Task 3: Independent reviews and final verification

**Files:**
- No production changes expected.

- [ ] **Step 1: Run a specification review for Tasks 1 and 2**
- [ ] **Step 2: Run an independent code-quality review and fix all P0/P1 findings**
- [ ] **Step 3: Run fresh full verification**

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest -q -p no:cacheprovider --basetemp=pytest-temp-safety-final
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m ruff check src tests
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m compileall -q src tests
git diff --check
git status --short
```

- [ ] **Step 4: Keep the real Ozon canary pending until the user gives a new explicit approval**


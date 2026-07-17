# Ozon Telemetry Capture Isolation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Allow the one proven Ozon telemetry request to be locally suppressed during title-submission template capture without weakening any seller write-request validation, then safely restore and continue run 16.

**Architecture:** Keep the persistent Playwright route guard and the seller write allowlist unchanged. Add one exact method/origin/path branch before the existing fail-closed seller validation; this branch fulfills the telemetry request locally with HTTP 204 and neither captures it nor marks the capture fatal. Separate code verification, database restoration, no-replay live capture, and formal batch continuation into explicit gates.

**Tech Stack:** Python 3.12, asyncio, Playwright route interception, pytest, Ruff, SQLite, FastAPI, PowerShell.

---

## Scope and file map

- Modify `src/ozon_repair/repair/browser_requests.py`: define the exact telemetry identity and suppress only that request inside an active capture.
- Modify `tests/unit/test_browser_requests.py`: prove the exact telemetry request never reaches the network and prove near-matches remain fatal.
- Use, but do not commit, `tmp_capture_failure_diagnostic.py`: execute the real page click while `replay_draft()` and `replay_final()` are hard-blocked.
- Use, but do not commit, `tmp_batch_preflight.py`: verify the restored run 16 snapshot.
- Do not modify `src/ozon_repair/repair/worker.py`, seller endpoint allowlists, request payload patching, replay logic, database schema, or submission state transitions.

### Task 1: Add fail-first telemetry isolation tests

**Files:**
- Modify: `tests/unit/test_browser_requests.py:223-358`
- Test: `tests/unit/test_browser_requests.py`

- [ ] **Step 1: Add the exact telemetry-plus-seller-capture test**

Add this test after `test_capture_fulfills_page_write_without_network`:

```python
@pytest.mark.asyncio
async def test_capture_suppresses_exact_ozon_telemetry_then_captures_seller_write(
) -> None:
    page = FakePage()
    transport = BrowserRequestTransport(page)

    async with transport.capture_templates(item_id="5481494754") as captured:
        telemetry = await page.emit_post(
            "https://xapi.ozon.ru/api/logs-gateway/input",
            {"events": [{"name": "submit"}]},
        )
        seller = await page.emit_post(
            BrowserRequestTransport.UPDATE_PATH,
            {"item_id": "5481494754", "name": "Пеналы"},
        )

    assert telemetry.fulfilled == {"status": 204}
    assert telemetry.continued is False
    assert seller.fulfilled == {
        "status": 200,
        "json": [{"item_id": "5481494754"}],
    }
    assert captured.paths == (BrowserRequestTransport.UPDATE_PATH,)
    assert page.remote_write_calls == []
    assert page.request.fetch_calls == []
```

- [ ] **Step 2: Add near-match fail-closed tests**

Add this parametrized test after the exact telemetry test:

```python
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "url", "message"),
    [
        (
            "POST",
            "https://xapi.ozon.ru/api/logs-gateway/other",
            "logs-gateway/other",
        ),
        (
            "POST",
            "https://evil.example/api/logs-gateway/input",
            "evil.example",
        ),
        (
            "PUT",
            "https://xapi.ozon.ru/api/logs-gateway/input",
            "PUT",
        ),
    ],
)
async def test_capture_keeps_near_match_telemetry_writes_fail_closed(
    method: str,
    url: str,
    message: str,
) -> None:
    page = FakePage()
    transport = BrowserRequestTransport(page)

    with pytest.raises(UnexpectedWriteRequest, match=message):
        async with transport.capture_templates(item_id="5481494754"):
            route = await page.emit_request(method, url, {"event": "submit"})

    assert route.fulfilled == {"status": 409, "json": {"error": "blocked"}}
    assert route.continued is False
    assert page.remote_write_calls == []
    assert page.request.fetch_calls == []
```

- [ ] **Step 3: Run the new tests and prove they fail for the intended reason**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest `
  tests\unit\test_browser_requests.py::test_capture_suppresses_exact_ozon_telemetry_then_captures_seller_write `
  tests\unit\test_browser_requests.py::test_capture_keeps_near_match_telemetry_writes_fail_closed `
  -q -p no:cacheprovider --basetemp .pytest-telemetry-red
```

Expected: the exact telemetry test fails because the request receives 409 and raises `UnexpectedWriteRequest`; the three near-match cases pass. No request appears in `remote_write_calls` or `fetch_calls`.

### Task 2: Implement the minimal exact telemetry suppression

**Files:**
- Modify: `src/ozon_repair/repair/browser_requests.py:119-255`
- Test: `tests/unit/test_browser_requests.py`

- [ ] **Step 1: Add exact private telemetry constants**

Add these constants next to `_MUTATING_METHODS`:

```python
    _TELEMETRY_ORIGIN = "https://xapi.ozon.ru"
    _TELEMETRY_PATH = "/api/logs-gateway/input"
```

- [ ] **Step 2: Suppress only the exact telemetry request**

Immediately after `origin` and `path` are parsed in `_handle_route`, add:

```python
            if (
                method == "POST"
                and origin == self._TELEMETRY_ORIGIN
                and path == self._TELEMETRY_PATH
            ):
                await route.fulfill(status=204)
                return
```

The branch must stay inside the existing `try/finally` so request activity is drained correctly. It must not call `route.continue_()`, append to `active.templates.requests`, set `active.templates.error`, or use `self._api_request.fetch()`.

- [ ] **Step 3: Run the focused tests and prove the exact boundary is green**

Run the same command from Task 1.

Expected: `4 passed`; the exact request gets local 204, while other path, other origin, and `PUT` still get local 409 plus `UnexpectedWriteRequest`.

- [ ] **Step 4: Run all browser-request transport tests**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_browser_requests.py `
  -q -p no:cacheprovider --basetemp .pytest-telemetry-transport
```

Expected: every test passes, including existing cross-origin, unknown-path, unexpected-method, drain, persistent-guard, validation, and redaction tests.

- [ ] **Step 5: Commit the tested code change**

```powershell
git add -- src/ozon_repair/repair/browser_requests.py tests/unit/test_browser_requests.py
git diff --cached --check
git commit -m "fix: isolate Ozon telemetry during capture"
```

Expected: the commit contains exactly the production transport change and its unit tests.

### Task 3: Run all local regression gates

**Files:**
- Verify: `src/`
- Verify: `tests/`

- [ ] **Step 1: Run repair and submission integration tests**

```powershell
.\.venv\Scripts\python.exe -m pytest `
  tests\unit\test_repair_worker.py `
  tests\unit\test_local_submission_service.py `
  tests\unit\test_submission_service.py `
  tests\integration\test_submission_routes.py `
  -q -p no:cacheprovider --basetemp .pytest-telemetry-related
```

Expected: zero failures and zero errors.

- [ ] **Step 2: Run the complete test suite twice**

```powershell
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp .pytest-telemetry-full-1
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp .pytest-telemetry-full-2
```

Expected: both runs finish with zero failures and zero errors. The existing intentional skip may remain.

- [ ] **Step 3: Run static and source-integrity checks**

```powershell
.\.venv\Scripts\python.exe -m ruff check src tests
.\.venv\Scripts\python.exe -m compileall -q src tests
git diff --check
git status --short
```

Expected: Ruff prints `All checks passed!`; compileall and `git diff --check` print nothing; only historical pytest directories and the two temporary diagnostic scripts remain untracked.

### Task 4: Preserve the failed run evidence and restore the pre-batch snapshot

**Files:**
- Read/write operational data: `data/live-pilot-2026-07-15-03/repair.sqlite3`
- Read backup: `data/live-pilot-2026-07-15-03/repair.before-run16-batch-20260717-161256.bak`
- Use: `tmp_batch_preflight.py`

- [ ] **Step 1: Stop the local service and managed Chrome before touching SQLite**

Verify no listener exists on port 8765 and no Chrome process uses the shop profile. Stop only the exact identified service/managed-Chrome PIDs. Then run:

```powershell
$DataDir = 'D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03'
$Db = Join-Path $DataDir 'repair.sqlite3'
$Wal = "$Db-wal"
if ((Test-Path -LiteralPath $Wal) -and (Get-Item -LiteralPath $Wal).Length -ne 0) {
    throw "repair.sqlite3-wal is not empty"
}
```

Expected: no exception. Do not restore while a service, browser worker, or non-empty WAL exists.

- [ ] **Step 2: Preserve the current stopped failure database**

```powershell
$Stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$FailureCopy = Join-Path $DataDir "repair.failed-run16-telemetry-$Stamp.bak"
Copy-Item -LiteralPath $Db -Destination $FailureCopy
$DbHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $Db).Hash
$FailureHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $FailureCopy).Hash
if ($DbHash -ne $FailureHash) { throw "failed-run evidence copy hash mismatch" }
$FailureCopy
$FailureHash
```

Expected: a new immutable evidence copy path and matching source/copy hashes are printed.

- [ ] **Step 3: Verify the approved pre-batch backup before restoration**

```powershell
$PreBatch = Join-Path $DataDir 'repair.before-run16-batch-20260717-161256.bak'
$Info = Get-Item -LiteralPath $PreBatch
$Hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $PreBatch).Hash
if ($Info.Length -ne 921600) { throw "pre-batch backup length mismatch" }
if ($Hash -ne '8C574A352448AE3012854DB551F9D01DAEBA1CA5DAA86340C0EEC8488F6A7A2E') {
    throw "pre-batch backup hash mismatch"
}
```

Expected: no exception.

- [ ] **Step 4: Restore and prove run 16 returned to its approved state**

```powershell
Copy-Item -LiteralPath $PreBatch -Destination $Db -Force
if ((Get-FileHash -Algorithm SHA256 -LiteralPath $Db).Hash -ne $Hash) {
    throw "restored database hash mismatch"
}
.\.venv\Scripts\python.exe tmp_batch_preflight.py
```

Expected: run 16 is `awaiting_canary_confirmation`, `stop_requested=0`, `confirmed_by=null`; submission items are 64 total, 1 submitted, 63 pending; tasks are 1 submitted and 63 ready with no processing or failures.

### Task 5: Execute one real-page no-replay capture diagnostic

**Files:**
- Use: `tmp_capture_failure_diagnostic.py`
- Read operational data: `data/live-pilot-2026-07-15-03/repair.sqlite3`

- [ ] **Step 1: Start only the dedicated account-1 Chrome session through the diagnostic**

Run:

```powershell
.\.venv\Scripts\python.exe tmp_capture_failure_diagnostic.py
```

Expected evidence, in order:

1. login state is authenticated;
2. company `3510821` matches;
3. captured paths contain the current legitimate seller update and complete contracts (draft update may be present or absent according to the page);
4. title patch prints non-empty `changed_paths`;
5. `validate_for_replay` prints `result: ok`;
6. execution ends only with `DiagnosticStop` from `replay_draft blocked by diagnostic` or `replay_final blocked by diagnostic`.

The exact telemetry request must not appear in captured paths and must not produce `UnexpectedWriteRequest`. Any other error is a hard stop. Do not start the formal service if this gate fails.

- [ ] **Step 2: Confirm the database is unchanged after the diagnostic**

```powershell
.\.venv\Scripts\python.exe tmp_batch_preflight.py
```

Expected: the same awaiting-confirmation/1-submitted/63-pending snapshot. The diagnostic must not call either replay method and therefore must not alter Ozon or SQLite submission state.

### Task 6: Continue run 16 once and monitor it fail-closed

**Files:**
- Run: `src/ozon_repair/main.py`
- Read/write operational data: `data/live-pilot-2026-07-15-03/repair.sqlite3`

- [ ] **Step 1: Start the formal service once**

```powershell
.\.venv\Scripts\python.exe -m ozon_repair.main `
  --data-dir 'D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03' `
  --enable-submission
```

Expected: `http://127.0.0.1:8765/` returns HTTP 200; account 1/shop 1 resolves to Ozon-839/company `3510821`; the dedicated Chrome session is authenticated.

- [ ] **Step 2: Confirm run 16 exactly once through the local CSRF-protected API**

In a separate PowerShell process:

```powershell
$Home = Invoke-WebRequest -Uri 'http://127.0.0.1:8765/'
$Csrf = [regex]::Match(
    $Home.Content,
    '<meta name="csrf-token" content="([^"]+)"'
).Groups[1].Value
if (-not $Csrf) { throw "CSRF token missing" }
$Headers = @{ 'X-CSRF-Token' = $Csrf }
$Body = @{ reviewer_name = '马允杰'; confirmed = $true } | ConvertTo-Json
Invoke-RestMethod `
  -Method Post `
  -Uri 'http://127.0.0.1:8765/api/submission-runs/16/confirm-canary' `
  -Headers $Headers `
  -ContentType 'application/json; charset=utf-8' `
  -Body $Body
```

Expected: HTTP 202 with `run_id=16` and `state=scheduled`. Never retry this POST automatically after a timeout or ambiguous response.

- [ ] **Step 3: Poll read-only status without issuing additional writes**

Use only:

```powershell
Invoke-RestMethod -Uri 'http://127.0.0.1:8765/api/submission-runs/16'
```

Expected progression: `running` with the submitted count increasing sequentially, then `completed`. At most one item is processing at a time. If the run becomes `stopped`, `stopped_uncertain`, or any item becomes failed/uncertain, stop the service, preserve the database, and do not retry or restore over that new evidence.

- [ ] **Step 4: Audit the completed run with a read-only SQLite connection**

After the service is stopped cleanly, run:

```powershell
$Db = 'D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03\repair.sqlite3'
@'
import sqlite3, sys
db = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
db.row_factory = sqlite3.Row
run = db.execute(
    "SELECT state, stop_requested, confirmed_by, last_error_type "
    "FROM submission_runs WHERE id=16"
).fetchone()
items = db.execute(
    "SELECT count(*) total, sum(state='submitted') submitted, "
    "sum(state='pending') pending, sum(state='processing') processing, "
    "sum(state='failed') failed, sum(state='uncertain') uncertain "
    "FROM submission_run_items WHERE run_id=16"
).fetchone()
print(dict(run))
print(dict(items))
assert tuple(run) == ('completed', 0, '马允杰', None)
assert tuple(items) == (64, 64, 0, 0, 0, 0)
db.close()
'@ | .\.venv\Scripts\python.exe - $Db
```

Expected: run 16 is completed and all 64 items are submitted, with no pending, processing, failed, or uncertain items.

### Task 7: Clean temporary diagnostics and finalize the branch

**Files:**
- Delete after evidence is recorded: `tmp_batch_preflight.py`
- Delete after evidence is recorded: `tmp_capture_failure_diagnostic.py`
- Preserve: historical untracked `.pytest-*` directories

- [ ] **Step 1: Remove only the two temporary diagnostic scripts**

Use `apply_patch` to delete exactly:

```text
tmp_batch_preflight.py
tmp_capture_failure_diagnostic.py
```

Do not remove historical pytest directories or operational database backups.

- [ ] **Step 2: Re-run final local integrity gates**

```powershell
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp .pytest-telemetry-final
.\.venv\Scripts\python.exe -m ruff check src tests
.\.venv\Scripts\python.exe -m compileall -q src tests
git diff --check
git status --short
```

Expected: zero test failures/errors, Ruff passes, compileall and diff check are silent, the two temporary scripts are absent, and the production/test change is already committed.

- [ ] **Step 3: Report evidence before any push or merge**

Report the code commit, focused/full test results, failed-state evidence backup path/hash, restored backup verification, no-replay diagnostic result, run 16 final counts, and any remaining untracked historical pytest directories. Do not claim completion unless every reported result was observed in this execution.

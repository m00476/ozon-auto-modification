# Ozon Controlled Title Submission Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Safely submit one Ozon-839 title-repair canary, pause for human verification, and only then sequentially submit the remaining approved tasks with fail-closed persistence.

**Architecture:** Add a SQLite-backed submission repository that snapshots one approved review batch and atomically leases tasks. A submission service orchestrates the existing `RepairWorker`, while the FastAPI production lifespan injects the managed Chrome session only when an explicit `--enable-submission` flag is present. The local dashboard exposes canary, confirm, status, and stop operations; all defaults remain submission-disabled.

**Tech Stack:** Python 3.13, SQLite, FastAPI, Playwright over managed Chrome CDP, vanilla JavaScript, pytest, Ruff.

---

### Task 1: Submission schema and domain records

**Files:**
- Modify: `src/ozon_repair/db.py`
- Create: `src/ozon_repair/submissions/models.py`
- Create: `src/ozon_repair/submissions/__init__.py`
- Test: `tests/unit/test_submission_schema.py`

- [ ] **Step 1: Write the failing migration test**

Create a test that migrates an empty database and asserts `user_version == 3`, the `submission_runs` and `submission_run_items` tables exist, and a partial unique index prevents two active runs for one shop while allowing completed historical runs.

```python
def test_migration_adds_submission_tables_and_active_shop_guard(tmp_path):
    factory = create_connection_factory(tmp_path / "repair.sqlite3")
    with closing(factory()) as connection, connection:
        migrate(connection)
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 3
        names = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert {"submission_runs", "submission_run_items"} <= names
```

- [ ] **Step 2: Run the schema test and verify RED**

Run: `D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest tests/unit/test_submission_schema.py -q`

Expected: FAIL because migration version 3 and submission tables do not exist.

- [ ] **Step 3: Add migration version 3 and immutable records**

Add `submission_runs` with review batch, account, shop, digest, state, canary task, stop flag, confirmer, timestamps and redacted failure fields. Add `submission_run_items` with run/task identity, fixed order, item ID, old/new title snapshots, state, acknowledgement result and timestamps. Add foreign keys and unique constraints from the approved design.

Define `SubmissionRun`, `SubmissionItem`, `SubmissionRunDetail`, `SubmissionState`, and `SubmissionItemState` as frozen records and `StrEnum` values. `SubmissionRunDetail` contains one run and its fixed ordered item tuple. Active states are exactly `canary_running`, `awaiting_canary_confirmation`, `running`, and `stop_requested`.

- [ ] **Step 4: Run the schema test and full migration tests**

Run: `D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest tests/unit/test_submission_schema.py tests/unit/test_db.py -q`

Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/db.py src/ozon_repair/submissions tests/unit/test_submission_schema.py
git commit -m "feat: add submission persistence schema"
```

### Task 2: Atomic submission repository

**Files:**
- Create: `src/ozon_repair/repositories/submissions.py`
- Test: `tests/unit/test_submission_repository.py`

- [ ] **Step 1: Write failing repository tests**

Cover these behaviors with real SQLite transactions:

```python
def test_create_run_snapshots_only_approved_digest(approved_review_db):
    run = SubmissionRepository(approved_review_db.factory).create(
        ScanTarget(1, 1), review_batch_id=1
    )
    assert run.total_count == 64
    assert run.state is SubmissionState.CANARY_RUNNING

def test_claim_canary_is_atomic(approved_review_db):
    repository = SubmissionRepository(approved_review_db.factory)
    run = repository.create(ScanTarget(1, 1), review_batch_id=1)
    first = repository.claim_canary(run.id)
    with pytest.raises(SubmissionConflict):
        repository.claim_canary(run.id)
    assert first.position == 1
```

Also test rejected review batches, digest drift, changed title/translation, non-ready tasks, duplicate active runs, `attempts` increment, submitted result persistence, uncertain result persistence, stop requests, restart recovery, and refusing to claim the second item before canary confirmation.

- [ ] **Step 2: Run repository tests and verify RED**

Run: `D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest tests/unit/test_submission_repository.py -q`

Expected: FAIL because `SubmissionRepository` is missing.

- [ ] **Step 3: Implement the repository with `BEGIN IMMEDIATE` transactions**

Expose only these state-changing methods:

```python
class SubmissionRepository:
    def create(self, target: ScanTarget, review_batch_id: int) -> SubmissionRun: ...
    def claim_canary(self, run_id: int) -> SubmissionItem: ...
    def record_submitted(self, run_id: int, task_id: int) -> SubmissionRun: ...
    def record_failure(self, run_id: int, task_id: int, *, uncertain: bool,
                       error_type: str, error_message: str) -> SubmissionRun: ...
    def confirm_canary(self, run_id: int, reviewer_name: str) -> SubmissionRun: ...
    def claim_next(self, run_id: int) -> SubmissionItem | None: ...
    def request_stop(self, run_id: int) -> SubmissionRun: ...
    def get(self, run_id: int) -> SubmissionRunDetail: ...
    def recover_interrupted(self) -> int: ...
```

Every claim must update `repair_tasks.status`, increment `attempts`, and mark the submission item in the same transaction. Never select tasks outside the run snapshot.

- [ ] **Step 4: Run repository tests and verify GREEN**

Run: `D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest tests/unit/test_submission_repository.py tests/unit/test_candidate_review_repository.py -q`

Expected: PASS, including existing review repository tests.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/repositories/submissions.py tests/unit/test_submission_repository.py
git commit -m "feat: persist controlled submission runs"
```

### Task 3: Submission orchestration service

**Files:**
- Create: `src/ozon_repair/submissions/service.py`
- Modify: `src/ozon_repair/repair/worker.py`
- Modify: `tests/conftest.py`
- Test: `tests/unit/test_submission_service.py`
- Test: `tests/unit/test_repair_worker.py`

- [ ] **Step 1: Write failing orchestration tests**

Use a fake repository and fake Worker factory. Prove that canary submission calls the Worker once, pauses after success, does not claim a second task, and maps pre-click versus post-click failures differently. Prove that confirmation processes remaining items strictly in order and stops after the first failure.

```python
@pytest.mark.asyncio
async def test_canary_submits_once_then_pauses(submission_deps):
    result = await SubmissionService(**submission_deps).submit_canary(
        ScanTarget(1, 1), review_batch_id=1
    )
    assert result.state == "awaiting_canary_confirmation"
    assert submission_deps.worker.calls == [submission_deps.items[0].task_id]
    assert submission_deps.repository.claim_next_calls == 0
```

- [ ] **Step 2: Run service tests and verify RED**

Run: `D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest tests/unit/test_submission_service.py -q`

Expected: FAIL because `SubmissionService` is missing.

- [ ] **Step 3: Implement orchestration and acknowledgement detail**

Implement `submit_canary`, `confirm_and_continue`, `request_stop`, and `get`. Keep the loop sequential and check the persistent stop flag before each claim. Extend `RepairWorker` only enough to distinguish failures before click from acknowledgement uncertainty after click; do not add retries.

The service must pass the snapshotted `item_id`, `old_name`, `new_name`, and target `company_id` to Worker. It must redact exception text before repository persistence.

- [ ] **Step 4: Run service and Worker tests**

Run: `D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest tests/unit/test_submission_service.py tests/unit/test_repair_worker.py -q`

Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/submissions/service.py src/ozon_repair/repair/worker.py tests/conftest.py tests/unit/test_submission_service.py tests/unit/test_repair_worker.py
git commit -m "feat: orchestrate canary title submissions"
```

### Task 4: Explicit production enablement and API routes

**Files:**
- Modify: `src/ozon_repair/config.py`
- Modify: `src/ozon_repair/main.py`
- Modify: `src/ozon_repair/web/services.py`
- Test: `tests/integration/test_submission_routes.py`
- Test: `tests/integration/test_web_routes.py`

- [ ] **Step 1: Write failing route and lifespan tests**

Test that all submission POST routes return 403 and produce zero service calls by default and in `--database-only` mode. With an explicitly injected fake enabled service, test canary creation, status GET, confirmation and stop. Test CSRF rejection and safe redaction.

```python
def test_submission_is_disabled_by_default(client, csrf_headers):
    response = client.post(
        "/api/submission-runs/canary",
        headers=csrf_headers,
        json={"account_id": 1, "shop_id": 1, "review_batch_id": 1,
              "confirmed": True},
    )
    assert response.status_code == 403
```

- [ ] **Step 2: Run route tests and verify RED**

Run: `D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest tests/integration/test_submission_routes.py -q`

Expected: FAIL because the routes and dependency are missing.

- [ ] **Step 3: Wire the explicit flag and production service**

Add `submission_enabled: bool = False` to settings and `--enable-submission` to the CLI. Reject `--database-only --enable-submission` before starting Uvicorn. Add a nullable submission dependency; only the full production lifespan may create it after `BrowserSessionManager` is available.

Add request models and routes:

```python
POST /api/submission-runs/canary
GET  /api/submission-runs/{run_id}
POST /api/submission-runs/{run_id}/confirm-canary
POST /api/submission-runs/{run_id}/stop
```

The confirmation route starts one tracked background task. Prevent duplicate background loops for the same run and await or safely cancel tracked tasks during application shutdown without abandoning a clicked item.

- [ ] **Step 4: Run route, lifespan, and existing web tests**

Run: `D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest tests/integration/test_submission_routes.py tests/integration/test_web_routes.py tests/integration/test_dashboard_contract.py -q`

Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/config.py src/ozon_repair/main.py src/ozon_repair/web/services.py tests/integration/test_submission_routes.py tests/integration/test_web_routes.py
git commit -m "feat: expose gated submission APIs"
```

### Task 5: Local dashboard submission controls

**Files:**
- Modify: `src/ozon_repair/web/templates/index.html`
- Modify: `src/ozon_repair/web/static/app.js`
- Modify: `src/ozon_repair/web/static/styles.css`
- Test: `tests/integration/test_submission_ui.py`
- Test: `tests/integration/test_candidate_review_ui.py`

- [ ] **Step 1: Write failing dashboard contract tests**

Assert the page contains dedicated canary, confirmation, progress and stop controls, plus exact warnings that canary and batch actions modify Ozon. Assert JavaScript does not enable confirmation until status is `awaiting_canary_confirmation`.

- [ ] **Step 2: Run UI tests and verify RED**

Run: `D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest tests/integration/test_submission_ui.py -q`

Expected: FAIL because controls are missing.

- [ ] **Step 3: Implement the minimal UI**

Render run status and item counts using `textContent`, not `innerHTML`. Require `window.confirm` for canary and remaining-batch actions. Poll only the local status GET while a run is active, stop polling at a terminal or canary-wait state, and never retry a failed POST.

- [ ] **Step 4: Run UI tests and JavaScript syntax validation**

Run: `D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest tests/integration/test_submission_ui.py tests/integration/test_candidate_review_ui.py -q`

Run: `node --check src/ozon_repair/web/static/app.js`

Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/web/templates/index.html src/ozon_repair/web/static/app.js src/ozon_repair/web/static/styles.css tests/integration/test_submission_ui.py tests/integration/test_candidate_review_ui.py
git commit -m "feat: add controlled submission console"
```

### Task 6: Local-only safety acceptance and operator runbook

**Files:**
- Create: `tests/integration/test_submission_fail_closed.py`
- Create: `docs/model-collaboration/conversations/2026-07-15-controlled-submission-runbook.md`

- [ ] **Step 1: Write the fail-closed integration test**

Build a full fake production dependency graph and assert: one canary click, zero second-item clicks before confirmation, strict sequential continuation, stop on first error, zero retries, and no live hostname in fake test logs.

- [ ] **Step 2: Run the fail-closed acceptance test**

Run: `D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest tests/integration/test_submission_fail_closed.py -q`

Expected: PASS. If it fails, make only the smallest correction needed to satisfy the already-designed behavior, add a focused failing regression test for that correction, and rerun both tests.

- [ ] **Step 3: Write the real canary runbook**

Document exact preflight counts, process checks, backup and SHA-256 verification, explicit `--enable-submission` startup, login/company verification, exactly-one-canary expectation, post-canary database queries, HTTP log audit, human Ozon verification gate, remaining-batch confirmation, stop handling, and final reconciliation. The runbook must prohibit automated retry and must not contain credentials or cookies.

- [ ] **Step 4: Run the full local verification suite**

Run:

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp "$env:TEMP\ozon-controlled-submit-final"
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m ruff check src tests
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m compileall -q src tests
node --check src/ozon_repair/web/static/app.js
git diff --check
```

Expected: all tests and checks pass; no real Ozon request has occurred.

- [ ] **Step 5: Commit**

```powershell
git add tests/integration/test_submission_fail_closed.py docs/model-collaboration/conversations/2026-07-15-controlled-submission-runbook.md
git commit -m "docs: add controlled submission gate"
```

### Task 7: Execute the one-item real canary

**Files:**
- Runtime data only: `data/live-pilot-2026-07-15-03/`

- [ ] **Step 1: Verify production preconditions without writing**

Confirm Git is clean, batch 1 is approved, exactly 64 tasks belong to its unchanged digest, all are `ready`, all have `attempts=0`, and none has `submitted_at`. Confirm no other active submission run exists. Stop the database-only service cleanly before backup and full-mode startup.

- [ ] **Step 2: Back up SQLite safely**

Require a missing or zero-byte WAL, create a timestamped `repair.before-submit-*.sqlite3`, and verify source/backup byte counts and SHA-256 values match.

- [ ] **Step 3: Start explicit submission mode and verify target**

Start the full service with `--enable-submission`, reuse the account 1 managed Chrome profile, require an authenticated login, navigate to the seller products page, and observe `company_id=3510821` from the validated Seller request before enabling the canary button.

- [ ] **Step 4: Submit exactly one canary**

Create the submission run for review batch 1 and send only position 1. Do not invoke confirmation. Record the run ID, task ID, item ID, old title, new title and acknowledgement statuses without recording secrets.

- [ ] **Step 5: Verify the pause gate**

Query SQLite in a fresh connection: exactly one task is `submitted` with `attempts=1`; exactly 63 tasks remain `ready` with `attempts=0`; the run is `awaiting_canary_confirmation`; no second submission item started. Audit access logs for exactly one update and one draft-complete acknowledgement pair.

- [ ] **Step 6: Hand the canary to the employee**

Show the Ozon item link and title change in the local dashboard. Stop here until the employee explicitly confirms the live Ozon result. Do not submit the remaining 63 items in this task.

---

## Plan self-review result

- Every approved design requirement maps to Tasks 1-7.
- Production submission remains disabled by default and cannot run in database-only mode.
- The first real execution has a hard stop after one item.
- No task contains automatic retry, parallel submission, or direct construction of unverified Ozon API payloads.
- Real batch continuation is deliberately outside Task 7 and requires a new explicit employee confirmation after live canary inspection.

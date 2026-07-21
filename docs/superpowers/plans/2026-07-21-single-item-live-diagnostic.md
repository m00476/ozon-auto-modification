# Ozon-839 Single-Item Live Diagnostic Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a fail-closed Ozon-839 diagnostic route that creates and executes exactly one canonical eligible submission task, once, with durable redacted evidence.

**Architecture:** Reuse the existing approved-snapshot selector, submission run tables, account coordinator, managed Chrome session, and canary execution logic. Add a separate repository preview/create pair for one eligible item, a reservation that executes an already-created one-item canary run, and two strict local API endpoints available only in real-contract diagnostic mode.

**Tech Stack:** Python 3.12, FastAPI/Pydantic, SQLite, asyncio, Playwright, pytest, Ruff.

---

## File structure

- Modify `src/ozon_repair/submissions/models.py`: immutable single-item preview record.
- Modify `src/ozon_repair/repositories/submissions.py`: canonical one-item preview and atomic run creation.
- Modify `src/ozon_repair/submissions/service.py`: execute an already-created one-item canary run.
- Modify `src/ozon_repair/web/services.py`: diagnostic-mode reservation and account-lock lifecycle.
- Modify `src/ozon_repair/main.py`: strict request models and preview/start routes.
- Modify `tests/unit/test_submission_repository.py`: snapshot selection, drift, one-item run, and one-claim behavior.
- Modify `tests/unit/test_submission_service.py`: existing-run canary execution remains exactly one attempt.
- Modify `tests/unit/test_local_submission_service.py`: mode guard and reservation lifecycle.
- Modify `tests/integration/test_submission_routes.py`: strict API, background task, and mode boundaries.
- Create `docs/runbooks/ozon-839-single-item-live-diagnostic.md`: exact offline and live procedure.
- Create `docs/evidence/2026-07-21-ozon-839-single-item-live-diagnostic.md`: populated only after the authorized run.

### Task 1: Repository-level single-item snapshot

**Files:**
- Modify: `src/ozon_repair/submissions/models.py`
- Modify: `src/ozon_repair/repositories/submissions.py`
- Test: `tests/unit/test_submission_repository.py`

- [ ] **Step 1: Write failing repository tests**

Add tests that first create a canonical approved snapshot, make the first two tasks ineligible, then assert the new API selects only the third task:

```python
def test_single_diagnostic_preview_selects_first_canonical_eligible_task(tmp_path):
    database = _approved_review_database(tmp_path, task_count=12)
    _canonical_submission_snapshot(database)
    with closing(database.factory()) as connection, connection:
        connection.execute(
            "UPDATE repair_tasks SET status='submitted', attempts=1, submitted_at=? WHERE id=?",
            ("2026-07-21T00:00:00+00:00", database.task_ids[0]),
        )
        connection.execute(
            "UPDATE repair_tasks SET status='page_changed', attempts=1 WHERE id=?",
            (database.task_ids[1],),
        )
    repository = SubmissionRepository(database.factory)
    preview = repository.preview_single_diagnostic(ScanTarget(1, 1), database.batch_id)
    assert preview.candidate.task_id == database.task_ids[2]
    assert preview.candidate.position == 1
    assert len(preview.selection_digest) == 64
```

Add separate tests proving that `create_single_diagnostic()`:

- creates one `CANARY_RUNNING` run with one item and matching `canary_task_id`;
- rejects a stale digest, task ID, or item ID without inserting a run;
- rejects changed canonical data;
- permits `claim_canary()` once and rejects a second claim.

- [ ] **Step 2: Run the new tests and verify RED**

Run:

```powershell
& '.\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_submission_repository.py -k single_diagnostic --basetemp .pytest-single-diagnostic-red-repository
```

Expected: failures because the preview model and repository methods do not exist.

- [ ] **Step 3: Add the minimal preview model**

Add to `submissions/models.py`:

```python
@dataclass(frozen=True)
class SubmissionDiagnosticPreview:
    account_id: int
    shop_id: int
    review_batch_id: int
    approved_digest: str
    selection_digest: str
    candidate: SubmissionCandidate
```

- [ ] **Step 4: Implement canonical preview and atomic creation**

Add `preview_single_diagnostic()` and `_preview_single_diagnostic_in_transaction()` that call `_validate_target()`, `_approved_batch()`, and `_canonical_approved_candidates()`, filter on `eligible`, choose only index zero, normalize its position to `1`, and hash it with the existing `_selection_digest((candidate,))`.

Add `create_single_diagnostic()` with keyword-only `expected_task_id`, `expected_item_id`, and `expected_selection_digest`. Inside `BEGIN IMMEDIATE`, recompute the preview and reject any mismatch before inserting. Insert one `submission_runs` row in `CANARY_RUNNING`, one `submission_run_items` row, set `canary_task_id` to the selected task, and preserve the existing unique active-run handling.

- [ ] **Step 5: Verify GREEN**

Run the focused repository tests again. Expected: all `single_diagnostic` tests pass.

- [ ] **Step 6: Commit repository slice**

```powershell
git add src/ozon_repair/submissions/models.py src/ozon_repair/repositories/submissions.py tests/unit/test_submission_repository.py
git commit -m "feat: create single item diagnostic run"
```

### Task 2: Execute an existing one-item canary exactly once

**Files:**
- Modify: `src/ozon_repair/submissions/service.py`
- Test: `tests/unit/test_submission_service.py`

- [ ] **Step 1: Write a failing service test**

Add a test using the existing fake repository and worker fixtures:

```python
@pytest.mark.asyncio
async def test_run_single_diagnostic_executes_once_and_stops():
    service, repository, worker = _service_with_existing_canary()
    detail = await service.run_single_diagnostic(7)
    assert worker.calls == ["item-11"]
    assert repository.claimed_canaries == [7]
    assert repository.stop_calls == [7]
    assert detail.run.state is SubmissionState.STOPPED
```

Add a separate rejection test for a run that is not `CANARY_RUNNING`, and verify the worker is not called.

- [ ] **Step 2: Verify RED**

Run:

```powershell
& '.\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_submission_service.py -k run_single_diagnostic --basetemp .pytest-single-diagnostic-red-core
```

Expected: failure because `run_single_diagnostic()` does not exist.

- [ ] **Step 3: Implement a terminal single-diagnostic execution method**

Add:

```python
async def run_single_diagnostic(self, run_id: int) -> SubmissionRunDetail:
    detail = self._repository.get(run_id)
    if (
        detail.run.state is not SubmissionState.CANARY_RUNNING
        or detail.run.canary_task_id is None
        or len(detail.items) != 1
    ):
        raise SubmissionConflict("Single-item diagnostic run is invalid")
    target = ScanTarget(detail.run.account_id, detail.run.shop_id)
    item = self._repository.claim_canary(run_id)
    detail = await self._submit_item(target, run_id, item)
    if detail.run.state is SubmissionState.AWAITING_CANARY_CONFIRMATION:
        self._repository.request_stop(run_id)
        detail = self._repository.get(run_id)
    return detail
```

Keep legacy multi-item canaries unchanged by leaving `submit_canary()` on its existing path; only the new diagnostic reservation calls `run_single_diagnostic()`. Failure and uncertain paths are already terminal; a successful item is explicitly stopped after its submitted evidence is persisted, so no run remains awaiting confirmation.

- [ ] **Step 4: Verify GREEN and regressions**

Run focused tests, then all of `tests/unit/test_submission_service.py`.

- [ ] **Step 5: Commit core execution slice**

```powershell
git add src/ozon_repair/submissions/service.py tests/unit/test_submission_service.py
git commit -m "feat: execute existing diagnostic canary"
```

### Task 3: Local reservation and strict API

**Files:**
- Modify: `src/ozon_repair/web/services.py`
- Modify: `src/ozon_repair/main.py`
- Test: `tests/unit/test_local_submission_service.py`
- Test: `tests/integration/test_submission_routes.py`

- [ ] **Step 1: Write failing local-service tests**

Cover these behaviors independently:

- preview delegates only when `real_contract_diagnostic=True`;
- ordinary submission mode rejects the diagnostic preview/start before browser access;
- `reserve_single_diagnostic()` acquires the account coordinator lease, creates exactly one run, and releases/stops it if never executed;
- reservation execution validates the account, creates the managed service once, calls `core.run_single_diagnostic(run_id)` once, and releases the lease;
- cancellation requests stop and releases the lease.

- [ ] **Step 2: Write failing API tests**

Use strict payloads:

```python
preview_payload = {
    "account_id": 1,
    "shop_id": 1,
    "review_batch_id": 1,
    "confirmed": True,
}
start_payload = {
    **preview_payload,
    "task_id": 4,
    "item_id": "5481489522",
    "selection_digest": "a" * 64,
}
```

Assert preview succeeds only in real diagnostic mode. Assert start returns `202`, schedules one tracked task, a second start conflicts, and wrong account/shop/batch, `confirmed=false`, malformed digest, wrong task, or wrong item never reaches the service. Assert ordinary mode returns `409` and submission-disabled mode returns `403`.

- [ ] **Step 3: Verify RED**

Run:

```powershell
& '.\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_local_submission_service.py tests/integration/test_submission_routes.py -k single_diagnostic --basetemp .pytest-single-diagnostic-red-api
```

Expected: failures because the local methods, reservation, request models, and routes do not exist.

- [ ] **Step 4: Implement the local reservation**

Add `preview_single_diagnostic()` and `reserve_single_diagnostic()` to `LocalSubmissionService`. Both must reject unless `real_contract_diagnostic` is true. The reservation must use the existing coordinator lease, call repository `create_single_diagnostic()`, then under `_account_lock()` verify account identity, obtain `_service_for(target)`, and call `core.run_single_diagnostic(run_id)`. On any exception request stop before releasing the lease.

- [ ] **Step 5: Implement strict request models and routes**

Add strict Pydantic models with `Literal[1]` for account/shop/review batch, `Literal[True]` for confirmation, positive `task_id`, string `item_id`, and a 64-character lowercase hex digest. Add preview and start routes. Start must create the reservation before scheduling, store the task in `app.state.submission_tasks`, and reuse `_finalize_submission_task()` for cleanup and redacted error logging.

- [ ] **Step 6: Verify GREEN**

Run the focused unit and integration tests, then the complete four changed test modules.

- [ ] **Step 7: Commit API slice**

```powershell
git add src/ozon_repair/web/services.py src/ozon_repair/main.py tests/unit/test_local_submission_service.py tests/integration/test_submission_routes.py
git commit -m "feat: expose one item live diagnostic"
```

### Task 4: Runbook, full verification, and live gate

**Files:**
- Create: `docs/runbooks/ozon-839-single-item-live-diagnostic.md`
- Create after execution: `docs/evidence/2026-07-21-ozon-839-single-item-live-diagnostic.md`

- [ ] **Step 1: Write the runbook**

Document the fixed target, current expected item, fresh test gate, no-listener check, read-only SQLite preflight, zero-WAL requirement, timestamped backup, hash comparison, dual startup flags, login/company check, preview equality, one start request, terminal-state polling, no retry, redacted evidence, and exact-process shutdown.

- [ ] **Step 2: Run focused and full verification**

Run:

```powershell
& '.\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_submission_repository.py tests/unit/test_submission_service.py tests/unit/test_local_submission_service.py tests/integration/test_submission_routes.py --basetemp .pytest-single-diagnostic-focused
& '.\.venv\Scripts\python.exe' -m pytest -q -p no:cacheprovider --basetemp .pytest-single-diagnostic-full
& '.\.venv\Scripts\python.exe' -m ruff check src tests
& '.\.venv\Scripts\python.exe' -m compileall -q src tests
git diff --check
```

Expected: all tests and checks pass, with only the existing known deprecation warning allowed.

- [ ] **Step 3: Commit the runbook**

```powershell
git add docs/runbooks/ozon-839-single-item-live-diagnostic.md
git commit -m "docs: add single item diagnostic runbook"
```

- [ ] **Step 4: Perform the authorized live preflight**

Require HEAD to include all implementation commits, no tracked changes, port 8765 free, SQLite `quick_check=ok`, schema version current, account/shop/company fixed, review batch approved, no active run, and preview exactly `task 4 / item 5481489522`. Create a new backup under `data/live-pilot-2026-07-15-03/backups`, then compare source and backup sizes and SHA-256.

- [ ] **Step 5: Execute exactly one real diagnostic**

Start with both `--enable-submission` and `--real-contract-diagnostic`. Verify authenticated account 1 and company `3510821`. Call preview once and compare all expected IDs/digest. Call start once, poll only the local run endpoint to terminal state, and do not retry for any result.

- [ ] **Step 6: Preserve evidence and stop exact processes**

Write only commit, backup name/hash, fixed IDs, run ID, timestamps, terminal state, item state/phase, acknowledgements, and redacted error/evidence structure. Stop only the service process and managed account-1 Chrome created by this run. Verify port 8765 is free, no active submission run remains, WAL is zero, and SQLite quick check succeeds.

- [ ] **Step 7: Commit evidence and push only after review**

```powershell
git add docs/evidence/2026-07-21-ozon-839-single-item-live-diagnostic.md
git commit -m "docs: record single item live diagnostic"
git push origin master
```

Do not stage the production database, backup, browser profile, logs, screenshots, credentials, existing `.pytest-*` directories, or temporary scripts.

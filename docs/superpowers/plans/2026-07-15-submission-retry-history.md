# Submission Retry History Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Preserve every terminal Ozon submission run while permitting a later run for the same approved review batch.

**Architecture:** Rebuild the two submission tables in SQLite migration v4 so `review_batch_id` becomes non-unique, while recreating the existing partial unique index that permits only one active run per shop. Repository behavior remains fail-closed: a retry can be created only after the prior run is terminal and the manually verified task has been restored to an untouched `ready` state.

**Tech Stack:** Python 3.12, SQLite, pytest, Ruff

---

### Task 1: Add the v4 schema migration

**Files:**
- Modify: `src/ozon_repair/db.py`
- Modify: `tests/unit/test_submission_schema.py`

- [ ] **Step 1: Write the failing migration tests**

Extend the schema tests to assert version 4 and add a v3 fixture containing one `stopped_uncertain` run plus its uncertain item. After `migrate(connection)`, assert every field is unchanged, the old run still exists, a second terminal/history row may reuse `review_batch_id=1`, and a second active run for the same shop is still rejected.

```python
def test_v4_preserves_history_and_allows_same_batch_retry(tmp_path) -> None:
    factory = create_connection_factory(tmp_path / "repair.sqlite3")
    with closing(factory()) as connection, connection:
        seed_v3_submission_history(connection)
        migrate(connection)
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 4
        assert connection.execute(
            "SELECT state, last_error_type FROM submission_runs WHERE id=1"
        ).fetchone() == ("stopped_uncertain", "TimeoutError")
        assert connection.execute(
            "SELECT state, error_type FROM submission_run_items "
            "WHERE run_id=1 AND task_id=1"
        ).fetchone() == ("uncertain", "TimeoutError")
        _insert_run(connection, batch_id=1, digest="digest-1", state="canary_running")
```

- [ ] **Step 2: Run the schema tests and verify RED**

Run:

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp .pytest-v4-red tests\unit\test_submission_schema.py
```

Expected: failure because `PRAGMA user_version` is 3 or the old `review_batch_id UNIQUE` constraint rejects the retry row.

- [ ] **Step 3: Implement the minimal v4 migration**

In `migrate()`, when `version < 4`, disable foreign-key enforcement before the transaction, create `submission_runs_v4` without the unique review-batch constraint and `submission_run_items_v4` with the same columns/checks, copy all rows, drop the v3 child then parent tables, rename the v4 tables, and recreate indexes.

```sql
CREATE TABLE submission_runs_v4 (
    id INTEGER PRIMARY KEY,
    review_batch_id INTEGER NOT NULL REFERENCES candidate_review_batches(id),
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    shop_id INTEGER NOT NULL REFERENCES shops(id),
    candidate_digest TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN (
        'canary_running', 'awaiting_canary_confirmation', 'running',
        'stop_requested', 'completed', 'stopped', 'stopped_uncertain'
    )),
    canary_task_id INTEGER REFERENCES repair_tasks(id),
    stop_requested INTEGER NOT NULL DEFAULT 0 CHECK(stop_requested IN (0, 1)),
    confirmed_by TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    canary_confirmed_at TEXT,
    completed_at TEXT,
    last_error_type TEXT,
    last_error_message TEXT
);
```

Recreate these indexes after renaming:

```sql
CREATE UNIQUE INDEX submission_runs_active_shop_idx
ON submission_runs(shop_id)
WHERE state IN ('canary_running', 'awaiting_canary_confirmation',
                'running', 'stop_requested');
CREATE INDEX submission_runs_review_batch_idx
ON submission_runs(review_batch_id, id);
CREATE INDEX submission_run_items_state_idx
ON submission_run_items(run_id, state, position);
```

Set `PRAGMA user_version=4`, commit, restore foreign keys, and fail startup if `PRAGMA foreign_key_check` returns any row.

- [ ] **Step 4: Run schema tests and verify GREEN**

Run the Step 2 command again. Expected: all schema tests pass; historical rows remain unchanged and the active-shop conflict is still enforced.

- [ ] **Step 5: Commit Task 1**

```powershell
git add src\ozon_repair\db.py tests\unit\test_submission_schema.py
git commit -m "feat: preserve submission retry history"
```

### Task 2: Prove repository-level retry behavior

**Files:**
- Modify: `tests/unit/test_submission_repository.py`

- [ ] **Step 1: Write the repository retry test**

Create run 1, claim its canary, record an uncertain failure, then simulate the authorized human decision “Ozon was not modified” by restoring only that task to `ready`, clearing its error and setting attempts to zero. Create another run for the same batch and assert it is run 2 while run 1 remains unchanged.

```python
def test_terminal_uncertain_run_can_be_retried_without_losing_history(tmp_path) -> None:
    database = _approved_review_database(tmp_path)
    repository = SubmissionRepository(database.factory)
    first = repository.create(ScanTarget(1, 1), database.batch_id)
    canary = repository.claim_canary(first.id)
    repository.record_failure(
        first.id, canary.task_id, uncertain=True,
        error_type="TimeoutError", error_message="acknowledgement timeout",
    )
    with closing(database.factory()) as connection, connection:
        connection.execute(
            "UPDATE repair_tasks SET status='ready', attempts=0, "
            "last_error_type=NULL, last_error_message=NULL WHERE id=?",
            (canary.task_id,),
        )
    second = repository.create(ScanTarget(1, 1), database.batch_id)
    assert second.id != first.id
    assert repository.get(first.id).run.state is SubmissionState.STOPPED_UNCERTAIN
    assert repository.get(second.id).run.state is SubmissionState.CANARY_RUNNING
```

- [ ] **Step 2: Run the repository test**

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp .pytest-v4-repo tests\unit\test_submission_repository.py
```

Expected: PASS with migration v4; the same test fails against v3 with a unique constraint error.

- [ ] **Step 3: Run full local verification**

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp .pytest-v4-full
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m ruff check src tests
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m compileall -q src tests
git diff --check
```

Expected: all tests pass, Ruff reports `All checks passed!`, compileall is silent, and `git diff --check` has no errors.

- [ ] **Step 4: Commit Task 2**

```powershell
git add tests\unit\test_submission_repository.py
git commit -m "test: cover audited submission retry"
```

### Task 3: Upgrade and verify the real pilot database

**Files:**
- Runtime data only: `D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03\repair.sqlite3`

- [ ] **Step 1: Stop the local service and make a new database backup**

Stop only the process currently listening on `127.0.0.1:8765`, copy the database to a timestamped `repair.before-v4-*.sqlite3` file, and record its SHA-256 hash.

- [ ] **Step 2: Start the fixed service without issuing a submission request**

Start `ozon_repair.main` from the feature worktree with the existing data directory and `--enable-submission`. Startup applies migration v4.

- [ ] **Step 3: Verify the migrated database before Ozon access**

Assert `PRAGMA user_version=4`, run 1 remains `stopped_uncertain`, its item remains `uncertain`, all 64 tasks are `ready`, task 1 attempts is zero, the run count is one, and `PRAGMA foreign_key_check` is empty.

- [ ] **Step 4: Continue the previously approved one-item canary**

Issue exactly one CSRF-protected `POST /api/submission-runs/canary` for account 1, shop 1, review batch 1. Do not retry the POST automatically. On success, verify run 2 is `awaiting_canary_confirmation`, exactly one item has both acknowledgements, and the remaining 63 items are pending/ready.

- [ ] **Step 5: Stop for human Ozon verification**

Report the offer ID, item ID, old title, new title, and both acknowledgement values. Do not call `confirm-canary` until the user explicitly verifies the Ozon page.

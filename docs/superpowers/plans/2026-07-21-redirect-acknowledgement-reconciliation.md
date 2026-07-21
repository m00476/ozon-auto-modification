# Redirect Acknowledgement and Three-Item Reconciliation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Recognize the verified Ozon `307/308 -> 2xx` title-update redirect chain and atomically reconcile run 19's three proven-successful items without another Ozon request.

**Architecture:** Keep network evidence interpretation in `diagnostic_acceptance.py` and database state transitions in `SubmissionRepository`. The parser remains fail-closed and accepts only the exact single-request contract or the exact two-request redirect contract. A new repository operation validates every item in a stopped uncertain pilot before making one all-or-nothing transaction.

**Tech Stack:** Python 3.13, pytest, SQLite, existing immutable submission models and repository conventions.

---

## File map

- Modify `src/ozon_repair/repair/diagnostic_acceptance.py`: recognize the strict redirect acknowledgement shape.
- Modify `tests/unit/test_diagnostic_acceptance.py`: reproduce run 19 and preserve rejection of malformed duplicates.
- Modify `src/ozon_repair/repositories/submissions.py`: validate and atomically reconcile a whole uncertain pilot.
- Modify `tests/unit/test_submission_repository.py`: prove successful reconciliation and rollback.
- Create `docs/evidence/2026-07-21-run-19-reconciliation.md`: sanitized operational evidence after the one-time reconciliation.

### Task 1: Recognize the verified redirect chain

**Files:**
- Modify: `tests/unit/test_diagnostic_acceptance.py`
- Modify: `src/ozon_repair/repair/diagnostic_acceptance.py`

- [ ] **Step 1: Add the failing redirect-chain test**

Add a helper that reproduces the exact sanitized sequence from run 19 and assertions for both acknowledgements:

```python
def redirected_update_events() -> list[dict[str, object]]:
    return [
        event(1, "request", "/api/v1/item/update",
              item_ids=[ITEM_ID], title_paths=["name"]),
        event(2, "request", "/api/v1/item/update",
              item_ids=[ITEM_ID], title_paths=["name"]),
        event(3, "response", "/api/v1/item/update", status=307),
        event(4, "request", "/api/draft_storage/complete"),
        event(5, "response", "/api/v1/item/update",
              status=200, item_ids=[ITEM_ID]),
        event(6, "response", "/api/draft_storage/complete", status=200),
    ]


def test_redirected_update_contract_has_both_acknowledgements() -> None:
    result = contract_acknowledgements(
        redirected_update_events(), item_id=ITEM_ID
    )
    assert result.update_ack is True
    assert result.complete_ack is True
    assert result.accepted is True
```

- [ ] **Step 2: Run the focused test and verify RED**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest -q `
  tests/unit/test_diagnostic_acceptance.py::test_redirected_update_contract_has_both_acknowledgements
```

Expected: FAIL because `update_ack` is currently `False` when there are two update requests and responses.

- [ ] **Step 3: Add malformed-chain rejection tests**

Parameterize mutations that must remain rejected:

```python
@pytest.mark.parametrize("mutation", [
    lambda values: values[2].update(status=200),
    lambda values: values[4].update(status=307),
    lambda values: values[1].update(item_ids=["other"]),
    lambda values: values[1].update(title_paths=[]),
    lambda values: values.append(
        event(7, "response", "/api/v1/item/update",
              status=200, item_ids=[ITEM_ID])
    ),
])
def test_malformed_redirect_chain_fails_closed(mutation) -> None:  # type: ignore[no-untyped-def]
    values = redirected_update_events()
    mutation(values)
    assert contract_acknowledgements(values, item_id=ITEM_ID).update_ack is False
```

- [ ] **Step 4: Implement the minimum redirect rule**

Add a private predicate and call it only when the existing single-request rule does not match:

```python
def _redirected_update_ack(
    requests: list[EventValue],
    responses: list[EventValue],
    *,
    item_id: str,
) -> bool:
    if len(requests) != 2 or len(responses) != 2:
        return False
    first, second = sorted(requests, key=_sequence)
    redirect, success = sorted(responses, key=_sequence)
    if _value(redirect, "status") not in {307, 308}:
        return False
    return (
        _successful_status(success)
        and _sequence(first) < _sequence(second)
        < _sequence(redirect) < _sequence(success)
        and all(item_id in _strings(value, "item_ids") for value in requests)
        and all("name" in _strings(value, "title_paths") for value in requests)
        and item_id in _strings(success, "item_ids")
    )
```

Keep the existing `request_failed` rejection and set `update_ack` from this predicate only for the two-request shape.

- [ ] **Step 5: Run parser tests and verify GREEN**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_diagnostic_acceptance.py
```

Expected: all tests pass, including the original ordinary-duplicate rejection.

- [ ] **Step 6: Commit the parser correction**

```powershell
git add src/ozon_repair/repair/diagnostic_acceptance.py `
  tests/unit/test_diagnostic_acceptance.py
git commit -m "fix: accept verified Ozon update redirects"
```

### Task 2: Add atomic whole-pilot reconciliation

**Files:**
- Modify: `tests/unit/test_submission_repository.py`
- Modify: `src/ozon_repair/repositories/submissions.py`

- [ ] **Step 1: Build a three-item uncertain fixture**

Create a three-item pilot through `preview_three_item_pilot()` and
`create_three_item_pilot()`. For each claimed item, record submission start,
the redirect evidence from Task 1, a before/after snapshot whose only change is
the approved title, and an uncertain failure. Finalize the fixture as
`stopped_uncertain` with exactly three uncertain items and one attempt per task.

- [ ] **Step 2: Add the failing atomic-success test**

The wished-for repository API is:

```python
reconciled = repository.reconcile_verified_pilot_success(
    run_id=run.id,
    expected_task_ids=tuple(item.task_id for item in items),
    confirmed_by="马允杰",
    remote_status_note="redirect update and complete acknowledgements verified",
)

assert reconciled.state is SubmissionState.COMPLETED
assert reconciled.stop_requested is False
assert reconciled.last_error_type is None
detail = repository.get(run.id)
assert all(item.state is SubmissionItemState.SUBMITTED for item in detail.items)
assert all(item.phase is SubmissionPhase.SUBMITTED for item in detail.items)
assert all(item.update_ack is True and item.draft_ack is True for item in detail.items)
```

Also query `repair_tasks` and assert all three are `submitted`, each still has
exactly one attempt, and each has a non-null `submitted_at`.

- [ ] **Step 3: Run the success test and verify RED**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest -q `
  tests/unit/test_submission_repository.py::test_reconcile_verified_pilot_success_is_atomic
```

Expected: FAIL with `AttributeError` because the repository method does not exist.

- [ ] **Step 4: Add the failing rollback test**

Corrupt one item's protected category in its stored `after` snapshot, call the
same method, assert `SubmissionConflict`, then assert the run, all three items,
and all three tasks are byte-for-state unchanged.

- [ ] **Step 5: Implement the repository transaction**

Add this public signature next to the existing canary reconciliation method:

```python
def reconcile_verified_pilot_success(
    self,
    *,
    run_id: int,
    expected_task_ids: tuple[int, ...],
    confirmed_by: str,
    remote_status_note: str,
) -> SubmissionRun:
```

Inside one `BEGIN IMMEDIATE` transaction:

1. normalize and length-check reviewer and note;
2. require exactly three distinct expected task IDs;
3. load the run and all joined run-item/task rows ordered by position;
4. require `stopped_uncertain`, no canary task, stop requested, and exactly the
   expected three task IDs;
5. reject any active sibling run for the shop;
6. for each row validate item/task states, one attempt, submission-started,
   stable input proof, approved before/after snapshots, protected fields, and
   `contract_acknowledgements(...).accepted`;
7. append only this sanitized metadata:

```python
evidence["manual_success_reconciliation"] = {
    "confirmed_by": reviewer,
    "confirmed_at": now,
    "remote_status_note": status_note,
    "outcome": "verified_success",
}
```

8. update all three run items and tasks with guarded `WHERE` clauses;
9. require every cursor row count to equal three;
10. update the run to `completed`, clear stop and error fields, set
    `completed_at`, commit, and return `_load_run(connection, run_id)`.

Any exception must roll back before it leaves the method.

- [ ] **Step 6: Run repository tests and verify GREEN**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest -q `
  tests/unit/test_submission_repository.py -k "reconcile_verified"
```

Expected: all canary and pilot reconciliation tests pass.

- [ ] **Step 7: Commit atomic reconciliation**

```powershell
git add src/ozon_repair/repositories/submissions.py `
  tests/unit/test_submission_repository.py
git commit -m "feat: reconcile verified uncertain pilots"
```

### Task 3: Verify the implementation before touching live data

**Files:**
- No source changes expected.

- [ ] **Step 1: Run all tests**

```powershell
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider `
  --basetemp .pytest-run19-reconciliation
```

Expected: zero failures.

- [ ] **Step 2: Run static checks**

```powershell
.\.venv\Scripts\python.exe -m ruff check src tests
.\.venv\Scripts\python.exe -m compileall -q src tests
git diff --check
```

Expected: every command exits `0`.

### Task 4: Reconcile run 19 without contacting Ozon

**Files:**
- Create: `docs/evidence/2026-07-21-run-19-reconciliation.md`
- Runtime data: `data/live-pilot-2026-07-15-03/repair.sqlite3`

- [ ] **Step 1: Stop only the current local service**

Read the service PID from the current process command line, confirm it belongs
to this workspace and data directory, then stop that exact PID. Do not stop the
managed Chrome unless it blocks the SQLite backup.

- [ ] **Step 2: Back up and verify the database**

Create a timestamped backup under
`data/live-pilot-2026-07-15-03/backups/`. Compare byte length and SHA-256, and
run SQLite `PRAGMA quick_check` against the backup. Abort if any check differs.

- [ ] **Step 3: Run strict read-only preflight**

Read only sanitized fields and require:

```text
run=19
state=stopped_uncertain
task_ids=(5, 6, 7)
item_count=3
all item states=uncertain/manual_review_required
all task states=submission_failed
all attempts=1
no active sibling run
```

- [ ] **Step 4: Invoke the repository method once**

Use `create_connection_factory`, `migrate`, and `SubmissionRepository` from the
project. Pass run `19`, exact task IDs `(5, 6, 7)`, reviewer `马允杰`, and the
sanitized redirect/readback note. This command must not import browser, HTTP,
or Ozon client modules and must not retry on exception.

- [ ] **Step 5: Verify the post-state**

Read only sanitized fields and require:

```text
run 19 state=completed
stop_requested=false
last_error_type=null
exactly 3 submitted items with both acknowledgements=true
exactly 3 submitted tasks with attempts=1
no additional submission run
no fourth task changed
```

- [ ] **Step 6: Write and commit sanitized evidence**

Record the backup filename/hash, implementation commits, pre/post states, and
verification commands. Do not include cookies, keys, headers, raw responses,
titles, or complete evidence JSON.

```powershell
git add docs/evidence/2026-07-21-run-19-reconciliation.md
git commit -m "docs: record run 19 reconciliation"
```

### Task 5: Restart and smoke-test the local dashboard

**Files:**
- No source changes expected.

- [ ] **Step 1: Restart with the existing bounded flags**

Use the same data directory and existing `--enable-submission` and
`--real-contract-diagnostic` flags. Do not trigger a submission endpoint.

- [ ] **Step 2: Verify local read-only state**

Check HTTP `200`, load `/api/submission-runs/19`, and confirm the sanitized
completed state. Confirm there are no active submission tasks and the Ozon
managed browser did not perform a new submission.

- [ ] **Step 3: Record final Git and test state**

```powershell
git status --short
git log -4 --oneline
```

Expected: only pre-existing untracked pytest/temp artifacts remain; all planned
source and evidence files are committed.

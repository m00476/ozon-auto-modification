# Ozon-839 Ten-Item Live Batch Submission Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Submit exactly ten still-eligible title repairs from approved review batch 1 to Ozon-839 in one confirmed sequential run, continuing after item-level failures while preserving per-item isolation and audit history.

**Architecture:** Reuse the existing per-item `RepairWorker`, persistent page guard, browser-context request replay, submission tables, and account coordinator. Add a bounded preview/create path that reconstructs the immutable approved membership from the earliest trusted submission snapshot, a continuation-aware failure policy, and one local UI confirmation that schedules the ten-item background run. Do not create a parallel submission engine or reuse request templates across products.

**Tech Stack:** Python 3.13, SQLite, FastAPI, Playwright over managed Chrome CDP, vanilla JavaScript, pytest, Ruff.

---

## File map

- `src/ozon_repair/submissions/models.py`: immutable batch preview and item records.
- `src/ozon_repair/repositories/submissions.py`: approved-snapshot reconstruction, ten-item selection, atomic run creation, continuation-aware persistence.
- `src/ozon_repair/submissions/errors.py`: shared error taxonomy that avoids a web/service import cycle.
- `src/ozon_repair/repair/browser_requests.py`: distinguish explicit Ozon rejection from response-contract drift.
- `src/ozon_repair/repair/worker.py`: distinguish safe preflight retry, item failure, and fatal template drift.
- `src/ozon_repair/submissions/service.py`: bounded sequential orchestration and consecutive-system-error counter.
- `src/ozon_repair/web/services.py`: account reservation, managed Chrome preflight, and background-run ownership.
- `src/ozon_repair/main.py`: strict fixed-target preview/start routes.
- `src/ozon_repair/web/templates/index.html`: ten-item preview/start controls.
- `src/ozon_repair/web/static/app.js`: one-confirmation workflow, polling, and separated result counts.
- `docs/runbooks/ozon-839-ten-item-live-submission.md`: exact local and live acceptance procedure.
- Existing unit/integration test files are extended; no separate fake production implementation is added.

### Task 1: Reconstruct and preview the bounded approved selection

**Files:**
- Modify: `src/ozon_repair/submissions/models.py`
- Modify: `src/ozon_repair/repositories/submissions.py`
- Test: `tests/unit/test_submission_repository.py`

- [ ] **Step 1: Extend the repository fixture to create at least twelve approved tasks**

Change only the helper signature and loop bound; leave every insert statement unchanged:

```diff
-def _approved_review_database(tmp_path) -> ApprovedReviewDatabase:  # type: ignore[no-untyped-def]
+def _approved_review_database(
+    tmp_path, task_count: int = 3
+) -> ApprovedReviewDatabase:  # type: ignore[no-untyped-def]
@@
-        for position in range(1, 4):
+        for position in range(1, task_count + 1):
```

Add a helper that creates and safely terminates the original full approved snapshot:

```python
def _canonical_submission_snapshot(database: ApprovedReviewDatabase) -> int:
    repository = SubmissionRepository(database.factory)  # type: ignore[arg-type]
    run = repository.create(ScanTarget(1, 1), database.batch_id)
    repository.request_stop(run.id)
    return run.id
```

- [ ] **Step 2: Write failing tests for deterministic preview selection**

```python
def test_batch_preview_uses_approved_order_and_skips_ineligible_tasks(tmp_path) -> None:
    database = _approved_review_database(tmp_path, task_count=12)
    _canonical_submission_snapshot(database)
    with closing(database.factory()) as connection, connection:  # type: ignore[operator]
        connection.execute(
            "UPDATE repair_tasks SET status='submitted', attempts=1, submitted_at=? WHERE id=?",
            ("2026-07-21T00:00:00+00:00", database.task_ids[0]),
        )
        connection.execute(
            "UPDATE repair_tasks SET status='page_changed', attempts=1 WHERE id=?",
            (database.task_ids[1],),
        )

    preview = SubmissionRepository(database.factory).preview_batch(  # type: ignore[arg-type]
        ScanTarget(1, 1), database.batch_id, limit=10
    )

    assert preview.limit == 10
    assert [item.task_id for item in preview.items] == list(database.task_ids[2:12])
    assert len(preview.selection_digest) == 64
    assert preview.account_id == 1 and preview.shop_id == 1


def test_batch_preview_rejects_drift_from_canonical_approved_snapshot(tmp_path) -> None:
    database = _approved_review_database(tmp_path, task_count=12)
    _canonical_submission_snapshot(database)
    with closing(database.factory()) as connection, connection:  # type: ignore[operator]
        connection.execute(
            "UPDATE repair_tasks SET proposed_name='Drifted' WHERE id=?",
            (database.task_ids[4],),
        )

    with pytest.raises(SubmissionConflict, match="approved snapshot"):
        SubmissionRepository(database.factory).preview_batch(  # type: ignore[arg-type]
            ScanTarget(1, 1), database.batch_id, limit=10
        )
```

- [ ] **Step 3: Run the tests and verify the missing API failure**

Run:

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest tests\unit\test_submission_repository.py -q -p no:cacheprovider --basetemp .pytest-ten-preview-red
```

Expected: FAIL because `SubmissionRepository.preview_batch` and preview models do not exist.

- [ ] **Step 4: Add immutable preview models**

Add `from collections.abc import Sequence` and these records to `submissions/models.py`:

```python
@dataclass(frozen=True)
class SubmissionCandidate:
    position: int
    task_id: int
    item_id: str
    offer_id: str
    original_name: str
    proposed_name: str


@dataclass(frozen=True)
class SubmissionBatchPreview:
    account_id: int
    shop_id: int
    review_batch_id: int
    limit: int
    approved_digest: str
    selection_digest: str
    items: Sequence[SubmissionCandidate]
```

- [ ] **Step 5: Implement approved snapshot reconstruction and selection**

Add public `preview_batch()` and private helpers to `SubmissionRepository`. The canonical source is the earliest existing submission run for the approved batch. That run was created only after the full review digest passed. If no historical run exists, use the current full approved ready set and require its count and digest to match the review batch.

```python
def preview_batch(
    self,
    target: ScanTarget,
    review_batch_id: int,
    *,
    limit: int,
) -> SubmissionBatchPreview:
    if limit != 10:
        raise SubmissionConflict("Live batch limit must be exactly 10")
    with closing(self._connection_factory()) as connection:
        connection.execute("BEGIN")
        self._validate_target(connection, target)
        batch = self._approved_batch(connection, target, review_batch_id)
        canonical = self._canonical_approved_candidates(
            connection, target, review_batch_id, batch
        )
        eligible = [candidate for candidate in canonical if candidate["eligible"]]
        if len(eligible) < limit:
            raise SubmissionConflict("Fewer than 10 approved ready tasks remain")
        selected = eligible[:limit]
        items = tuple(
            SubmissionCandidate(
                position=position,
                task_id=int(candidate["task_id"]),
                item_id=str(candidate["item_id"]),
                offer_id=str(candidate["offer_id"]),
                original_name=str(candidate["current_name"]),
                proposed_name=str(candidate["proposed_name"]),
            )
            for position, candidate in enumerate(selected, start=1)
        )
        return SubmissionBatchPreview(
            account_id=target.account_id,
            shop_id=target.shop_id,
            review_batch_id=review_batch_id,
            limit=limit,
            approved_digest=str(batch["candidate_digest"]),
            selection_digest=self._selection_digest(items),
            items=items,
        )
```

The canonical query must return the earliest run's item order and current task eligibility in one bounded result:

```sql
SELECT sri.task_id, sri.item_id, sri.offer_id, sri.original_name,
       sri.proposed_name, rt.status, rt.attempts, rt.submitted_at
FROM submission_run_items AS sri
JOIN submission_runs AS sr ON sr.id=sri.run_id
JOIN repair_tasks AS rt ON rt.id=sri.task_id
WHERE sr.id=(
    SELECT min(id) FROM submission_runs WHERE review_batch_id=?
)
ORDER BY sri.position
```

Require the canonical run's `candidate_digest` and item count to equal the approved review batch. Require every historical item ID, old title, and proposed title to still match its `repair_tasks`, `translations`, and `product_errors` records. Set `eligible` only for `status='ready'`, `attempts=0`, and `submitted_at IS NULL`. Build `_selection_digest()` from position, task ID, item ID, offer ID, old title, and proposed title using canonical JSON plus SHA-256.

- [ ] **Step 6: Run focused tests**

Run:

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest tests\unit\test_submission_repository.py -q -p no:cacheprovider --basetemp .pytest-ten-preview-green
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m ruff check src\ozon_repair\submissions\models.py src\ozon_repair\repositories\submissions.py tests\unit\test_submission_repository.py
```

Expected: all focused tests pass and Ruff prints `All checks passed!`.

- [ ] **Step 7: Commit Task 1**

```powershell
git add src/ozon_repair/submissions/models.py src/ozon_repair/repositories/submissions.py tests/unit/test_submission_repository.py
git commit -m "feat: preview bounded approved submission batch"
```

### Task 2: Create exactly one confirmed ten-item run atomically

**Files:**
- Modify: `src/ozon_repair/repositories/submissions.py`
- Test: `tests/unit/test_submission_repository.py`

- [ ] **Step 1: Write failing creation and stale-preview tests**

```python
def test_create_batch_snapshots_exactly_ten_items_in_running_state(tmp_path) -> None:
    database = _approved_review_database(tmp_path, task_count=12)
    _canonical_submission_snapshot(database)
    repository = SubmissionRepository(database.factory)  # type: ignore[arg-type]
    preview = repository.preview_batch(ScanTarget(1, 1), database.batch_id, limit=10)

    run = repository.create_batch(
        ScanTarget(1, 1),
        database.batch_id,
        limit=10,
        reviewer_name="马允杰",
        expected_selection_digest=preview.selection_digest,
    )
    detail = repository.get(run.id)

    assert run.state is SubmissionState.RUNNING
    assert run.canary_task_id is None
    assert run.confirmed_by == "马允杰"
    assert run.total_count == 10
    assert [item.task_id for item in detail.items] == [
        item.task_id for item in preview.items
    ]


def test_create_batch_rejects_stale_selection_digest(tmp_path) -> None:
    database = _approved_review_database(tmp_path, task_count=12)
    _canonical_submission_snapshot(database)
    repository = SubmissionRepository(database.factory)  # type: ignore[arg-type]

    with pytest.raises(SubmissionConflict, match="selection changed"):
        repository.create_batch(
            ScanTarget(1, 1), database.batch_id, limit=10,
            reviewer_name="马允杰", expected_selection_digest="0" * 64,
        )
```

- [ ] **Step 2: Run the tests and verify they fail**

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest tests\unit\test_submission_repository.py -q -p no:cacheprovider --basetemp .pytest-ten-create-red
```

Expected: FAIL because `create_batch` is missing.

- [ ] **Step 3: Implement atomic creation from a revalidated preview**

Add `create_batch()` without changing legacy `create()`:

```python
def create_batch(
    self,
    target: ScanTarget,
    review_batch_id: int,
    *,
    limit: int,
    reviewer_name: str,
    expected_selection_digest: str,
) -> SubmissionRun:
    reviewer = " ".join(reviewer_name.split())
    if not reviewer or len(reviewer) > 128:
        raise SubmissionConflict("Batch confirmation reviewer is invalid")
    with closing(self._connection_factory()) as connection:
        try:
            connection.execute("BEGIN IMMEDIATE")
            preview = self._preview_batch_in_transaction(
                connection, target, review_batch_id, limit=limit
            )
            if preview.selection_digest != expected_selection_digest:
                raise SubmissionConflict("Approved batch selection changed before start")
            now = self._clock().isoformat()
            cursor = connection.execute(
                """INSERT INTO submission_runs
                   (review_batch_id, account_id, shop_id, candidate_digest,
                    state, canary_task_id, stop_requested, confirmed_by,
                    created_at, updated_at, canary_confirmed_at)
                   VALUES (?, ?, ?, ?, ?, NULL, 0, ?, ?, ?, ?)""",
                (
                    review_batch_id, target.account_id, target.shop_id,
                    preview.selection_digest, SubmissionState.RUNNING,
                    reviewer, now, now, now,
                ),
            )
            run_id = int(cursor.lastrowid)
            for item in preview.items:
                connection.execute(
                    """INSERT INTO submission_run_items
                       (run_id, task_id, position, item_id, offer_id,
                        original_name, proposed_name, state)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        run_id, item.task_id, item.position, item.item_id,
                        item.offer_id, item.original_name, item.proposed_name,
                        SubmissionItemState.PENDING,
                    ),
                )
            connection.commit()
            return self._load_run(connection, run_id)
        except sqlite3.IntegrityError as error:
            connection.rollback()
            raise SubmissionConflict(
                "A submission run already exists for this shop"
            ) from error
        except Exception:
            connection.rollback()
            raise
```

Do not set `canary_task_id`; `NULL` is the durable marker that this is a one-confirmation bounded run. `candidate_digest` stores the selected ten-item digest, not the full 64-item review digest.

- [ ] **Step 4: Prove concurrent/stale requests cannot create two active runs**

```python
def test_create_batch_rejects_second_active_run(tmp_path) -> None:
    database = _approved_review_database(tmp_path, task_count=12)
    _canonical_submission_snapshot(database)
    repository = SubmissionRepository(database.factory)  # type: ignore[arg-type]
    preview = repository.preview_batch(ScanTarget(1, 1), database.batch_id, limit=10)
    repository.create_batch(
        ScanTarget(1, 1), database.batch_id, limit=10,
        reviewer_name="马允杰", expected_selection_digest=preview.selection_digest,
    )

    with pytest.raises(SubmissionConflict, match="already exists"):
        repository.create_batch(
            ScanTarget(1, 1), database.batch_id, limit=10,
            reviewer_name="马允杰",
            expected_selection_digest=preview.selection_digest,
        )


def test_create_batch_rejects_task_drift_after_preview(tmp_path) -> None:
    database = _approved_review_database(tmp_path, task_count=12)
    _canonical_submission_snapshot(database)
    repository = SubmissionRepository(database.factory)  # type: ignore[arg-type]
    preview = repository.preview_batch(ScanTarget(1, 1), database.batch_id, limit=10)
    with closing(database.factory()) as connection, connection:  # type: ignore[operator]
        connection.execute(
            "UPDATE repair_tasks SET proposed_name='Changed' WHERE id=?",
            (preview.items[0].task_id,),
        )

    with pytest.raises(SubmissionConflict, match="approved snapshot"):
        repository.create_batch(
            ScanTarget(1, 1), database.batch_id, limit=10,
            reviewer_name="马允杰",
            expected_selection_digest=preview.selection_digest,
        )
```

- [ ] **Step 5: Run tests and commit**

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest tests\unit\test_submission_repository.py -q -p no:cacheprovider --basetemp .pytest-ten-create-green
git add src/ozon_repair/repositories/submissions.py tests/unit/test_submission_repository.py
git commit -m "feat: create confirmed ten-item submission runs"
```

### Task 3: Persist item failures without always stopping the run

**Files:**
- Modify: `src/ozon_repair/repositories/submissions.py`
- Test: `tests/unit/test_submission_repository.py`

- [ ] **Step 1: Write failing continuation tests**

```python
def test_continuable_item_failure_keeps_bounded_run_claimable(tmp_path) -> None:
    database = _approved_review_database(tmp_path, task_count=12)
    _canonical_submission_snapshot(database)
    repository = SubmissionRepository(database.factory)  # type: ignore[arg-type]
    preview = repository.preview_batch(ScanTarget(1, 1), database.batch_id, limit=10)
    run = repository.create_batch(
        ScanTarget(1, 1), database.batch_id, limit=10,
        reviewer_name="马允杰", expected_selection_digest=preview.selection_digest,
    )
    first = repository.claim_next(run.id)
    assert first is not None

    continued = repository.record_failure(
        run.id, first.task_id, uncertain=False,
        error_type="InvalidTitle", error_message="rejected",
        task_status=TaskStatus.PAGE_CHANGED, continue_run=True,
    )
    second = repository.claim_next(run.id)

    assert continued.state is SubmissionState.RUNNING
    assert second is not None and second.position == 2


def test_continuable_last_failure_completes_run(tmp_path) -> None:
    database = _approved_review_database(tmp_path, task_count=10)
    _canonical_submission_snapshot(database)
    repository = SubmissionRepository(database.factory)  # type: ignore[arg-type]
    preview = repository.preview_batch(ScanTarget(1, 1), database.batch_id, limit=10)
    run = repository.create_batch(
        ScanTarget(1, 1), database.batch_id, limit=10,
        reviewer_name="马允杰", expected_selection_digest=preview.selection_digest,
    )
    for expected_position in range(1, 10):
        item = repository.claim_next(run.id)
        assert item is not None and item.position == expected_position
        repository.record_submitted(run.id, item.task_id)
    last = repository.claim_next(run.id)
    assert last is not None and last.position == 10

    completed = repository.record_failure(
        run.id, last.task_id, uncertain=False,
        error_type="InvalidTitle", error_message="rejected",
        task_status=TaskStatus.PAGE_CHANGED, continue_run=True,
    )

    assert completed.state is SubmissionState.COMPLETED
    assert repository.get(run.id).items[-1].state is SubmissionItemState.FAILED
```

- [ ] **Step 2: Run the focused test and verify the unexpected keyword failure**

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest tests\unit\test_submission_repository.py -q -p no:cacheprovider --basetemp .pytest-ten-continue-red
```

Expected: FAIL because `record_failure()` has no `continue_run` parameter.

- [ ] **Step 3: Add continuation-aware terminal persistence**

Extend the signature with a default that preserves all legacy canary behavior:

```python
def record_failure(
    self,
    run_id: int,
    task_id: int,
    *,
    uncertain: bool,
    error_type: str,
    error_message: str,
    task_status: TaskStatus = TaskStatus.SUBMISSION_FAILED,
    update_ack: bool | None = None,
    draft_ack: bool | None = None,
    evidence: dict[str, object] | None = None,
    continue_run: bool = False,
) -> SubmissionRun:
```

After persisting the item, choose the run state transactionally:

```python
pending = connection.execute(
    "SELECT count(*) FROM submission_run_items WHERE run_id=? AND state=?",
    (run_id, SubmissionItemState.PENDING),
).fetchone()[0]
run_row = connection.execute(
    "SELECT state, stop_requested, canary_task_id FROM submission_runs WHERE id=?",
    (run_id,),
).fetchone()
may_continue = (
    continue_run
    and run_row[0] == SubmissionState.RUNNING
    and not run_row[1]
    and run_row[2] is None
)
if may_continue and pending:
    state, stop_requested, completed_at = SubmissionState.RUNNING, 0, None
elif may_continue:
    state, stop_requested, completed_at = SubmissionState.COMPLETED, 0, now
else:
    state = (
        SubmissionState.STOPPED_UNCERTAIN
        if manual_review else SubmissionState.STOPPED
    )
    stop_requested, completed_at = 1, now
```

Always keep the item `UNCERTAIN` when a write may have occurred. `continue_run=True` only controls whether another distinct pending item may be claimed; it never makes the uncertain item retryable.

- [ ] **Step 4: Keep legacy stop behavior covered**

Retain and run `test_failure_stops_run_and_prevents_new_claim`. Add this assertion after its existing detail assertions:

```python
with closing(database.factory()) as connection:  # type: ignore[operator]
    stop_requested = connection.execute(
        "SELECT stop_requested FROM submission_runs WHERE id=?", (run.id,)
    ).fetchone()[0]
assert stop_requested == 1
```

- [ ] **Step 5: Run tests and commit**

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest tests\unit\test_submission_repository.py -q -p no:cacheprovider --basetemp .pytest-ten-continue-green
git add src/ozon_repair/repositories/submissions.py tests/unit/test_submission_repository.py
git commit -m "feat: continue bounded runs after item failures"
```

### Task 4: Classify rejection, retry-safe preflight, and fatal contract drift

**Files:**
- Create: `src/ozon_repair/submissions/errors.py`
- Modify: `src/ozon_repair/repair/browser_requests.py`
- Modify: `src/ozon_repair/repair/worker.py`
- Modify: `src/ozon_repair/web/services.py`
- Test: `tests/unit/test_browser_requests.py`
- Test: `tests/unit/test_repair_worker.py`
- Test: `tests/unit/test_local_submission_service.py`

- [ ] **Step 1: Write failing exception-classification tests**

```python
async def test_explicit_update_rejection_is_not_contract_drift() -> None:
    page = FakePage()
    page.request.fetch_responses["/api/v1/item/update"] = (False, 422, "{}")
    with pytest.raises(SubmissionRejected, match="status 422"):
        await BrowserRequestTransport(page).replay_final(
            request(
                "/api/v1/item/update",
                {"item_id": "5481494754", "name": "Пеналы"},
            ),
            request("/api/draft_storage/complete", {"guid": "draft-1"}),
            item_id="5481494754", company_id="3510821",
        )


async def test_invalid_success_ack_is_fatal_contract_drift() -> None:
    page = FakePage()
    page.request.fetch_responses["/api/v1/item/update"] = (
        True, 200, '[{"item_id":"other"}]',
    )
    with pytest.raises(ResponseContractMismatch, match="acknowledgement"):
        await BrowserRequestTransport(page).replay_final(
            request(
                "/api/v1/item/update",
                {"item_id": "5481494754", "name": "Пеналы"},
            ),
            request("/api/draft_storage/complete", {"guid": "draft-1"}),
            item_id="5481494754", company_id="3510821",
        )


async def test_template_contract_mismatch_raises_fatal_error(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.update_request_payload["duplicate"] = {"name": "Original"}
    with pytest.raises(SubmissionContractChanged):
        await RepairWorker(**worker_deps).submit_validated_fixture()
    assert worker_deps.page.replayed_paths == []
```

- [ ] **Step 2: Run tests and verify imports fail**

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest tests\unit\test_browser_requests.py tests\unit\test_repair_worker.py -q -p no:cacheprovider --basetemp .pytest-ten-errors-red
```

Expected: collection or assertion failure because the new exception classes do not exist.

- [ ] **Step 3: Add a cycle-free shared taxonomy**

Create `submissions/errors.py`:

```python
class SubmissionRejected(RuntimeError):
    """Ozon explicitly rejected one item's request."""


class SafePreflightTemporaryError(RuntimeError):
    """A temporary failure occurred before any real replay began."""


class SubmissionContractChanged(RuntimeError):
    """The approved Seller write contract can no longer be proven."""


class FatalSubmissionError(RuntimeError):
    """The account-owned submission environment cannot continue safely."""
```

Move `SubmissionPageCleanupError` to this module as a subclass of `FatalSubmissionError`, and import it from `web/services.py` so existing callers keep the same public name.

- [ ] **Step 4: Split explicit HTTP rejection from malformed acknowledgement**

In `BrowserRequestTransport`:

```python
if not update_response.ok:
    raise SubmissionRejected(
        f"item update was rejected with status {update_response.status}"
    )
if not self._contains_item_id(update_response.body, item_id):
    raise ResponseContractMismatch("item id acknowledgement is invalid")

if not complete_response.ok:
    raise SubmissionRejected(
        f"draft completion was rejected with status {complete_response.status}"
    )
if complete_response.body != {}:
    raise ResponseContractMismatch("complete acknowledgement is invalid")
```

Apply the same explicit-rejection rule to optional draft replay. Keep redirects and malformed success bodies as contract mismatches.

- [ ] **Step 5: Mark only pre-replay temporary failures as retry-safe**

In `RepairWorker.submit`, keep a strict boundary: navigation, control lookup, old-title verification, local guarded capture, and payload patching happen before any `replay_draft`/`replay_final` call. Convert only timeout/temporary browser failures inside that pre-replay block to `SafePreflightTemporaryError`. Convert `ContractMismatch` and `UnexpectedWriteRequest` to `SubmissionContractChanged`. Do not wrap exceptions raised after replay begins.

```python
except (ContractMismatch, UnexpectedWriteRequest) as error:
    raise SubmissionContractChanged(
        "captured submission template is invalid"
    ) from error
except TimeoutError as error:
    raise SafePreflightTemporaryError(
        "submission preflight temporarily failed"
    ) from error
```

Keep `ConcurrentEdit`, `InvalidTitle`, and item-specific missing controls as their existing definite item failures.

- [ ] **Step 6: Run focused tests and commit**

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest tests\unit\test_browser_requests.py tests\unit\test_repair_worker.py tests\unit\test_local_submission_service.py -q -p no:cacheprovider --basetemp .pytest-ten-errors-green
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m ruff check src\ozon_repair\submissions\errors.py src\ozon_repair\repair\browser_requests.py src\ozon_repair\repair\worker.py src\ozon_repair\web\services.py
git add src/ozon_repair/submissions/errors.py src/ozon_repair/repair/browser_requests.py src/ozon_repair/repair/worker.py src/ozon_repair/web/services.py tests/unit/test_browser_requests.py tests/unit/test_repair_worker.py tests/unit/test_local_submission_service.py
git commit -m "feat: classify bounded submission failures"
```

### Task 5: Orchestrate ten items with one retry and a three-system-error stop

**Files:**
- Modify: `src/ozon_repair/submissions/service.py`
- Test: `tests/unit/test_submission_service.py`

- [ ] **Step 1: Expand the fake repository to record continuation decisions**

Add this constructor and extend the fake `record_failure` signature with `continue_run: bool = False`:

```python
@classmethod
def for_bounded_batch(cls, *, total: int) -> "FakeSubmissionRepository":
    repository = cls()
    repository.run = replace(
        repository.run,
        state=SubmissionState.RUNNING,
        total_count=total,
        canary_task_id=None,
        confirmed_by="马允杰",
        canary_confirmed_at=NOW,
    )
    repository.items = [_item(task_id, task_id) for task_id in range(1, total + 1)]
    repository.next_items = repository.items.copy()
    repository.failures = []
    return repository


def record_failure(
    self,
    run_id: int,
    task_id: int,
    *,
    uncertain: bool,
    error_type: str,
    error_message: str,
    task_status: TaskStatus = TaskStatus.SUBMISSION_FAILED,
    update_ack: bool | None = None,
    draft_ack: bool | None = None,
    evidence: dict[str, object] | None = None,
    continue_run: bool = False,
) -> SubmissionRun:
    self.failures.append((task_id, uncertain, error_type, continue_run))
    self.failure_evidence.append(evidence)
    self.run = replace(
        self.run,
        state=(
            SubmissionState.RUNNING
            if continue_run
            else SubmissionState.STOPPED_UNCERTAIN
            if uncertain
            else SubmissionState.STOPPED
        ),
    )
    return self.run
```

For bounded instances, `claim_next()` consumes `next_items` starting at position 1. Keep the existing constructor and canary assertions unchanged for legacy tests.

- [ ] **Step 2: Write failing policy tests**

```python
@pytest.mark.asyncio
async def test_batch_continues_after_business_failure() -> None:
    repository = FakeSubmissionRepository.for_bounded_batch(total=3)
    worker = FakeWorker({1: InvalidTitle("rejected")})

    result = await _service(repository, worker).run_batch(1)

    assert [call[0] for call in worker.calls] == [1, 2, 3]
    assert repository.failures[0] == (1, False, "InvalidTitle", True)
    assert result.run.state is SubmissionState.COMPLETED


@pytest.mark.asyncio
async def test_batch_stops_on_third_consecutive_system_error() -> None:
    repository = FakeSubmissionRepository.for_bounded_batch(total=5)
    worker = FakeWorker({1: TimeoutError(), 2: OSError(), 3: RuntimeError()})

    result = await _service(repository, worker).run_batch(1)

    assert [call[0] for call in worker.calls] == [1, 2, 3]
    assert [row[3] for row in repository.failures] == [True, True, False]
    assert result.run.state is SubmissionState.STOPPED_UNCERTAIN


@pytest.mark.asyncio
async def test_success_or_business_rejection_resets_system_counter() -> None:
    repository = FakeSubmissionRepository.for_bounded_batch(total=6)
    worker = FakeWorker({
        1: TimeoutError(), 2: InvalidTitle("bad"),
        4: TimeoutError(), 5: TimeoutError(),
    })

    result = await _service(repository, worker).run_batch(1)

    assert result.run.state is SubmissionState.COMPLETED
```

Add the fatal matrix:

```python
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        CompanyMismatch("wrong company"),
        SubmissionContractChanged("contract changed"),
        ResponseContractMismatch("bad acknowledgement"),
        FatalSubmissionError("account retired"),
    ],
    ids=["company", "template", "response", "account"],
)
async def test_batch_stops_immediately_on_fatal_error(error: Exception) -> None:
    repository = FakeSubmissionRepository.for_bounded_batch(total=4)
    worker = FakeWorker({1: error})

    result = await _service(repository, worker).run_batch(1)

    assert [call[0] for call in worker.calls] == [1]
    assert repository.failures[0][3] is False
    assert result.run.state in {
        SubmissionState.STOPPED,
        SubmissionState.STOPPED_UNCERTAIN,
    }
```

- [ ] **Step 3: Add the bounded loop and disposition enum**

```python
class AttemptKind(StrEnum):
    SUCCESS = "success"
    BUSINESS_FAILURE = "business_failure"
    SYSTEM_FAILURE = "system_failure"
    FATAL_FAILURE = "fatal_failure"


async def run_batch(self, run_id: int) -> SubmissionRunDetail:
    detail = self._repository.get(run_id)
    if detail.run.state is not SubmissionState.RUNNING:
        raise SubmissionConflict("Bounded submission run is not running")
    target = ScanTarget(detail.run.account_id, detail.run.shop_id)
    consecutive_system_errors = 0
    while True:
        item = self._repository.claim_next(run_id)
        if item is None:
            return self._repository.get(run_id)
        detail, kind = await self._submit_bounded_item(
            target, run_id, item,
            consecutive_system_errors=consecutive_system_errors,
        )
        if kind is AttemptKind.SYSTEM_FAILURE:
            consecutive_system_errors += 1
        else:
            consecutive_system_errors = 0
        if detail.run.state is not SubmissionState.RUNNING:
            return detail
```

In `_submit_bounded_item`, classify before persisting:

- `InputStabilityFailed`, `ConcurrentEdit`, `InvalidTitle`, `PageChanged`, `SubmissionRejected`: business failure, definite, continue, reset system count.
- `SubmissionContractChanged`, `ResponseContractMismatch`, `CompanyMismatch`, `FatalSubmissionError`: fatal, stop immediately.
- all other exceptions and incomplete acknowledgements: system failure, uncertain, continue only while the next count is below 3.

- [ ] **Step 4: Retry exactly once only for safe preflight**

Create a new worker for each attempt:

```python
for attempt in range(2):
    worker = self._worker_factory(target, hooks)
    try:
        result = await worker.submit(
            item_id=item.item_id,
            expected_old_name=item.original_name,
            new_name=item.proposed_name,
            company_id=company_id,
            offer_id=item.offer_id,
        )
        break
    except SafePreflightTemporaryError as error:
        if attempt == 0:
            continue
        next_count = consecutive_system_errors + 1
        self._repository.record_failure(
            run_id,
            item.task_id,
            uncertain=False,
            error_type=type(error).__name__,
            error_message=self._redact(str(error)),
            continue_run=next_count < 3,
        )
        return self._repository.get(run_id), AttemptKind.SYSTEM_FAILURE
```

No other exception is retried. Add this test using a factory that returns the listed workers in order:

```python
@pytest.mark.asyncio
async def test_safe_preflight_retries_once_with_a_new_worker() -> None:
    repository = FakeSubmissionRepository.for_bounded_batch(total=1)
    workers = [
        FakeWorker({1: SafePreflightTemporaryError("temporary")}),
        FakeWorker({1: SubmissionResult.ACCEPTED}),
    ]
    created: list[FakeWorker] = []

    def factory(target: ScanTarget, hooks: SubmissionHooks) -> FakeWorker:
        worker = workers[len(created)]
        worker.hooks = hooks
        created.append(worker)
        return worker

    service = SubmissionService(
        repository=repository,
        worker_factory=factory,
        company_id_for_target=lambda target: "company-1",
        redact=str,
    )
    result = await service.run_batch(1)

    assert len(created) == 2
    assert repository.submitted == [1]
    assert repository.failures == []
    assert result.run.state is SubmissionState.COMPLETED
```

- [ ] **Step 5: Preserve canary behavior**

Do not change `submit_canary()` or `confirm_and_continue()` semantics. Existing tests must continue proving that legacy confirmed batches stop on their first error. The new continuation policy is reachable only through `run_batch()` on a run with `canary_task_id is None`.

- [ ] **Step 6: Run tests and commit**

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest tests\unit\test_submission_service.py tests\unit\test_submission_repository.py -q -p no:cacheprovider --basetemp .pytest-ten-policy-green
git add src/ozon_repair/submissions/service.py tests/unit/test_submission_service.py
git commit -m "feat: run bounded submissions with continuation policy"
```

### Task 6: Reserve the account and expose fixed-target background APIs

**Files:**
- Modify: `src/ozon_repair/web/services.py`
- Modify: `src/ozon_repair/main.py`
- Test: `tests/unit/test_local_submission_service.py`
- Test: `tests/integration/test_submission_routes.py`
- Test: `tests/integration/test_submission_fail_closed.py`

- [ ] **Step 1: Write route-contract tests before implementation**

```python
def test_batch_preview_is_fixed_to_839_and_ten_items(client) -> None:
    response = client.post(
        "/api/submission-runs/batch-preview",
        headers=_csrf(client),
        json={
            "account_id": 1, "shop_id": 1,
            "review_batch_id": 1, "limit": 10,
            "confirmed": True,
        },
    )
    assert response.status_code == 200
    assert len(response.json()["items"]) == 10


@pytest.mark.parametrize(
    "field,value",
    [("account_id", 2), ("shop_id", 2), ("review_batch_id", 2), ("limit", 100)],
)
def test_batch_routes_reject_scope_expansion(client, field, value) -> None:
    payload = {
        "account_id": 1, "shop_id": 1,
        "review_batch_id": 1, "limit": 10,
        "confirmed": True,
    }
    payload[field] = value
    assert client.post(
        "/api/submission-runs/batch-preview",
        headers=_csrf(client), json=payload,
    ).status_code == 422
```

Add an async route test that holds the fake batch core on an event:

```python
class GatedBatchReservation:
    run_id = 7

    def __init__(self, coordinator: AccountOperationCoordinator) -> None:
        self.lease = coordinator.acquire(1)
        self.entered = asyncio.Event()
        self.release_event = asyncio.Event()

    async def execute(self) -> SubmissionRunDetail:
        self.entered.set()
        try:
            await self.release_event.wait()
            return _detail(SubmissionState.COMPLETED)
        finally:
            self.lease.release()

    def release(self) -> None:
        self.lease.release()


class BatchSubmissionSpy(SubmissionSpy):
    def __init__(self, coordinator: AccountOperationCoordinator) -> None:
        super().__init__()
        self.coordinator = coordinator
        self.reservation: GatedBatchReservation | None = None

    def reserve_batch(self, *args: object, **kwargs: object) -> GatedBatchReservation:
        self.reservation = GatedBatchReservation(self.coordinator)
        return self.reservation


def _local_batch_app(tmp_path):  # type: ignore[no-untyped-def]
    coordinator = AccountOperationCoordinator()
    service = BatchSubmissionSpy(coordinator)
    app = create_app(
        AppSettings(data_dir=tmp_path, submission_enabled=True),
        AppDependencies(submissions=service),
    )
    return app, coordinator, service


@pytest.mark.asyncio
async def test_batch_start_holds_account_reservation_until_task_finishes(tmp_path) -> None:
    app, coordinator, service = _local_batch_app(tmp_path)
    payload = {
        "account_id": 1, "shop_id": 1, "review_batch_id": 1,
        "limit": 10, "reviewer_name": "马允杰",
        "selection_digest": "a" * 64, "confirmed": True,
    }
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as web:
            first = await web.post(
                "/api/submission-runs/batch",
                headers={"X-CSRF-Token": app.state.csrf_token}, json=payload,
            )
            assert first.status_code == 202
            assert first.json() == {"run_id": 7, "state": "scheduled"}
            assert service.reservation is not None
            await asyncio.wait_for(service.reservation.entered.wait(), timeout=0.5)
            second = await web.post(
                "/api/submission-runs/batch",
                headers={"X-CSRF-Token": app.state.csrf_token}, json=payload,
            )
            assert second.status_code == 409
            with pytest.raises(AccountOperationConflict):
                coordinator.acquire(1)
            service.reservation.release_event.set()
            await app.state.submission_tasks[7]
```

- [ ] **Step 2: Run route tests and verify 404/422 failures**

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest tests\integration\test_submission_routes.py tests\integration\test_submission_fail_closed.py -q -p no:cacheprovider --basetemp .pytest-ten-api-red
```

- [ ] **Step 3: Add strict request models**

In `main.py`:

```python
class SubmissionBatchPreviewRequest(BaseModel):
    model_config = ConfigDict(strict=True)
    account_id: Literal[1]
    shop_id: Literal[1]
    review_batch_id: Literal[1]
    limit: Literal[10]
    confirmed: Literal[True]


class SubmissionBatchStartRequest(SubmissionBatchPreviewRequest):
    reviewer_name: str = Field(min_length=1, max_length=128)
    selection_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
```

Keep submission-disabled mode returning 403 before preview/create side effects. All POSTs retain the existing CSRF middleware.

- [ ] **Step 4: Add a transferable bounded-run reservation**

Extend `SubmissionControlService` with `preview_batch()` and `reserve_batch()`. Implement `_LocalBatchReservation` using the existing `AccountOperationLease` pattern:

```python
@dataclass
class _LocalBatchReservation:
    service: LocalSubmissionService
    run_id: int
    account_id: int
    lease: AccountOperationLease
    _started: bool = field(default=False, init=False, repr=False)

    async def execute(self) -> SubmissionRunDetail:
        if self._started:
            raise SubmissionConflict("batch reservation is already used")
        self._started = True
        try:
            async with self.service._account_lock(self.account_id):
                detail = self.service.repository.get(self.run_id)
                target = ScanTarget(detail.run.account_id, detail.run.shop_id)
                core = await self.service._service_for(target)
                return await core.run_batch(self.run_id)
        except BaseException:
            self.service.repository.request_stop(self.run_id)
            raise
        finally:
            self.lease.release()

    def release(self) -> None:
        self.service.repository.request_stop(self.run_id)
        self.lease.release()
```

`LocalSubmissionService.reserve_batch()` acquires the account coordinator lease first, calls `repository.create_batch()` inside `try`, and releases the lease on every creation failure. This prevents scan, login, discovery, canary, or another batch operation from overlapping the same account.

- [ ] **Step 5: Add preview/start routes using the existing task registry**

```python
@app.post("/api/submission-runs/batch-preview")
async def preview_submission_batch(
    payload: SubmissionBatchPreviewRequest,
    x_csrf_token: str = Header(default=""),
):
    service = require_submission()
    return asdict(service.preview_batch(
        ScanTarget(payload.account_id, payload.shop_id),
        payload.review_batch_id,
        limit=payload.limit,
    ))


@app.post("/api/submission-runs/batch", status_code=202)
async def start_submission_batch(
    payload: SubmissionBatchStartRequest,
    x_csrf_token: str = Header(default=""),
):
    service = require_submission()
    reservation = service.reserve_batch(
        ScanTarget(payload.account_id, payload.shop_id),
        payload.review_batch_id,
        limit=payload.limit,
        reviewer_name=payload.reviewer_name,
        expected_selection_digest=payload.selection_digest,
    )
    run_id = reservation.run_id
    try:
        task = asyncio.create_task(reservation.execute())
    except BaseException:
        reservation.release()
        raise
    app.state.submission_tasks[run_id] = task
    task.add_done_callback(
        lambda done: _finalize_submission_task(
            app.state.submission_tasks, run_id, done, reservation
        )
    )
    return {"run_id": run_id, "state": "scheduled"}
```

Reject this route when `real_contract_diagnostic` is enabled; diagnostic mode remains single-item only.

- [ ] **Step 6: Run route, local-service, and shutdown tests**

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest tests\unit\test_local_submission_service.py tests\integration\test_submission_routes.py tests\integration\test_submission_fail_closed.py tests\integration\test_app_lifespan.py -q -p no:cacheprovider --basetemp .pytest-ten-api-green
```

Expected: all pass; cancellation releases the lease, requests stop on the active run, and no later item is claimed after shutdown.

- [ ] **Step 7: Commit Task 6**

```powershell
git add src/ozon_repair/web/services.py src/ozon_repair/main.py tests/unit/test_local_submission_service.py tests/integration/test_submission_routes.py tests/integration/test_submission_fail_closed.py tests/integration/test_app_lifespan.py
git commit -m "feat: expose fixed ten-item submission run"
```

### Task 7: Add the one-confirmation dashboard workflow

**Files:**
- Modify: `src/ozon_repair/web/templates/index.html`
- Modify: `src/ozon_repair/web/static/app.js`
- Modify: `src/ozon_repair/web/static/styles.css` only if the existing layout cannot fit the controls
- Test: `tests/integration/test_submission_ui.py`

- [ ] **Step 1: Write failing UI contract tests**

Assert the rendered page contains:

```python
assert 'data-submission="preview-batch"' in response.text
assert 'data-submission="start-batch"' in response.text
assert "预览 10 个真实提交商品" in response.text
assert "开始 10 个真实提交" in response.text
```

Add JavaScript source assertions:

```python
script = client.get("/static/app.js").text
assert "/api/submission-runs/batch-preview" in script
assert "/api/submission-runs/batch" in script
assert "selection_digest" in script
assert "开始 Ozon-839 十商品真实提交" in script
for state in ("submitted", "failed", "uncertain", "pending"):
    assert f"item.state==='{state}'" in script
assert "innerHTML" not in script
```

- [ ] **Step 2: Run the UI test and verify it fails**

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest tests\integration\test_submission_ui.py -q -p no:cacheprovider --basetemp .pytest-ten-ui-red
```

- [ ] **Step 3: Add preview and start controls**

Add two buttons next to the existing controlled submission controls:

```html
<button type="button" data-submission="preview-batch" disabled>
  预览 10 个真实提交商品
</button>
<button type="button" data-submission="start-batch" disabled>
  开始 10 个真实提交
</button>
```

Keep legacy canary controls available but do not invoke them from the new flow.

- [ ] **Step 4: Implement one-confirmation client behavior**

Maintain a separate `submissionBatchPreview` object. Preview performs no Ozon access and renders its ten items using the existing safe `textContent` table construction. Start requires reviewer name and exact preview digest:

```javascript
submissionStartBatch.onclick=async()=>{
  const target=selectedTarget();
  const preview=submissionBatchPreview;
  const reviewer=reviewerName.value.trim();
  if(!target||!preview||!reviewer)return;
  if(!window.confirm(
    '将对 Ozon-839 连续真实提交这 10 个标题；单品失败会按规则继续。确认开始？'
  ))return;
  const scheduled=await api('/api/submission-runs/batch','POST',{
    account_id:target.accountId,
    shop_id:target.shopId,
    review_batch_id:reviewBatch.batch_id,
    limit:10,
    reviewer_name:reviewer,
    selection_digest:preview.selection_digest,
    confirmed:true,
  });
  submissionStatus.textContent='10 商品真实提交已启动。';
  startSubmissionPolling(Number(scheduled.run_id));
};
```

Disable start when target, review batch, reviewer, or preview digest changes. Never carry a preview across account/shop selection changes.

- [ ] **Step 5: Separate final counts**

Render:

```javascript
const submitted=items.filter(item=>item.state==='submitted').length;
const failed=items.filter(item=>item.state==='failed').length;
const uncertain=items.filter(item=>item.state==='uncertain').length;
const pending=items.filter(item=>item.state==='pending').length;
submissionProgress.textContent='总数 '+String(items.length)
  +'，已提交 '+String(submitted)
  +'，失败 '+String(failed)
  +'，不确定 '+String(uncertain)
  +'，未处理 '+String(pending);
```

- [ ] **Step 6: Run UI tests and commit**

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest tests\integration\test_submission_ui.py tests\integration\test_submission_routes.py -q -p no:cacheprovider --basetemp .pytest-ten-ui-green
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m ruff check src tests
git add src/ozon_repair/web/templates/index.html src/ozon_repair/web/static/app.js src/ozon_repair/web/static/styles.css tests/integration/test_submission_ui.py
git commit -m "feat: add ten-item live submission controls"
```

### Task 8: Document operations and run complete offline verification

**Files:**
- Create: `docs/runbooks/ozon-839-ten-item-live-submission.md`
- Modify: `README.md`
- Test: entire repository

- [ ] **Step 1: Write the runbook with exact gates**

The runbook must state:

- fixed account 1, shop 1, company `3510821`, review batch 1, limit 10;
- production database `data/live-pilot-2026-07-15-03/repair.sqlite3`;
- stop exact port-8765 process before backup;
- refuse a non-empty WAL;
- copy to a new timestamped `repair.before-ten-item-submit-*.sqlite3` file;
- compare source/backup byte counts and SHA-256;
- start without `--real-contract-diagnostic` and with `--enable-submission`;
- preview exactly ten and obtain one explicit whole-batch confirmation;
- no per-item retry after real replay starts;
- inspect `submitted`, `failed`, `uncertain`, and `pending` independently;
- stop only the scoped service and managed Chrome after evidence capture;
- never print secrets, headers, bodies, cookies, tokens, API keys, or raw responses.

- [ ] **Step 2: Add a short README pointer**

```markdown
For the fixed Ozon-839 ten-item live title batch, follow
`docs/runbooks/ozon-839-ten-item-live-submission.md`. Do not substitute the
single-canary diagnostic command or add `--real-contract-diagnostic`.
```

- [ ] **Step 3: Run focused safety suites**

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest -q `
  tests/unit/test_submission_repository.py `
  tests/unit/test_submission_service.py `
  tests/unit/test_browser_requests.py `
  tests/unit/test_repair_worker.py `
  tests/unit/test_local_submission_service.py `
  tests/integration/test_submission_routes.py `
  tests/integration/test_submission_ui.py `
  tests/integration/test_submission_fail_closed.py `
  -p no:cacheprovider --basetemp .pytest-ten-focused-final
```

Expected: all tests pass, capture requests reach the trap server zero times, different items use different pages/transports, and uncertain items are never reclaimed.

- [ ] **Step 4: Run complete verification**

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest -q -p no:cacheprovider --basetemp .pytest-ten-full-final
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m ruff check src tests
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m compileall -q src tests
git diff --check
```

Expected: the full test suite passes with only the already-known Starlette/httpx deprecation warning; Ruff and `git diff --check` pass; compileall exits 0 with no output.

- [ ] **Step 5: Commit Task 8**

```powershell
git add docs/runbooks/ozon-839-ten-item-live-submission.md README.md
git commit -m "docs: add ten-item Ozon submission runbook"
```

### Task 9: Perform the explicitly confirmed Ozon-839 live acceptance

**Files:**
- Runtime only: `data/live-pilot-2026-07-15-03/repair.sqlite3`
- Runtime evidence: create a redacted dated report under `docs/evidence/` only after the run

- [ ] **Step 1: Re-run the completion gate immediately before live work**

Require the Task 8 full verification results, a clean tracked worktree, the expected feature commit, and no listener on port 8765. Do not proceed from old test output.

- [ ] **Step 2: Inspect the pilot database read-only**

Verify schema migration readiness, account/shop mapping, review batch 1 approval, no active submission run, and at least 10 canonical approved tasks that are still `ready`, `attempts=0`, and unsubmitted. Output only IDs, counts, states, digests, and redacted title lengths/hashes; do not print titles or credentials in logs.

- [ ] **Step 3: Back up the stopped database**

Resolve and verify that source and destination remain under:

```text
D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03
```

Require `repair.sqlite3-wal` to be absent or length 0. Create:

```text
backups\repair.before-ten-item-submit-<Asia-Shanghai timestamp>.sqlite3
```

Use `Copy-Item -LiteralPath`, then require equal file sizes and equal SHA-256 hashes. Never overwrite an existing backup.

- [ ] **Step 4: Start the latest service in real submission mode**

Run from the feature worktree:

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m ozon_repair.main `
  --data-dir 'D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03' `
  --enable-submission
```

Do not add `--real-contract-diagnostic`. Verify `GET http://127.0.0.1:8765/` returns 200 and the database is at the code's latest schema version before any submission request.

- [ ] **Step 5: Verify the managed Chrome target**

Open/reuse account 1's managed Chrome, require `authenticated`, navigate to the Seller product list, and require observed company `3510821`. Any login prompt, company mismatch, or overlapping account operation stops the acceptance without creating a real run.

- [ ] **Step 6: Preview and obtain the single live confirmation**

Use the dashboard to preview exactly 10 items. Compare the displayed account, shop, batch, count, old/new title pairs, and digest to the preflight result. Ask the user for the exact confirmation:

```text
开始 Ozon-839 十商品真实提交
```

Do not issue the start POST before that confirmation. After confirmation, issue it once and do not perform per-item confirmations.

- [ ] **Step 7: Monitor without interfering**

Poll only the local run status. Do not refresh guarded submission pages, retry uncertain items, edit database rows, or start another account operation. Stop automatically on the defined fatal conditions or third consecutive system error.

- [ ] **Step 8: Reconcile the result**

Require exactly 10 run items. Report separate counts for `submitted`, `failed`, `uncertain`, and `pending`; verify no task was attempted twice. Use the Ozon product list in read-only mode to spot-check submitted titles and moderation state. A valid update/complete acknowledgement means Ozon accepted the request, not that moderation approved it.

- [ ] **Step 9: Shut down and write redacted evidence**

Stop only the service and managed Chrome tied to the pilot data directory. Confirm port 8765 is no longer listening. Write a dated evidence file containing commits, backup path/hash, fixed target, selected task IDs, run ID, per-state counts, redacted error types, and read-only spot-check results. Exclude cookies, credentials, request headers/bodies, raw responses, full titles, and screenshots containing account data.

## Plan self-review

- Spec coverage: fixed 10-item scope, approved batch 1 membership, per-item templates, one confirmation, sequential execution, continuation, three-system-error stop, fatal-stop rules, no post-write retry, audit output, and real acceptance all map to explicit tasks.
- Scope: no official Seller write API, no multi-account scheduling, no parallel submissions, and no new submission storage subsystem.
- Type consistency: `SubmissionBatchPreview`, `SubmissionCandidate`, `selection_digest`, `preview_batch`, `create_batch`, `run_batch`, and reservation names remain consistent across repository, service, routes, UI, and tests.
- Placeholder scan: production steps contain no unfinished or undefined implementation markers.

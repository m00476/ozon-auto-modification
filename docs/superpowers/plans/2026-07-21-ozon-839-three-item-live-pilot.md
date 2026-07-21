# Ozon-839 Three-Item Live Pilot Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a fixed, auditable Ozon-839 pilot that submits exactly the next three approved title repairs sequentially through the proven `RealTitleSubmitter` path and never claims a fourth item.

**Architecture:** Reuse the existing submission tables, canonical candidate selection, account coordination, `SubmissionService.run_batch()` state machine, and per-item `_ManagedSubmissionWorker`. Add dedicated repository, local-service, API, and UI entry points whose exact limit is three and whose runtime requires both submission and real-contract-diagnostic flags; this preserves the existing one-item diagnostic and ten-item batch semantics.

**Tech Stack:** Python 3.13, FastAPI, Pydantic, SQLite, asyncio, Playwright, vanilla JavaScript, pytest, Ruff.

---

## File map

- Modify `src/ozon_repair/repositories/submissions.py`: create immutable three-item previews and runs from the canonical approved candidates.
- Modify `src/ozon_repair/submissions/service.py`: validate and execute only a three-item running snapshot while retaining existing bounded stop rules.
- Modify `src/ozon_repair/web/services.py`: require diagnostic mode, hold the account lease, and route every pilot item through `RealTitleSubmitter`.
- Modify `src/ozon_repair/main.py`: add strict fixed-scope request models and two CSRF-protected pilot endpoints.
- Modify `src/ozon_repair/web/templates/index.html`: add clearly separate preview/start controls for the three-item pilot.
- Modify `src/ozon_repair/web/static/app.js`: manage pilot preview invalidation, one-time confirmation, scheduling, polling, and rendering.
- Modify focused tests under `tests/unit/` and `tests/integration/`: prove snapshot bounds, mode gates, service orchestration, route validation, UI behavior, and item isolation.
- Create `docs/runbooks/ozon-839-three-item-live-pilot.md`: document offline verification, backup, live authorization, execution, read-only reconciliation, and shutdown checks.
- Modify `docs/operations.md`: link the new runbook without copying credentials or live payloads.

### Task 1: Repository-owned immutable three-item snapshot

**Files:**
- Modify: `src/ozon_repair/repositories/submissions.py`
- Test: `tests/unit/test_submission_repository.py`

- [ ] **Step 1: Write failing repository tests**

Add tests using the existing `_approved_review_database()` helper and its `ApprovedReviewDatabase.task_ids` snapshot:

```python
def test_three_item_pilot_preview_selects_exactly_next_three_eligible(
    tmp_path,
) -> None:
    database = _approved_review_database(tmp_path, task_count=5)
    repository = SubmissionRepository(database.factory)

    preview = repository.preview_three_item_pilot(
        ScanTarget(1, 1), database.batch_id
    )

    assert preview.limit == 3
    assert [item.position for item in preview.items] == [1, 2, 3]
    assert [item.task_id for item in preview.items] == list(database.task_ids[:3])


def test_three_item_pilot_create_rechecks_digest_and_never_inserts_fourth(
    tmp_path,
) -> None:
    database = _approved_review_database(tmp_path, task_count=5)
    repository = SubmissionRepository(database.factory)
    preview = repository.preview_three_item_pilot(ScanTarget(1, 1), database.batch_id)

    run = repository.create_three_item_pilot(
        ScanTarget(1, 1),
        database.batch_id,
        reviewer_name="马允杰",
        expected_selection_digest=preview.selection_digest,
    )
    detail = repository.get(run.id)

    assert detail.run.total_count == 3
    assert detail.run.state is SubmissionState.RUNNING
    assert detail.run.canary_task_id is None
    assert [item.task_id for item in detail.items] == [
        item.task_id for item in preview.items
    ]


def test_three_item_pilot_rejects_stale_selection_digest(
    tmp_path,
) -> None:
    database = _approved_review_database(tmp_path, task_count=4)
    repository = SubmissionRepository(database.factory)

    with pytest.raises(SubmissionConflict, match="selection changed"):
        repository.create_three_item_pilot(
            ScanTarget(1, 1),
            database.batch_id,
            reviewer_name="马允杰",
            expected_selection_digest="0" * 64,
        )
```

- [ ] **Step 2: Run the tests and verify the missing API failure**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_submission_repository.py -k "three_item_pilot" -q
```

Expected: FAIL because `preview_three_item_pilot` and `create_three_item_pilot` do not exist.

- [ ] **Step 3: Extract a private exact-limit preview helper and add public pilot methods**

Keep `preview_batch(..., limit=10)` and `create_batch(..., limit=10)` unchanged for callers. Add a private helper that takes an internal trusted exact limit and a label, then add:

```python
def preview_three_item_pilot(
    self,
    target: ScanTarget,
    review_batch_id: int,
) -> SubmissionBatchPreview:
    with closing(self._connection_factory()) as connection:
        connection.execute("BEGIN")
        return self._preview_fixed_batch_in_transaction(
            connection,
            target,
            review_batch_id,
            exact_limit=3,
            label="three-item pilot",
        )


def create_three_item_pilot(
    self,
    target: ScanTarget,
    review_batch_id: int,
    *,
    reviewer_name: str,
    expected_selection_digest: str,
) -> SubmissionRun:
    return self._create_fixed_batch(
        target,
        review_batch_id,
        exact_limit=3,
        reviewer_name=reviewer_name,
        expected_selection_digest=expected_selection_digest,
        label="three-item pilot",
    )
```

Implement `_preview_fixed_batch_in_transaction()` by reusing `_validate_target()`, `_approved_batch()`, `_canonical_approved_candidates()`, `SubmissionCandidate`, `_selection_digest()`, and `SubmissionBatchPreview`. Implement `_create_fixed_batch()` from the current transactional body of `create_batch()`: use `BEGIN IMMEDIATE`, recompute the preview, compare the digest, insert one `RUNNING` run with `canary_task_id=NULL`, insert only `preview.items`, commit, and preserve rollback/integrity handling. The public ten-item methods must call the same helpers with `exact_limit=10` and retain their current exact-limit rejection message.

- [ ] **Step 4: Run repository tests**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_submission_repository.py -q
```

Expected: all repository tests PASS, including existing ten-item and single-diagnostic tests.

- [ ] **Step 5: Commit the repository slice**

```powershell
git add src/ozon_repair/repositories/submissions.py tests/unit/test_submission_repository.py
git commit -m "feat: snapshot three item submission pilot"
```

### Task 2: Core and local-service pilot gates

**Files:**
- Modify: `src/ozon_repair/submissions/service.py`
- Modify: `src/ozon_repair/web/services.py`
- Test: `tests/unit/test_submission_service.py`
- Test: `tests/unit/test_local_submission_service.py`

- [ ] **Step 1: Write failing core-service tests**

Extend the existing fake repository with a three-item running detail and add:

```python
@pytest.mark.asyncio
async def test_three_item_pilot_runs_exactly_three_items_sequentially() -> None:
    repository = FakeSubmissionRepository.for_bounded_batch(total=3)
    worker = FakeWorker({})

    result = await _service(repository, worker).run_three_item_pilot(1)

    assert worker.calls == [(1, "company-1"), (2, "company-1"), (3, "company-1")]
    assert result.run.state is SubmissionState.COMPLETED
    assert len(result.items) == 3


@pytest.mark.asyncio
async def test_three_item_pilot_rejects_non_three_item_snapshot() -> None:
    repository = FakeSubmissionRepository.for_bounded_batch(total=4)

    with pytest.raises(SubmissionConflict, match="exactly three"):
        await _service(repository, FakeWorker({})).run_three_item_pilot(1)
```

- [ ] **Step 2: Verify the core tests fail**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_submission_service.py -k "three_item_pilot" -q
```

Expected: FAIL because `run_three_item_pilot()` is missing.

- [ ] **Step 3: Add a strict core entry point without duplicating the batch loop**

Refactor the existing `run_batch()` loop into a private `_run_bounded(run_id)` and add:

```python
async def run_three_item_pilot(self, run_id: int) -> SubmissionRunDetail:
    detail = self._repository.get(run_id)
    if (
        detail.run.state is not SubmissionState.RUNNING
        or detail.run.canary_task_id is not None
        or detail.run.total_count != 3
        or len(detail.items) != 3
    ):
        raise SubmissionConflict("Three-item pilot must contain exactly three items")
    return await self._run_bounded(run_id)
```

`run_batch()` must retain its current validation and call the same `_run_bounded()` helper. Do not change `_submit_bounded_item()` error classification, one safe preflight retry, or no-retry-after-write behavior.

- [ ] **Step 4: Write failing local-service reservation tests**

Add a fake repository exposing `preview_three_item_pilot()` and `create_three_item_pilot()`, then add:

```python
def test_three_item_pilot_requires_real_contract_diagnostic_mode() -> None:
    service = make_local_submission_service(real_contract_diagnostic=False)

    with pytest.raises(FormalModeDisabled, match="three-item pilot"):
        service.preview_three_item_pilot(ScanTarget(1, 1), 1)


@pytest.mark.asyncio
async def test_three_item_pilot_reservation_executes_and_releases_account() -> None:
    repository = ThreeItemPilotReservationRepository()
    service = make_local_submission_service(
        repository=repository,
        real_contract_diagnostic=True,
    )
    core = CompletedThreeItemPilotCore()
    service._service_for = AsyncMock(return_value=core)
    preview = service.preview_three_item_pilot(ScanTarget(1, 1), 1)

    reservation = service.reserve_three_item_pilot(
        ScanTarget(1, 1),
        1,
        reviewer_name="马允杰",
        expected_selection_digest=preview.selection_digest,
    )
    result = await reservation.execute()

    assert core.calls == [reservation.run_id]
    assert result.run.total_count == 3
    released = service.coordinator.acquire(1)
    released.release()
```

- [ ] **Step 5: Add protocol, service, and reservation methods**

Extend `SubmissionControlService` and add these methods to `LocalSubmissionService`:

```python
def preview_three_item_pilot(
    self, target: ScanTarget, review_batch_id: int
) -> SubmissionBatchPreview:
    if not self.real_contract_diagnostic:
        raise FormalModeDisabled(
            "three-item pilot requires real contract diagnostic mode"
        )
    return self.repository.preview_three_item_pilot(target, review_batch_id)


def reserve_three_item_pilot(
    self,
    target: ScanTarget,
    review_batch_id: int,
    *,
    reviewer_name: str,
    expected_selection_digest: str,
) -> "_LocalThreeItemPilotReservation":
    if not self.real_contract_diagnostic:
        raise FormalModeDisabled(
            "three-item pilot requires real contract diagnostic mode"
        )
    lease = self.coordinator.acquire(target.account_id)
    try:
        run = self.repository.create_three_item_pilot(
            target,
            review_batch_id,
            reviewer_name=reviewer_name,
            expected_selection_digest=expected_selection_digest,
        )
    except BaseException:
        lease.release()
        raise
    return _LocalThreeItemPilotReservation(
        self, run.id, target.account_id, lease
    )
```

Implement `_LocalThreeItemPilotReservation.execute()` with the same single-use, account-lock, account-ID recheck, stop-on-exception, and lease-release structure as `_LocalBatchReservation`, but call `core.run_three_item_pilot(self.run_id)`. Because `_service_for()` already passes `real_contract_diagnostic=True` into `_ManagedSubmissionWorker`, every item will construct `RealTitleSubmitter`; do not add a second worker factory.

- [ ] **Step 6: Prove the public path creates a fresh page and direct submitter per item**

Add a focused test beside `test_diagnostic_mode_uses_direct_submitter_without_request_transport` and `test_confirmed_batch_public_path_owns_distinct_pages_and_transports`. Patch `RealTitleSubmitter`, run a three-item reservation through `LocalSubmissionService`, and assert:

```python
assert context.new_page.await_count == 3
assert len({id(call.kwargs["page"]) for call in submitter_factory.call_args_list}) == 3
assert submitter_factory.call_count == 3
assert all(page.close.await_count == 1 for page in context.created_pages)
assert browser_request_transport.call_count == 0
```

- [ ] **Step 7: Run service tests and commit**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_submission_service.py tests\unit\test_local_submission_service.py -q
git add src/ozon_repair/submissions/service.py src/ozon_repair/web/services.py tests/unit/test_submission_service.py tests/unit/test_local_submission_service.py
git commit -m "feat: execute three item diagnostic pilot"
```

Expected: all selected tests PASS.

### Task 3: Strict pilot API and background-task lifecycle

**Files:**
- Modify: `src/ozon_repair/main.py`
- Test: `tests/integration/test_submission_routes.py`
- Test: `tests/integration/test_app_lifespan.py`
- Test: `tests/integration/test_dashboard_contract.py`

- [ ] **Step 1: Write failing route tests**

Add route fakes for pilot preview/reservation and tests:

```python
class ThreeItemPilotSubmissionSpy(SubmissionSpy):
    def __init__(self, coordinator: AccountOperationCoordinator) -> None:
        super().__init__()
        self.coordinator = coordinator
        self.pilot_previews: list[tuple[ScanTarget, int]] = []
        self.reservation: GatedBatchReservation | None = None

    def preview_three_item_pilot(
        self, target: ScanTarget, review_batch_id: int
    ) -> SubmissionBatchPreview:
        self.pilot_previews.append((target, review_batch_id))
        return self.preview_batch(target, review_batch_id, limit=3)

    def reserve_three_item_pilot(
        self, *args: object, **kwargs: object
    ) -> GatedBatchReservation:
        self.reservation = GatedBatchReservation(self.coordinator)
        return self.reservation


def _local_three_item_pilot_app(tmp_path):  # type: ignore[no-untyped-def]
    coordinator = AccountOperationCoordinator()
    service = ThreeItemPilotSubmissionSpy(coordinator)
    app = create_app(
        AppSettings(
            data_dir=tmp_path,
            submission_enabled=True,
            real_contract_diagnostic=True,
        ),
        AppDependencies(submissions=service),
    )
    return app, coordinator, service


def test_three_item_pilot_preview_is_fixed_to_839_and_three(tmp_path) -> None:
    app, _, service = _local_three_item_pilot_app(tmp_path)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/api/submission-runs/three-item-pilot-preview",
            headers={"X-CSRF-Token": app.state.csrf_token},
            json={
                "account_id": 1,
                "shop_id": 1,
                "review_batch_id": 1,
                "limit": 3,
                "confirmed": True,
            },
        )

    assert response.status_code == 200
    assert response.json()["limit"] == 3
    assert service.pilot_previews == [(ScanTarget(1, 1), 1)]


@pytest.mark.parametrize(
    "field,value",
    [("account_id", 2), ("shop_id", 2), ("review_batch_id", 2), ("limit", 4)],
)
def test_three_item_pilot_rejects_scope_expansion(
    tmp_path, field: str, value: int
) -> None:
    app, _, _ = _local_three_item_pilot_app(tmp_path)
    payload = {
        "account_id": 1,
        "shop_id": 1,
        "review_batch_id": 1,
        "limit": 3,
        "confirmed": True,
    }
    payload[field] = value

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/api/submission-runs/three-item-pilot-preview",
            headers={"X-CSRF-Token": app.state.csrf_token},
            json=payload,
        )
    assert response.status_code == 422


def test_three_item_pilot_routes_require_both_runtime_flags(tmp_path) -> None:
    spy = SubmissionSpy()
    app = create_app(
        AppSettings(data_dir=tmp_path, submission_enabled=True),
        AppDependencies(submissions=spy),
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/api/submission-runs/three-item-pilot-preview",
            headers={"X-CSRF-Token": app.state.csrf_token},
            json={
                "account_id": 1,
                "shop_id": 1,
                "review_batch_id": 1,
                "limit": 3,
                "confirmed": True,
            },
        )

    assert response.status_code == 409
```

Add an async start test that holds a fake reservation until released, asserts HTTP `202`, one background task, one reservation execution, and lease release during app shutdown.

- [ ] **Step 2: Verify route tests fail**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\integration\test_submission_routes.py -k "three_item_pilot" -q
```

Expected: FAIL with route not found.

- [ ] **Step 3: Add strict request models and endpoints**

Add models whose literals prevent scope expansion:

```python
class SubmissionThreeItemPilotPreviewRequest(BaseModel):
    model_config = ConfigDict(strict=True)

    account_id: Literal[1]
    shop_id: Literal[1]
    review_batch_id: Literal[1]
    limit: Literal[3]
    confirmed: Literal[True]


class SubmissionThreeItemPilotStartRequest(
    SubmissionThreeItemPilotPreviewRequest
):
    reviewer_name: str = Field(min_length=1, max_length=128)
    selection_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
```

Add:

```python
@app.post("/api/submission-runs/three-item-pilot-preview")
async def preview_three_item_pilot(
    payload: SubmissionThreeItemPilotPreviewRequest,
    x_csrf_token: str = Header(default=""),
):
    service = require_real_contract_diagnostic()
    return asdict(
        service.preview_three_item_pilot(
            ScanTarget(payload.account_id, payload.shop_id),
            payload.review_batch_id,
        )
    )


@app.post("/api/submission-runs/three-item-pilot", status_code=202)
async def start_three_item_pilot(
    payload: SubmissionThreeItemPilotStartRequest,
    x_csrf_token: str = Header(default=""),
):
    service = require_real_contract_diagnostic()
    reservation = service.reserve_three_item_pilot(
        ScanTarget(payload.account_id, payload.shop_id),
        payload.review_batch_id,
        reviewer_name=payload.reviewer_name,
        expected_selection_digest=payload.selection_digest,
    )
    return schedule_submission_reservation(reservation)
```

Extract only the duplicated background scheduling/finalizer body shared by single diagnostic, ten-item batch, and pilot into `schedule_submission_reservation()`. It must register `app.state.submission_tasks[run_id]`, release unused reservations if task creation fails, retain the existing done callback, sanitize logged errors, and return `{"run_id": run_id, "state": "scheduled"}`. Do not alter endpoint authorization or CSRF middleware.

Pass the diagnostic runtime flag into the dashboard template:

```python
{
    "csrf_token": app.state.csrf_token,
    "submission_enabled": settings.submission_enabled,
    "real_contract_diagnostic": settings.real_contract_diagnostic,
}
```

Extend `test_dashboard_contract.py` to assert that normal mode renders `real-contract-diagnostic=false` and dual-flag mode renders `real-contract-diagnostic=true`.

- [ ] **Step 4: Run route and lifespan tests, then commit**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\integration\test_submission_routes.py tests\integration\test_app_lifespan.py tests\integration\test_dashboard_contract.py -q
git add src/ozon_repair/main.py tests/integration/test_submission_routes.py tests/integration/test_app_lifespan.py tests/integration/test_dashboard_contract.py
git commit -m "feat: expose three item pilot api"
```

Expected: all selected tests PASS; existing single diagnostic and ten-item routes remain green.

### Task 4: Separate control-console pilot workflow

**Files:**
- Modify: `src/ozon_repair/web/templates/index.html`
- Modify: `src/ozon_repair/web/static/app.js`
- Modify: `src/ozon_repair/web/static/styles.css` only if existing button layout cannot contain the two new controls without overlap
- Test: `tests/integration/test_submission_ui.py`

- [ ] **Step 1: Write failing UI contract tests**

```python
def test_dashboard_exposes_separate_three_item_pilot_controls() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    script = APP_JS.read_text(encoding="utf-8")

    assert 'data-submission="preview-three-item-pilot"' in html
    assert 'data-submission="start-three-item-pilot"' in html
    assert "/api/submission-runs/three-item-pilot-preview" in script
    assert "/api/submission-runs/three-item-pilot" in script
    assert "limit:3" in script
    assert "三商品真实提交试运行" in script


def test_pilot_preview_is_invalidated_on_target_or_review_change() -> None:
    script = APP_JS.read_text(encoding="utf-8")

    assert "invalidateThreeItemPilotPreview" in script
    assert "threeItemPilotPreview=null" in script
```

- [ ] **Step 2: Verify UI tests fail**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\integration\test_submission_ui.py -k "three_item_pilot or pilot_preview" -q
```

Expected: FAIL because pilot controls and JavaScript state are missing.

- [ ] **Step 3: Add dedicated controls and isolated preview state**

Add two buttons without renaming the existing ten-item controls:

```html
<meta name="real-contract-diagnostic" content="{{ 'true' if real_contract_diagnostic else 'false' }}">

<button type="button" data-submission="preview-three-item-pilot" disabled>
  预览 3 个试运行商品
</button>
<button type="button" data-submission="start-three-item-pilot" disabled>
  开始 3 商品试运行
</button>
```

In `app.js`, read the meta value into `realContractDiagnostic`, add `threeItemPilotPreview` state and controls, and enable pilot controls only when `submissionEnabled && realContractDiagnostic`. Keep the existing ten-item buttons disabled while diagnostic mode is active. Preview must POST fixed IDs from the selected approved batch plus `limit:3` and `confirmed:true`, recheck the returned target/batch, render the three items, and display the first 12 digest characters. Start must require a reviewer and show exactly one confirmation dialog:

```javascript
if(!window.confirm(
  '开始 Ozon-839 三商品真实提交试运行：最多处理固定预览中的 3 个标题，不会补充第 4 个。确认开始？'
))return;
```

Then POST the exact preview digest to `/api/submission-runs/three-item-pilot`. Clear the preview immediately after scheduling and reuse existing `startSubmissionPolling(runId)`. Invalidate pilot preview on account, shop, reviewer, review-batch, or candidate changes. Disable both pilot buttons while any submission run exists.

- [ ] **Step 4: Run UI tests and JavaScript syntax check**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\integration\test_submission_ui.py -q
node --check src\ozon_repair\web\static\app.js
```

Expected: tests PASS and `node --check` exits 0.

- [ ] **Step 5: Commit the UI slice**

```powershell
git add src/ozon_repair/web/templates/index.html src/ozon_repair/web/static/app.js src/ozon_repair/web/static/styles.css tests/integration/test_submission_ui.py
git commit -m "feat: add three item pilot controls"
```

### Task 5: Cross-layer fail-closed acceptance tests

**Files:**
- Modify: `tests/integration/test_submission_fail_closed.py`
- Modify: `tests/integration/test_account_operation_coordination.py`
- Modify: `tests/unit/test_local_submission_service.py`

- [ ] **Step 1: Add a three-item mixed-result integration test**

Use the existing fake browser/trap-server infrastructure to create a fixed three-item run with outcomes success, `SubmissionRejected`, success. Assert:

```python
assert result.run.state is SubmissionState.COMPLETED
assert [item.state for item in result.items] == [
    SubmissionItemState.SUBMITTED,
    SubmissionItemState.FAILED,
    SubmissionItemState.SUBMITTED,
]
assert trap_server.received_capture_writes == []
assert worker_factory.created_page_count == 3
assert worker_factory.real_submitter_count == 3
```

- [ ] **Step 2: Add fatal and uncertain stop tests**

Create parameterized cases for `CompanyMismatch`, `SubmissionContractChanged`, `ResponseContractMismatch`, and an unexpected error after `submission_started`. Assert the first failing item reaches the existing safe terminal state, later items remain `pending` with zero attempts, and the repository refuses another claim.

```python
assert result.items[failure_index].state in {
    SubmissionItemState.FAILED,
    SubmissionItemState.UNCERTAIN,
}
assert all(item.state is SubmissionItemState.PENDING for item in result.items[failure_index + 1 :])
assert all(item.started_at is None for item in result.items[failure_index + 1 :])
```

- [ ] **Step 3: Add account-coordination coverage**

Start a gated pilot reservation and, while it holds the account lease, attempt scan, login reverify, single diagnostic, ten-item batch, and another pilot for account 1. Each must fail before browser access. Release the gate and assert the coordinator has no active accounts.

- [ ] **Step 4: Run the cross-layer tests and commit**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\integration\test_submission_fail_closed.py tests\integration\test_account_operation_coordination.py tests\unit\test_local_submission_service.py -q
git add tests/integration/test_submission_fail_closed.py tests/integration/test_account_operation_coordination.py tests/unit/test_local_submission_service.py
git commit -m "test: verify three item pilot safety"
```

Expected: all selected tests PASS with no real network access.

### Task 6: Operations runbook and complete offline verification

**Files:**
- Create: `docs/runbooks/ozon-839-three-item-live-pilot.md`
- Modify: `docs/operations.md`
- Test: `tests/unit/test_package.py`

- [ ] **Step 1: Write a failing runbook contract test**

```python
def test_three_item_pilot_runbook_has_live_gates() -> None:
    text = Path(
        "docs/runbooks/ozon-839-three-item-live-pilot.md"
    ).read_text(encoding="utf-8")

    for required in (
        "account_id=1",
        "shop_id=1",
        "company_id=3510821",
        "limit=3",
        "selection_digest",
        "--enable-submission",
        "--real-contract-diagnostic",
        "PRAGMA quick_check",
        "SHA-256",
        "明确授权",
        "只读核对",
    ):
        assert required in text
```

- [ ] **Step 2: Create the runbook**

Document these exact phases in order:

1. verify clean tracked worktree and passing offline suite;
2. stop the local service and managed project Chrome;
3. require WAL length zero, run `PRAGMA quick_check`, and create a timestamped SQLite backup with matching byte count and SHA-256;
4. start with both `--enable-submission` and `--real-contract-diagnostic`;
5. manually authenticate account 1 and verify company `3510821`;
6. call preview twice and require identical three items and `selection_digest`;
7. obtain fresh explicit authorization before the single start request;
8. poll only the created run until terminal state;
9. read-only reconcile title and review state in Ozon;
10. stop service/managed Chrome and verify no active run, port closed, WAL converged, and `PRAGMA quick_check=ok`;
11. create a sanitized evidence document without titles, cookies, tokens, headers, bodies, or raw responses.

Add a short link from `docs/operations.md`; do not paste commands containing secrets.

- [ ] **Step 3: Run documentation and complete test suite**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_package.py -q
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp .pytest-three-item-pilot-final
.\.venv\Scripts\python.exe -m ruff check src tests
.\.venv\Scripts\python.exe -m compileall -q src tests
node --check src\ozon_repair\web\static\app.js
git diff --check
```

Expected: all pytest tests PASS except the already documented skip; Ruff, compileall, JavaScript syntax, and diff checks exit 0.

- [ ] **Step 4: Perform a credential and scope audit**

```powershell
rg -n "Cookie|Authorization|Api-Key|access-token|refresh-token|csrf" docs/runbooks/ozon-839-three-item-live-pilot.md src tests
git status --short
git diff --stat
```

Expected: no newly added credential values, only defensive names/tests; only planned tracked files are changed. Existing unrelated untracked `.pytest-*` directories and temporary scripts remain untouched.

- [ ] **Step 5: Commit documentation and final offline evidence**

```powershell
git add docs/runbooks/ozon-839-three-item-live-pilot.md docs/operations.md tests/unit/test_package.py
git commit -m "docs: add three item pilot runbook"
```

Do not start the real Ozon run in this task. Report the exact test counts and current commit, then request fresh authorization for a separate live execution turn.

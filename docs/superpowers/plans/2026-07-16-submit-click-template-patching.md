# Ozon Submit-Click Template Patching Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the unreliable `Tab -> draft autosave` dependency with one blocked click on “发送进行审核”, patch exactly one original `name` in the captured native request templates, and replay the verified requests in the signed-in browser context.

**Architecture:** `BrowserRequestTransport` remains the only component allowed to intercept and replay Seller API writes. `RepairWorker` keeps the page title unchanged while capturing optional draft, required update, and required complete templates; it patches and validates every template before the first replay. `SubmissionRepository` accepts `preflight -> submitting` when Ozon emits no draft request while preserving the existing `draft_saved -> submitting` path.

**Tech Stack:** Python 3.12, asyncio, Playwright, FastAPI, SQLite, pytest/pytest-asyncio, Ruff

---

## File map and boundaries

- `src/ozon_repair/repair/browser_requests.py`: capture cardinality, mutating-method blocking, safe-header/origin/company validation, and browser-context replay only.
- `src/ozon_repair/repair/worker.py`: orchestration only—preflight, one submit click, single-field patching, checkpoints, replay, and final page verification.
- `src/ozon_repair/repositories/submissions.py`: durable phase transition from either `preflight` or `draft_saved` into `submitting`.
- `tests/conftest.py`: deterministic fake page and fake request transport matching the real click-first flow.
- `tests/unit/test_browser_requests.py`: transport cardinality and fail-closed request-boundary tests.
- `tests/unit/test_repair_worker.py`: worker sequencing, exact patch, optional-draft, and no-UI-edit tests.
- `tests/unit/test_submission_repository.py`: durable no-draft phase test.
- `tests/integration/test_repair_page.py`: localhost-only real Playwright proof; no external Ozon access.

No schema migration, public HTTP route, account model, scanner, translator, or frontend change is required.

### Task 1: Allow a durable no-draft submission checkpoint

**Files:**
- Modify: `tests/unit/test_submission_repository.py`
- Modify: `src/ozon_repair/repositories/submissions.py:207-281`

- [ ] **Step 1: Write the failing no-draft repository test**

Add this test immediately after `test_repository_checkpoints_draft_and_submission_start`:

```python
def test_repository_can_start_submission_directly_from_preflight(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database = _approved_review_database(tmp_path)
    repository = SubmissionRepository(database.factory)
    run = repository.create(ScanTarget(1, 1), database.batch_id)
    item = repository.claim_canary(run.id)

    repository.record_submission_started(
        run.id,
        item.task_id,
        {"item_id": item.item_id, "changed_paths": ["name"]},
    )

    submitting = repository.get(run.id).items[0]
    assert submitting.phase is SubmissionPhase.SUBMITTING
    assert submitting.draft_saved_at is None
    assert submitting.submission_started_at is not None
    assert "draft" not in submitting.evidence
    assert submitting.evidence["submission"]["item_id"] == item.item_id
```

- [ ] **Step 2: Run the test and confirm RED**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_submission_repository.py::test_repository_can_start_submission_directly_from_preflight -q -p no:cacheprovider --basetemp .pytest-plan-task1-red
```

Expected: FAIL with `SubmissionConflict: Submission phase changed before checkpoint`, proving the repository currently requires `draft_saved`.

- [ ] **Step 3: Permit exactly the two approved source phases**

Change `record_submission_started()` and `_transition_phase()` as follows. Keep the rest of `_transition_phase()` unchanged except for the two shown SQL predicates and their parameter tuples.

```python
def record_submission_started(
    self,
    run_id: int,
    task_id: int,
    evidence: dict[str, object],
) -> None:
    self._transition_phase(
        run_id,
        task_id,
        expected=(SubmissionPhase.PREFLIGHT, SubmissionPhase.DRAFT_SAVED),
        target=SubmissionPhase.SUBMITTING,
        timestamp_column="submission_started_at",
        evidence_key="submission",
        evidence=evidence,
    )

def _transition_phase(
    self,
    run_id: int,
    task_id: int,
    *,
    expected: SubmissionPhase | tuple[SubmissionPhase, ...],
    target: SubmissionPhase,
    timestamp_column: str,
    evidence_key: str,
    evidence: dict[str, object],
) -> None:
    self._validate_evidence(evidence)
    if timestamp_column not in {"draft_saved_at", "submission_started_at"}:
        raise ValueError("unsupported submission timestamp")
    expected_phases = expected if isinstance(expected, tuple) else (expected,)
    if not expected_phases:
        raise ValueError("expected submission phases cannot be empty")
    placeholders = ",".join("?" for _ in expected_phases)
    with closing(self._connection_factory()) as connection:
        try:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                f"""SELECT evidence_json FROM submission_run_items
                    WHERE run_id=? AND task_id=? AND state=?
                      AND phase IN ({placeholders})""",
                (
                    run_id,
                    task_id,
                    SubmissionItemState.PROCESSING,
                    *expected_phases,
                ),
            ).fetchone()
            if row is None:
                raise SubmissionConflict("Submission phase changed before checkpoint")
            merged = json.loads(row[0])
            if not isinstance(merged, dict):
                raise SubmissionConflict("Submission evidence is invalid")
            merged[evidence_key] = evidence
            now = self._clock().isoformat()
            cursor = connection.execute(
                f"""UPDATE submission_run_items
                     SET phase=?, {timestamp_column}=?, evidence_json=?
                     WHERE run_id=? AND task_id=? AND state=?
                       AND phase IN ({placeholders})""",
                (
                    target,
                    now,
                    json.dumps(
                        merged,
                        ensure_ascii=False,
                        separators=(",", ":"),
                        sort_keys=True,
                    ),
                    run_id,
                    task_id,
                    SubmissionItemState.PROCESSING,
                    *expected_phases,
                ),
            )
            if cursor.rowcount != 1:
                raise SubmissionConflict("Submission phase changed before checkpoint")
            connection.commit()
        except Exception:
            connection.rollback()
            raise
```

`record_draft_saved()` continues to pass only `SubmissionPhase.PREFLIGHT`, so its behavior does not broaden.

- [ ] **Step 4: Run repository tests and confirm GREEN**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_submission_repository.py -q -p no:cacheprovider --basetemp .pytest-plan-task1-green
```

Expected: all repository tests pass; both draft and no-draft paths reach `submitting`, and the no-draft row keeps `draft_saved_at IS NULL`.

- [ ] **Step 5: Commit the repository checkpoint**

```powershell
git add src/ozon_repair/repositories/submissions.py tests/unit/test_submission_repository.py
git commit -m "feat: allow submission without draft checkpoint"
```

### Task 2: Make template capture cardinality and replay validation explicit

**Files:**
- Modify: `tests/unit/test_browser_requests.py`
- Modify: `src/ozon_repair/repair/browser_requests.py:56-193`

- [ ] **Step 1: Extend the transport fake and write failing boundary tests**

Replace `FakePage.emit_post()` with these two methods so tests can exercise non-POST writes without duplicating setup:

```python
async def emit_request(
    self,
    method: str,
    path: str,
    payload: object,
    *,
    headers: dict[str, str] | None = None,
) -> FakeRoute:
    request = FakeRequest(
        url=f"https://seller.ozon.ru{path}",
        method=method,
        headers=headers
        or {
            "content-type": "application/json",
            "x-o3-company-id": "3510821",
            "cookie": "must-not-be-captured",
        },
        post_data_json=payload,
    )
    route = FakeRoute(request)
    if self.routes:
        await self.routes[-1][1](route, request)
        if route.fulfilled is not None:
            self.fulfilled_paths.append(path)
    else:
        self.remote_write_calls.append(path)
    return route

async def emit_post(
    self,
    path: str,
    payload: object,
    *,
    headers: dict[str, str] | None = None,
) -> FakeRoute:
    return await self.emit_request("POST", path, payload, headers=headers)
```

Add these tests after the existing capture tests:

```python
def test_captured_templates_optional_accepts_zero_or_one_and_rejects_duplicates() -> None:
    empty = CapturedTemplates()
    assert empty.optional(BrowserRequestTransport.DRAFT_PATH) is None

    draft = request(BrowserRequestTransport.DRAFT_PATH, {"name": "Original"})
    one = CapturedTemplates([draft])
    assert one.optional(BrowserRequestTransport.DRAFT_PATH) is draft

    duplicate = CapturedTemplates([draft, draft])
    with pytest.raises(UnexpectedWriteRequest, match="at most one"):
        duplicate.optional(BrowserRequestTransport.DRAFT_PATH)


@pytest.mark.asyncio
async def test_capture_blocks_unapproved_patch_without_network() -> None:
    page = FakePage()
    transport = BrowserRequestTransport(page)

    with pytest.raises(UnexpectedWriteRequest, match="PATCH"):
        async with transport.capture_templates(item_id="5481494754"):
            route = await page.emit_request(
                "PATCH", "/api/unknown/write", {"name": "Original"}
            )

    assert route.fulfilled == {"status": 409, "json": {"error": "blocked"}}
    assert page.remote_write_calls == []


def test_validate_for_replay_checks_every_request_before_fetch() -> None:
    page = FakePage()
    transport = BrowserRequestTransport(page)
    bad_complete = CapturedBrowserRequest(
        path=BrowserRequestTransport.COMPLETE_PATH,
        method="POST",
        headers={
            "content-type": "application/json",
            "x-o3-company-id": "other-company",
        },
        payload={"guid": "draft-1"},
    )

    with pytest.raises(UnexpectedWriteRequest, match="company id"):
        transport.validate_for_replay(
            request(BrowserRequestTransport.UPDATE_PATH, {"name": "New"}),
            bad_complete,
            company_id="3510821",
        )

    assert page.fetch_calls == []
```

Add `CapturedTemplates` to the imports from
`ozon_repair.repair.browser_requests` at the top of the test file.

- [ ] **Step 2: Run the new tests and confirm RED**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_browser_requests.py -q -p no:cacheprovider --basetemp .pytest-plan-task2-red
```

Expected: FAIL because `CapturedTemplates.optional()` and `validate_for_replay()` do not exist, and PATCH currently continues to the network.

- [ ] **Step 3: Add exact cardinality and pre-replay validation**

Add `optional()` next to `one()`:

```python
def optional(self, path: str) -> CapturedBrowserRequest | None:
    matches = [request for request in self.requests if request.path == path]
    if len(matches) > 1:
        raise UnexpectedWriteRequest(
            f"expected at most one captured {path} request, found {len(matches)}"
        )
    return matches[0] if matches else None
```

Add the mutating-method constant to `BrowserRequestTransport`:

```python
_MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
```

Replace the start of the route handler with this fail-closed method/path check:

```python
method = str(request.method).upper()
path = urlsplit(str(request.url)).path
if method not in self._MUTATING_METHODS:
    await route.continue_()
    return
if method != "POST" or path not in self.ALLOWED_PATHS:
    captured.error = UnexpectedWriteRequest(
        f"unapproved seller write request: {method} {path}"
    )
    await route.fulfill(status=409, json={"error": "blocked"})
    return
```

Add this public validation method immediately before `replay_draft()`:

```python
def validate_for_replay(
    self,
    *requests: CapturedBrowserRequest,
    company_id: str,
) -> None:
    for request in requests:
        if request.path not in self.ALLOWED_PATHS:
            raise UnexpectedWriteRequest(
                f"captured path is not approved for replay: {request.path}"
            )
        self._validate_request(request, request.path, company_id)
```

Keep the existing `_validate_request()` calls inside `replay_draft()` and `replay_final()` as defense in depth.

- [ ] **Step 4: Run transport tests and confirm GREEN**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_browser_requests.py -q -p no:cacheprovider --basetemp .pytest-plan-task2-green
```

Expected: all transport tests pass; unknown mutating requests are locally fulfilled with 409, safe headers exclude cookies, and validation performs zero fetch calls.

- [ ] **Step 5: Commit the transport boundary**

```powershell
git add src/ozon_repair/repair/browser_requests.py tests/unit/test_browser_requests.py
git commit -m "feat: validate captured submission templates"
```

### Task 3: Replace UI title editing with click-first template patching

**Files:**
- Modify: `tests/conftest.py:365-686`
- Modify: `tests/unit/test_repair_worker.py`
- Modify: `src/ozon_repair/repair/worker.py:1-241`
- Delete obsolete private helpers from: `src/ozon_repair/repair/worker.py:300-500`

- [ ] **Step 1: Correct the fake page so Tab no longer creates a draft**

In `FakeNameInput.press()`, remove the `emit_draft_update()` call. The complete method becomes:

```python
async def press(self, key: str) -> None:
    self._page.name_key_presses.append(key)
    if key == "Control+A":
        self._page.name_selection_all = True
    elif key == "Backspace" and self._page.name_selection_all:
        self._page.current_name = ""
        self._page.name_selection_all = False
    elif key == "Tab" and self._page.rewrite_after_blur_once is not None:
        self._page.current_name = self._page.rewrite_after_blur_once
        self._page.rewrite_after_blur_once = None
```

Add these fields to `FakeEditPage.__init__()`:

```python
self.emit_draft_on_submit = True
self.replayed_payloads: list[dict[str, object]] = []
self.update_request_payload: dict[str, object] = {
    "item_id": "item-1",
    "name": "Original",
    "price": "100",
    "dimensions": "10x20x30",
    "images": ["image-1", "image-2"],
    "attributes": {"colour": "blue"},
}
self.draft_update_request_payload = {"name": "Original"}
```

At the start of `FakeSubmitButton.click()`, emit the optional draft response only when configured, then emit update and complete as today:

```python
if self._page.emit_draft_on_submit:
    self._page.emit(
        FakeResponse(
            "https://seller.test/api/draft_storage/update",
            {},
            request_payload=self._page.draft_update_request_payload,
        )
    )
```

- [ ] **Step 2: Replace the two-pass fake transport with one captured click**

Replace `FakeBrowserRequestTransport` with this implementation:

```python
class FakeBrowserRequestTransport:
    def __init__(self, page: FakeEditPage, *, expected_origin: str) -> None:
        self._page = page

    @asynccontextmanager
    async def capture_templates(self, *, item_id: str):  # type: ignore[no-untyped-def]
        captured = CapturedTemplates()
        yield captured
        headers = {
            "content-type": "application/json",
            "x-o3-company-id": "company-1",
        }
        if self._page.emit_draft_on_submit:
            captured.requests.append(
                CapturedBrowserRequest(
                    path=BrowserRequestTransport.DRAFT_PATH,
                    method="POST",
                    headers=headers,
                    payload=dict(self._page.draft_update_request_payload),
                )
            )
        captured.requests.extend(
            (
                CapturedBrowserRequest(
                    path=BrowserRequestTransport.UPDATE_PATH,
                    method="POST",
                    headers=headers,
                    payload=dict(self._page.update_request_payload),
                ),
                CapturedBrowserRequest(
                    path=BrowserRequestTransport.COMPLETE_PATH,
                    method="POST",
                    headers=headers,
                    payload={"guid": "draft-1"},
                ),
            )
        )

    def validate_for_replay(
        self,
        *requests: CapturedBrowserRequest,
        company_id: str,
    ) -> None:
        assert company_id == "company-1"
        assert all(request.headers["x-o3-company-id"] == company_id for request in requests)

    async def replay_draft(
        self, request: CapturedBrowserRequest, *, company_id: str
    ) -> BrowserResponse:
        assert company_id == "company-1"
        self._page.replayed_paths.append(request.path)
        self._page.replayed_payloads.append(request.payload)
        return BrowserResponse(ok=True, status=200, body={})

    async def replay_final(
        self,
        update_request: CapturedBrowserRequest,
        complete_request: CapturedBrowserRequest,
        *,
        item_id: str,
        company_id: str,
    ) -> ReplayResult:
        assert item_id == "item-1"
        assert company_id == "company-1"
        self._page.replayed_paths.extend(
            (update_request.path, complete_request.path)
        )
        self._page.replayed_payloads.extend(
            (update_request.payload, complete_request.payload)
        )
        self._page.current_name = str(update_request.payload["name"])
        return ReplayResult(update_ack=True, complete_ack=True)
```

Add `BrowserRequestTransport` to the existing import block in `tests/conftest.py`.
Remove the draft-only expectation state from `FakeResponseExpectation` and replace
`FakeEditPage.expect_response()` with:

```python
def expect_response(  # type: ignore[no-untyped-def]
    self, predicate, *, timeout: int | None = None
) -> FakeResponseExpectation:
    assert timeout is None
    self.final_listener_count += 1
    if self.final_listener_count == 2:
        self.event_order.append("final_listeners")
    return FakeResponseExpectation(self, predicate)
```

Replace `FakeResponseExpectation` with this complete version:

```python
class FakeResponseExpectation:
    def __init__(self, page: "FakeEditPage", predicate) -> None:  # type: ignore[no-untyped-def]
        import asyncio

        self._page = page
        self._predicate = predicate
        self._future: asyncio.Future[FakeResponse] = (
            asyncio.get_running_loop().create_future()
        )

    async def __aenter__(self) -> "FakeResponseExpectation":
        self._page.expectations.append(self)
        return self

    async def __aexit__(self, exc_type, exc, traceback) -> None:  # type: ignore[no-untyped-def]
        self._page.expectations.remove(self)
        return None

    @property
    def value(self):  # type: ignore[no-untyped-def]
        if not self._future.done():
            self._future.set_exception(
                TimeoutError("matching response was not observed")
            )
        return self._future

    def accept(self, response: FakeResponse) -> None:
        if self._predicate(response) and not self._future.done():
            self._future.set_result(response)
```

Delete `FakeEditPage.emit_draft_update()` plus the obsolete redirect/status/prior-draft
fields. Keep only `draft_update_request_payload`, because the submit button uses that
payload to model Ozon's optional click-time draft request.

Replace `FakeNameInput.evaluate()` with a side-effect-free validity check so the fake
can never synthesize a draft from an input helper:

```python
async def evaluate(self, expression: str, arg: object | None = None) -> bool:
    assert arg is None
    assert "validity.valid" in expression
    return (
        self._page.title_is_valid
        and self._page.current_name not in self._page.invalid_values
    )
```

Delete the controlled-input and masked-input fake fields and expression logs because no
production call site remains after this task.

- [ ] **Step 3: Replace obsolete worker tests with click-first RED tests**

Keep `test_worker_refuses_changed_title`,
`test_worker_waits_for_expected_title_to_stabilize`, the maxlength test, and the
missing-control diagnostic test. Delete the remaining tests that encode keyboard
replacement, blur, controlled input, IMask, draft waiting, draft redirects, or draft
rewrites. Replace the old item-ack test with the following pre-replay safety test:

```python
@pytest.mark.asyncio
async def test_worker_rejects_invalid_local_capture_ack_before_replay(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.update_response = [{"item_id": "different-item"}]

    with pytest.raises(PageChanged, match="local update template acknowledgement"):
        await RepairWorker(**worker_deps).submit_validated_fixture()

    assert worker_deps.page.waiters_ready_before_click is True
    assert worker_deps.page.replayed_paths == []
```

Add these exact tests:

```python
@pytest.mark.asyncio
async def test_worker_clicks_submit_without_editing_or_tabbing(worker_deps) -> None:  # type: ignore[no-untyped-def]
    result = await RepairWorker(**worker_deps).submit_validated_fixture()

    assert result is SubmissionResult.ACCEPTED
    assert worker_deps.page.submit_clicks == 1
    assert worker_deps.page.name_clicks == 0
    assert worker_deps.page.name_fills == []
    assert worker_deps.page.name_key_presses == []
    assert worker_deps.page.current_name == "Новый заголовок"


@pytest.mark.asyncio
async def test_worker_patches_only_one_name_after_all_templates_validate(worker_deps) -> None:  # type: ignore[no-untyped-def]
    original_update = dict(worker_deps.page.update_request_payload)

    result = await RepairWorker(**worker_deps).submit_validated_fixture()

    assert result is SubmissionResult.ACCEPTED
    draft, update, complete = worker_deps.page.replayed_payloads
    assert draft == {"name": "Новый заголовок"}
    assert update == {**original_update, "name": "Новый заголовок"}
    assert complete == {"guid": "draft-1"}
    assert update["price"] == original_update["price"]
    assert update["dimensions"] == original_update["dimensions"]
    assert update["images"] == original_update["images"]
    assert update["attributes"] == original_update["attributes"]


@pytest.mark.asyncio
async def test_worker_replays_optional_draft_before_submission(worker_deps) -> None:  # type: ignore[no-untyped-def]
    events: list[tuple[str, dict[str, object]]] = []
    result = await RepairWorker(
        **worker_deps,
        on_draft_saved=lambda evidence: events.append(("draft", evidence)),
        on_submission_started=lambda evidence: events.append(("submission", evidence)),
    ).submit_validated_fixture()

    assert result is SubmissionResult.ACCEPTED
    assert [name for name, _ in events] == ["draft", "submission"]
    assert worker_deps.page.replayed_paths == [
        BrowserRequestTransport.DRAFT_PATH,
        BrowserRequestTransport.UPDATE_PATH,
        BrowserRequestTransport.COMPLETE_PATH,
    ]


@pytest.mark.asyncio
async def test_worker_submits_without_fabricating_draft_checkpoint(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.emit_draft_on_submit = False
    events: list[tuple[str, dict[str, object]]] = []

    result = await RepairWorker(
        **worker_deps,
        on_draft_saved=lambda evidence: events.append(("draft", evidence)),
        on_submission_started=lambda evidence: events.append(("submission", evidence)),
    ).submit_validated_fixture()

    assert result is SubmissionResult.ACCEPTED
    assert [name for name, _ in events] == ["submission"]
    assert worker_deps.page.replayed_paths == [
        BrowserRequestTransport.UPDATE_PATH,
        BrowserRequestTransport.COMPLETE_PATH,
    ]


@pytest.mark.asyncio
async def test_worker_rejects_template_with_wrong_original_before_replay(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.update_request_payload["name"] = "Different title"

    with pytest.raises(PageChanged, match="template is invalid"):
        await RepairWorker(**worker_deps).submit_validated_fixture()

    assert worker_deps.page.replayed_paths == []
    assert worker_deps.page.current_name == "Original"
```

Add `BrowserRequestTransport` to the imports in `test_repair_worker.py` and remove the
unused `json` and `DraftSaveFailed` imports.

- [ ] **Step 4: Run worker tests and confirm RED**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_repair_worker.py -q -p no:cacheprovider --basetemp .pytest-plan-task3-red
```

Expected: the click-first tests fail because the worker still types the candidate, presses Tab, performs two capture passes, and requires a draft.

- [ ] **Step 5: Replace `RepairWorker.submit()` with the approved orchestration**

Change the request-contract import to:

```python
from ozon_repair.repair.request_contracts import ContractMismatch, patch_title_request
```

Remove `ResponseContractMismatch` from the `browser_requests` import because replay
contract failures now propagate to the submission service after the durable
`submitting` checkpoint. Delete the unused `DraftSaveFailed` class; pre-replay template
failures use `PageChanged`, while post-checkpoint replay uncertainty retains the existing
transport exception types.

Replace `submit()` with:

```python
async def submit(
    self,
    *,
    item_id: str,
    expected_old_name: str,
    new_name: str,
    company_id: str,
) -> SubmissionResult:
    transport = self._request_transport_factory(
        self._page,
        expected_origin=self._seller_base_url,
    )
    await self._verify_target_company(company_id)
    edit_url = f"{self._seller_base_url}/app/products/{item_id}/edit/general-info"
    await self._page.goto(edit_url, wait_until="domcontentloaded")
    name_input = await self._name_input()
    await self._wait_for_expected_name(name_input, expected_old_name)
    await self._validate_static_candidate(name_input, new_name)
    submit_button = await self._submit_button()

    try:
        async with transport.capture_templates(item_id=item_id) as templates:
            async with self._page.expect_response(
                self._is_update_response
            ) as update_event:
                async with self._page.expect_response(
                    self._is_draft_response
                ) as complete_event:
                    await submit_button.click()
        capture_update = await update_event.value
        capture_complete = await complete_event.value
        if not capture_update.ok or not self._contains_item_id(
            await capture_update.json(), item_id
        ):
            raise PageChanged("local update template acknowledgement is invalid")
        if not capture_complete.ok or await capture_complete.json() != {}:
            raise PageChanged("local complete template acknowledgement is invalid")

        draft_request = templates.optional(BrowserRequestTransport.DRAFT_PATH)
        update_request = templates.one(BrowserRequestTransport.UPDATE_PATH)
        complete_request = templates.one(BrowserRequestTransport.COMPLETE_PATH)

        patched_draft_request = None
        if draft_request is not None:
            patched_draft = patch_title_request(
                draft_request.payload,
                expected=expected_old_name,
                proposed=new_name,
            )
            patched_draft_request = draft_request.with_payload(patched_draft.payload)

        patched_update = patch_title_request(
            update_request.payload,
            expected=expected_old_name,
            proposed=new_name,
        )
        patched_update_request = update_request.with_payload(patched_update.payload)
        if not self._contains_item_id(patched_update_request.payload, item_id):
            raise ContractMismatch("captured item update does not match target")

        replay_requests = [patched_update_request, complete_request]
        if patched_draft_request is not None:
            replay_requests.insert(0, patched_draft_request)
        transport.validate_for_replay(*replay_requests, company_id=company_id)
    except (ContractMismatch, UnexpectedWriteRequest) as error:
        raise PageChanged("captured submission template is invalid") from error

    if patched_draft_request is not None:
        draft_replay = await transport.replay_draft(
            patched_draft_request,
            company_id=company_id,
        )
        await self._notify(
            self._on_draft_saved,
            {
                "endpoint": BrowserRequestTransport.DRAFT_PATH,
                "status": draft_replay.status,
                "item_id": item_id,
                "company_id": company_id,
                "changed_paths": list(patched_draft.changed_paths),
            },
        )

    await self._notify(
        self._on_submission_started,
        {
            "endpoint": BrowserRequestTransport.UPDATE_PATH,
            "complete_endpoint": BrowserRequestTransport.COMPLETE_PATH,
            "item_id": item_id,
            "company_id": company_id,
            "changed_paths": list(patched_update.changed_paths),
        },
    )
    await transport.replay_final(
        patched_update_request,
        complete_request,
        item_id=item_id,
        company_id=company_id,
    )
    await self._page.goto(edit_url, wait_until="domcontentloaded")
    name_input = await self._name_input()
    await self._wait_for_expected_name(name_input, new_name)
    return SubmissionResult.ACCEPTED
```

The local capture acknowledgements are generated by `BrowserRequestTransport`; validating them proves both required template requests were observed without treating them as remote submission success.

- [ ] **Step 6: Delete the obsolete UI-edit and draft-observation helpers**

Delete these private methods from `RepairWorker` because the new flow never writes the candidate into the page before capture:

```text
_replace_name
_replace_controlled_name
_replace_masked_name
_input_value_is_stable
_draft_failure_message
_safe_error_fields
_is_draft_update_response
_is_candidate_draft_response
_draft_request_observation
_contains_exact_value
```

Delete the unused `json` import. Keep `re` because `_submit_button()` uses it. Keep `_is_update_response`, `_is_draft_response`, `_contains_item_id`, page diagnostics, candidate maxlength validation, and stable-title verification.

- [ ] **Step 7: Run worker tests and confirm GREEN**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_repair_worker.py tests\unit\test_browser_requests.py tests\unit\test_submission_repository.py -q -p no:cacheprovider --basetemp .pytest-plan-task3-green
```

Expected: all selected tests pass. The fake records one click, no title-input interactions, optional draft behavior is explicit, and replay payloads differ only at one `name`.

- [ ] **Step 8: Commit the click-first worker**

```powershell
git add src/ozon_repair/repair/worker.py tests/conftest.py tests/unit/test_repair_worker.py
git commit -m "fix: patch title from submit-click templates"
```

### Task 4: Prove the flow in a localhost-only real browser

**Files:**
- Modify: `tests/integration/test_repair_page.py`

- [ ] **Step 1: Change the local page to submit the original title directly**

Extend `local_edit_server()` to accept an optional draft and unknown-write switch:

```python
def local_edit_server(
    *,
    update_ack_item_id: str = "item-1",
    emit_draft_on_submit: bool = True,
    emit_unknown_write: bool = False,
) -> Iterator[tuple[str, dict[str, object]]]:
```

Add `"unknown_calls": 0` to `state`. Change the existing `return """<!doctype html>`
statement to `page = """<!doctype html>`, replace the page script with this click
handler, and remove the input `change` handler entirely:

```javascript
document.getElementById('submit').addEventListener('click', async () => {
  const payload = {
    item_id: 'item-1',
    name: document.getElementById('name').value,
    price: document.getElementById('price').value,
    dimensions: document.getElementById('dimensions').value,
    images: document.getElementById('images').value,
    attributes: document.getElementById('attributes').value,
  };
  if (__EMIT_UNKNOWN__) {
    await fetch('/api/unknown/write', {
      method: 'POST',
      headers: {'content-type': 'application/json', 'x-o3-company-id': 'company-1'},
      body: JSON.stringify({item_id: 'item-1'}),
    });
  }
  if (__EMIT_DRAFT__) {
    await fetch('/api/draft_storage/update', {
      method: 'POST',
      headers: {'content-type': 'application/json', 'x-o3-company-id': 'company-1'},
      body: JSON.stringify({name: document.getElementById('name').value}),
    });
  }
  await fetch('/api/v1/item/update', {
    method: 'POST',
    headers: {'content-type': 'application/json', 'x-o3-company-id': 'company-1'},
    body: JSON.stringify(payload),
  });
  await fetch('/api/draft_storage/complete', {
    method: 'POST',
    headers: {'content-type': 'application/json', 'x-o3-company-id': 'company-1'},
    body: JSON.stringify({guid: 'draft-1'}),
  });
});
```

After the existing title replacement, replace the two script flags before returning HTML:

```python
page = page.replace("__TITLE__", str(state["draft_title"]))
page = page.replace("__EMIT_DRAFT__", json.dumps(emit_draft_on_submit))
return page.replace("__EMIT_UNKNOWN__", json.dumps(emit_unknown_write))
```

Import `json` at the top. Update the item endpoint so a successful update changes only the stored title used by the next page load:

```python
@app.post("/api/v1/item/update")
async def update(request: Request) -> list[dict[str, str]]:
    payload = await request.json()
    state["update_payload"] = payload
    state["draft_title"] = payload["name"]
    state["server_writes"].append("/api/v1/item/update")  # type: ignore[union-attr]
    return [{"item_id": update_ack_item_id}]
```

Add an endpoint that must never be reached during the unknown-write test:

```python
@app.post("/api/unknown/write")
async def unknown_write() -> dict[str, object]:
    state["unknown_calls"] = int(state["unknown_calls"]) + 1
    state["server_writes"].append("/api/unknown/write")  # type: ignore[union-attr]
    return {}
```

- [ ] **Step 2: Replace integration assertions and add the no-draft proof**

Update `test_local_edit_page_changes_only_name()` so it asserts the replay payload preserves every non-name field:

```python
assert state["draft_payload"] == {"name": "Новый заголовок"}
assert state["update_payload"] == {
    "item_id": "item-1",
    "name": "Новый заголовок",
    "price": "100",
    "dimensions": "10x20x30",
    "images": "image-1,image-2",
    "attributes": "colour=blue",
}
assert state["server_writes"] == [
    "/api/draft_storage/update",
    "/api/v1/item/update",
    "/api/draft_storage/complete",
]
```

Add this no-draft test:

```python
@pytest.mark.asyncio
async def test_local_edit_page_submits_without_draft_request() -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        page = await browser.new_page()
        checkpoints: list[tuple[str, list[str]]] = []
        with local_edit_server(emit_draft_on_submit=False) as (base_url, state):
            worker = RepairWorker(
                page=page,
                verify_company=lambda company_id: asyncio.sleep(0),
                seller_base_url=base_url,
                on_draft_saved=lambda evidence: checkpoints.append(
                    ("draft", list(state["server_writes"]))  # type: ignore[arg-type]
                ),
                on_submission_started=lambda evidence: checkpoints.append(
                    ("submission", list(state["server_writes"]))  # type: ignore[arg-type]
                ),
            )

            result = await worker.submit(
                item_id="item-1",
                expected_old_name="Original",
                new_name="Новый заголовок",
                company_id="company-1",
            )

            assert result is SubmissionResult.ACCEPTED
            assert checkpoints == [("submission", [])]
            assert state["draft_payload"] is None
            assert state["server_writes"] == [
                "/api/v1/item/update",
                "/api/draft_storage/complete",
            ]
        await browser.close()
```

The `("submission", [])` assertion proves the original button click was fully intercepted and no server write occurred before the durable final-submission checkpoint.

- [ ] **Step 3: Add a real-browser unknown-write fail-closed test**

Import `PageChanged` and add:

```python
@pytest.mark.asyncio
async def test_local_edit_page_blocks_unknown_write_before_replay() -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        page = await browser.new_page()
        with local_edit_server(emit_unknown_write=True) as (base_url, state):
            worker = RepairWorker(
                page=page,
                verify_company=lambda company_id: asyncio.sleep(0),
                seller_base_url=base_url,
            )

            with pytest.raises(PageChanged, match="template is invalid"):
                await worker.submit(
                    item_id="item-1",
                    expected_old_name="Original",
                    new_name="Новый заголовок",
                    company_id="company-1",
                )

            assert state["unknown_calls"] == 0
            assert state["server_writes"] == []
        await browser.close()
```

- [ ] **Step 4: Run the real-browser integration tests**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\integration\test_repair_page.py -q -p no:cacheprovider --basetemp .pytest-plan-task4
```

Expected: all tests pass locally. The optional-draft case writes draft/update/complete in order, the no-draft case writes only update/complete, a wrong update acknowledgement never calls complete, and an unknown write reaches the test server zero times.

- [ ] **Step 5: Commit the browser integration proof**

```powershell
git add tests/integration/test_repair_page.py
git commit -m "test: prove click-first title submission locally"
```

### Task 5: Run full local acceptance without contacting Ozon

**Files:**
- Verify only; no production file is created.

- [ ] **Step 1: Run all submission and repair tests together**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_browser_requests.py tests\unit\test_repair_worker.py tests\unit\test_submission_repository.py tests\unit\test_submission_service.py tests\integration\test_repair_page.py tests\integration\test_submission_fail_closed.py -q -p no:cacheprovider --basetemp .pytest-plan-acceptance-focused
```

Expected: all selected tests pass with no external network call and no skipped failure.

- [ ] **Step 2: Run the complete test suite**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp .pytest-plan-acceptance-full
```

Expected: the full suite passes; the existing environment-dependent skip may remain explicitly reported.

- [ ] **Step 3: Run static and syntax checks**

Run:

```powershell
.\.venv\Scripts\python.exe -m ruff check src tests
.\.venv\Scripts\python.exe -m compileall -q src tests
git diff --check
```

Expected: Ruff prints `All checks passed!`; `compileall` and `git diff --check` produce no errors.

- [ ] **Step 4: Prove the obsolete Tab/draft dependency is gone**

Run:

```powershell
rg -n "press\(\"Tab\"\)|45_000|candidate draft update was not observed|_replace_controlled_name|_replace_masked_name" src\ozon_repair\repair tests\unit\test_repair_worker.py tests\conftest.py
```

Expected: no match in the production repair path or its worker fakes/tests.

- [ ] **Step 5: Review the exact change boundary**

Run:

```powershell
git status --short
git diff --stat 14a42d8..HEAD
git log --oneline --decorate -6
```

Expected: only the files listed in this plan changed, the worktree is clean after the task commits, and no runtime database/profile/log artifact is committed.

- [ ] **Step 6: Stop before any real Ozon canary**

Do not start the FastAPI service, account Chrome, or a real submission run as part of this plan. Report the local verification evidence and request a new explicit user approval for exactly one real canary. The canary must retain the existing hard stop after item 1; the remaining 63 tasks must stay at zero attempts until separate human confirmation.

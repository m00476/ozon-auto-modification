# Ozon Real Write Contract Diagnostic Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add an explicitly enabled, one-canary-only diagnostic mode that changes item `5481494754` to `Пеналы` through the live Ozon UI, records a redacted request contract, and verifies the remote result without touching the other 63 tasks.

**Architecture:** Keep the existing request-replay worker unchanged for future batch work. Add a passive network observer and a separate direct-UI diagnostic worker, select it only when `--real-contract-diagnostic` is present, persist its redacted evidence in the existing `submission_run_items.evidence_json`, and reject `confirm-and-continue` while diagnostic mode is active.

**Tech Stack:** Python 3.12+, asyncio, Playwright CDP with visible Chrome, FastAPI, SQLite, pytest/pytest-asyncio, Ruff.

---

## File map and boundaries

- Create `src/ozon_repair/repair/contract_observer.py`: passive request/response observation and payload-shape summarization; never routes, fulfills, aborts, or replays traffic.
- Create `src/ozon_repair/repair/real_diagnostic.py`: semantic page snapshot, one title edit, one submit click, and post-click remote readback.
- Modify `src/ozon_repair/submissions/service.py`: add a diagnostic evidence hook; preserve existing canary state machine.
- Modify `src/ozon_repair/repositories/submissions.py`: merge already-redacted diagnostic evidence without changing the item phase.
- Modify `src/ozon_repair/web/services.py`: select the diagnostic worker only in explicit diagnostic mode and refuse continuation.
- Modify `src/ozon_repair/config.py` and `src/ozon_repair/main.py`: add the explicit CLI/config gate.
- Modify `tests/conftest.py`: make the fake page emit requests only after an actual edit, so tests cannot pass while the title remains unchanged.
- Add focused unit and integration tests; no frontend, scanner, translation, candidate-review, or normal replay changes.

### Task 1: Build the passive redacted contract observer

**Files:**
- Create: `src/ozon_repair/repair/contract_observer.py`
- Create: `tests/unit/test_contract_observer.py`

- [ ] **Step 1: Write failing observer tests**

Create tests that use event-emitting request/response fakes and assert the observer:

```python
@pytest.mark.asyncio
async def test_observer_records_order_shape_and_title_path_without_secrets() -> None:
    page = EventPage()
    observer = RealContractObserver(page, expected_origin="https://seller.ozon.ru")
    async with observer.observe() as sample:
        await page.emit_request(
            "POST",
            "https://seller.ozon.ru/api/v1/item/update?token=forbidden",
            headers={
                "content-type": "application/json",
                "x-o3-company-id": "3510821",
                "cookie": "secret",
                "authorization": "Bearer secret",
            },
            payload={
                "item_id": "5481494754",
                "name": "Пеналы",
                "csrf_token": "secret",
            },
        )
        await page.emit_response("https://seller.ozon.ru/api/v1/item/update", 200)

    evidence = sample.to_evidence()
    assert evidence["events"][0]["path"] == "/api/v1/item/update"
    assert evidence["events"][0]["method"] == "POST"
    assert evidence["events"][0]["title_paths"] == ["name"]
    assert evidence["events"][0]["item_ids"] == ["5481494754"]
    assert evidence["events"][1]["status"] == 200
    rendered = json.dumps(evidence, ensure_ascii=False).casefold()
    for forbidden in ("secret", "cookie", "authorization", "csrf", "token"):
        assert forbidden not in rendered


@pytest.mark.asyncio
async def test_observer_is_passive_and_detaches_every_listener() -> None:
    page = EventPage()
    observer = RealContractObserver(page)
    async with observer.observe():
        assert page.route_calls == []
    assert page.listener_count() == 0
    assert page.route_calls == []
```

Also cover non-Seller traffic being ignored, malformed JSON becoming `payload_kind="unparsed"`, request failure ordering, duplicate responses, and serialized `data.values` title-path discovery.

- [ ] **Step 2: Run the tests and verify RED**

Run:

```powershell
& '.\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_contract_observer.py -p no:cacheprovider --basetemp .pytest-real-contract-task1-red
```

Expected: collection fails because `ozon_repair.repair.contract_observer` does not exist.

- [ ] **Step 3: Implement immutable event and sample types**

Implement these public boundaries:

```python
@dataclass(frozen=True)
class ContractEvent:
    sequence: int
    kind: Literal["request", "response", "request_failed"]
    method: str | None
    path: str
    status: int | None
    safe_headers: Mapping[str, str]
    payload_kind: str | None
    payload_keys: tuple[str, ...]
    title_paths: tuple[str, ...]
    item_ids: tuple[str, ...]


@dataclass
class ContractSample:
    events: list[ContractEvent] = field(default_factory=list)

    def to_evidence(self) -> dict[str, object]:
        return {"events": [asdict(event) for event in self.events]}


class RealContractObserver:
    SAFE_HEADERS = {"content-type", "x-o3-company-id", "x-o3-language", "x-o3-app-name"}
    MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

    def __init__(self, page: Any, *, expected_origin: str = "https://seller.ozon.ru") -> None:
        self._page = page
        self._expected_origin = expected_origin.rstrip("/")
        self._sequence = 0

    @asynccontextmanager
    async def observe(self) -> AsyncIterator[ContractSample]:
        sample = ContractSample()

        def on_request(request: Any) -> None:
            self._append_request(sample, request)

        def on_response(response: Any) -> None:
            self._append_response(sample, response)

        def on_request_failed(request: Any) -> None:
            self._append_request_failed(sample, request)

        listeners = {
            "request": on_request,
            "response": on_response,
            "requestfailed": on_request_failed,
        }
        for event, callback in listeners.items():
            self._page.on(event, callback)
        try:
            yield sample
        finally:
            for event, callback in listeners.items():
                self._page.remove_listener(event, callback)
```

`observe()` must register `request`, `response`, and `requestfailed` listeners with `page.on()`, then remove those exact callbacks in `finally` with `page.remove_listener()`. It must never call `route`, `unroute`, `fulfill`, `abort`, `continue_`, `fetch`, or `evaluate`.

The payload summarizer must recursively inspect dictionaries, lists, and serialized `data.values`; retain only structural keys plus exact `name == proposed_name` paths, item IDs, and safe headers. Reject persistence if any output key contains `cookie`, `authorization`, `token`, `csrf`, or `password`.

- [ ] **Step 4: Verify GREEN and commit**

```powershell
& '.\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_contract_observer.py -p no:cacheprovider --basetemp .pytest-real-contract-task1-green
& '.\.venv\Scripts\python.exe' -m ruff check src/ozon_repair/repair/contract_observer.py tests/unit/test_contract_observer.py
& '.\.venv\Scripts\python.exe' -m compileall -q src/ozon_repair/repair/contract_observer.py tests/unit/test_contract_observer.py
git diff --check
git add src/ozon_repair/repair/contract_observer.py tests/unit/test_contract_observer.py
git commit -m "feat: observe redacted Ozon write contracts"
```

Expected: all commands exit zero and no captured evidence contains a banned credential name or value.

### Task 2: Implement one-click real title submission and remote verification

**Files:**
- Create: `src/ozon_repair/repair/real_diagnostic.py`
- Create: `tests/unit/test_real_diagnostic.py`
- Modify: `tests/conftest.py`

- [ ] **Step 1: Correct the fake and write failing behavior tests**

Change the submission fake so it emits update/complete only when the title input differs from its original value. Add tests proving the old no-edit click produces no write events.

Then add direct diagnostic tests:

```python
@pytest.mark.asyncio
async def test_real_submitter_edits_then_clicks_exactly_once_without_tab(page) -> None:
    result = await RealTitleSubmitter(page).submit(
        item_id="5481494754",
        offer_id="CJB2731A3@#839",
        expected_old_name="Old long title",
        new_name="Пеналы",
        company_id="3510821",
    )
    assert page.name_clicks == 1
    assert page.name_key_presses == ["Control+A"]
    assert page.name_typed == ["Пеналы"]
    assert "Tab" not in page.name_key_presses
    assert page.category_clicks == 0
    assert page.submit_clicks == 1
    assert result.after.title == "Пеналы"
    assert result.changed_fields == ("title", "moderation")


@pytest.mark.asyncio
async def test_timeout_after_click_never_clicks_again(page) -> None:
    page.submit_result = TimeoutError("result timeout")
    with pytest.raises(RealSubmissionOutcomeUnknown):
        await RealTitleSubmitter(page).submit(**TARGET)
    assert page.submit_clicks == 1
```

Also cover wrong account/company, wrong item, wrong offer, original-title drift, missing category/price/dimension snapshot, input value not remaining stable for five reads, duplicate submit buttons, post-click title unchanged, changed category/price/dimensions/weight/offer, and verification-page failure. Every post-click fault must be `RealSubmissionOutcomeUnknown`; no code path may retry.

- [ ] **Step 2: Run tests and verify RED**

```powershell
& '.\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_real_diagnostic.py tests/unit/test_repair_worker.py -p no:cacheprovider --basetemp .pytest-real-contract-task2-red
```

Expected: the new module is missing and the corrected fake exposes the old worker's no-edit assumption.

- [ ] **Step 3: Implement snapshots and the direct diagnostic worker**

Define immutable data returned by the semantic reader:

```python
@dataclass(frozen=True)
class ProductSnapshot:
    item_id: str
    offer_id: str
    title: str
    category: str
    price: str
    original_price: str
    length: str
    width: str
    height: str
    weight: str
    moderation: str


@dataclass(frozen=True)
class RealDiagnosticResult:
    before: ProductSnapshot
    after: ProductSnapshot
    contract: ContractSample
    changed_fields: tuple[str, ...]
```

`ProductSnapshotReader.read()` must use semantic labels already visible on the Ozon page: `名称`, `货号`, `类别和类型`, `您的价格`, `折扣前价格`, `包装长度，毫米`, `包装宽度，毫米`, `包装高度，毫米`, and `含包装重量，克`. If any required field is absent before the click, raise `PageChanged` and do not click. Moderation may be `before_submission`, `under_review`, or `unknown`; `unknown` is allowed before the click but not sufficient to declare post-click success.

Implement the click boundary literally:

```python
name_input = page.get_by_label("名称", exact=True)
await name_input.click()
await name_input.press("Control+A")
await name_input.type(new_name)
await self._wait_for_stable_value(name_input, new_name)
submit = page.get_by_role("button", name=re.compile("发送进行审核"), exact=True)
if await submit.count() != 1:
    raise PageChanged("expected exactly one review submission action")
await self._notify_submission_started(
    {
        "endpoint": "ui:发送进行审核",
        "item_id": item_id,
        "company_id": company_id,
        "changed_paths": ["title"],
        "click_count": 1,
    }
)
click_attempted = True
await submit.click()
```

Do not press `Tab`, call `blur`, click the category, patch a payload, call `BrowserRequestTransport`, or retry the click. Install `RealContractObserver` immediately before typing and keep it active through the first explicit UI result or timeout.

After the click, open a fresh temporary page from `page.context`, revisit the same edit URL, read a second snapshot, then close only that temporary verification page. Compare all fields. Success requires title `Пеналы`, unchanged offer/category/prices/dimensions/weight, and an explicit moderation/review state. Any ambiguity after `click_attempted=True` raises `RealSubmissionOutcomeUnknown` with redacted evidence attached.

- [ ] **Step 4: Verify GREEN and commit**

```powershell
& '.\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_real_diagnostic.py tests/unit/test_repair_worker.py -p no:cacheprovider --basetemp .pytest-real-contract-task2-green
& '.\.venv\Scripts\python.exe' -m ruff check src/ozon_repair/repair/real_diagnostic.py tests/unit/test_real_diagnostic.py tests/conftest.py
& '.\.venv\Scripts\python.exe' -m compileall -q src/ozon_repair/repair/real_diagnostic.py tests/unit/test_real_diagnostic.py tests/conftest.py
git diff --check
git add src/ozon_repair/repair/real_diagnostic.py tests/unit/test_real_diagnostic.py tests/conftest.py
git commit -m "feat: add one-click real title diagnostic"
```

### Task 3: Persist diagnostic evidence without inventing a second run system

**Files:**
- Modify: `src/ozon_repair/repositories/submissions.py`
- Modify: `src/ozon_repair/submissions/service.py`
- Modify: `tests/unit/test_submission_repository.py`
- Modify: `tests/unit/test_submission_service.py`

- [ ] **Step 1: Write failing repository and service tests**

Add a repository test that claims the canary, records `submission_started`, then merges:

```python
repository.record_diagnostic_evidence(
    run.id,
    item.task_id,
    {
        "target": {
            "account_id": 1,
            "shop_id": 1,
            "company_id": "3510821",
            "item_id": "5481494754",
            "offer_id": "CJB2731A3@#839",
        },
        "click_count": 1,
        "contract": {"events": []},
        "verification": {"title": "Пеналы", "changed_fields": ["title", "moderation"]},
    },
)
assert repository.get(run.id).items[0].evidence["diagnostic"]["click_count"] == 1
```

Assert evidence merge preserves the existing `submission` checkpoint and does not change `phase`. Add parametrized rejection tests for nested banned keys and banned values resembling Seller access/refresh tokens.

Add a service test whose diagnostic worker calls the new evidence hook and returns `ACCEPTED`; assert only item 1 has `attempts=1`, the other 63 remain `ready/attempts=0/submitted_at=NULL`, and the run stops at `AWAITING_CANARY_CONFIRMATION`.

Add a repository test for `rearm_verified_safe_canary()` using a prior terminal run. It must reject rearming unless the old item is `FAILED/FAILED_SAFE`, `submission_started_at IS NULL`, the task is `PAGE_CHANGED`, `submitted_at IS NULL`, the item/title/offer match the approved snapshot, no active shop run exists, and the caller provides evidence containing `confirmed_by`, `confirmed_at`, and the remotely read original title. The successful test must prove only task 1 returns to `READY/attempts=0`; tasks 2–64 remain unchanged.

- [ ] **Step 2: Verify RED**

```powershell
& '.\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_submission_repository.py tests/unit/test_submission_service.py -k diagnostic -p no:cacheprovider --basetemp .pytest-real-contract-task3-red
```

Expected: `record_diagnostic_evidence` and the hook do not exist.

- [ ] **Step 3: Add the generic evidence merge and hook**

Add:

```python
@dataclass(frozen=True)
class SubmissionHooks:
    draft_saved: Callable[[dict[str, object]], None]
    submission_started: Callable[[dict[str, object]], None]
    diagnostic_observed: Callable[[dict[str, object]], None]
```

`SubmissionRepository.record_diagnostic_evidence()` must run `BEGIN IMMEDIATE`, require the item to be `PROCESSING` in `SUBMITTING`, load and validate `evidence_json`, set only `merged["diagnostic"]`, and commit with a compare-and-set update. Reuse `_validate_evidence()` and extend it to reject both banned key names and known credential-shaped strings; do not add a new table or store request bodies.

Implement `rearm_verified_safe_canary()` as one `BEGIN IMMEDIATE` transaction. Recheck every condition from the failing test, merge `manual_remote_readback` into the old run item's evidence, then update exactly one `repair_tasks` row from `PAGE_CHANGED` to `READY`, reset `attempts` to zero, and clear only its last error fields. A row-count mismatch rolls back. This is the only permitted recovery path; runtime code must not issue ad-hoc SQL updates.

Wire `diagnostic_observed` in `SubmissionService._submit_item()` to this repository method. The normal replay worker may ignore the hook. The diagnostic worker must call it exactly once after remote readback, or once from its exception path with `outcome="uncertain"`.

- [ ] **Step 4: Verify GREEN and commit**

```powershell
& '.\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_submission_repository.py tests/unit/test_submission_service.py tests/integration/test_submission_fail_closed.py -p no:cacheprovider --basetemp .pytest-real-contract-task3-green
& '.\.venv\Scripts\python.exe' -m ruff check src/ozon_repair/repositories/submissions.py src/ozon_repair/submissions/service.py tests/unit/test_submission_repository.py tests/unit/test_submission_service.py
git diff --check
git add src/ozon_repair/repositories/submissions.py src/ozon_repair/submissions/service.py tests/unit/test_submission_repository.py tests/unit/test_submission_service.py
git commit -m "feat: persist redacted submission diagnostics"
```

### Task 4: Add an explicit diagnostic-mode gate and hard-stop the remainder

**Files:**
- Modify: `src/ozon_repair/config.py`
- Modify: `src/ozon_repair/main.py`
- Modify: `src/ozon_repair/web/services.py`
- Modify: `tests/unit/test_config.py`
- Modify: `tests/unit/test_local_submission_service.py`
- Modify: `tests/integration/test_submission_routes.py`

- [ ] **Step 1: Write failing configuration, wiring, and stop tests**

Cover these exact rules:

```python
def test_diagnostic_requires_submission_enablement(tmp_path) -> None:
    with pytest.raises(ValueError, match="requires submission_enabled"):
        AppSettings(data_dir=tmp_path, real_contract_diagnostic=True)


@pytest.mark.asyncio
async def test_diagnostic_mode_refuses_confirm_and_continue(service) -> None:
    with pytest.raises(FormalModeDisabled, match="diagnostic mode never continues"):
        await service.confirm_and_continue(15, "马允杰")
    assert service.repository.claim_next_calls == 0
```

Assert production wiring constructs `RealTitleSubmitter` only when both flags are true; without the diagnostic flag it still constructs the existing `BrowserRequestTransport` and `RepairWorker`. Assert diagnostic mode never calls `BrowserRequestTransport`, request replay, `confirm_canary`, or `claim_next`.

- [ ] **Step 2: Verify RED**

```powershell
& '.\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_config.py tests/unit/test_local_submission_service.py tests/integration/test_submission_routes.py -k diagnostic -p no:cacheprovider --basetemp .pytest-real-contract-task4-red
```

- [ ] **Step 3: Implement the explicit gate**

Add `real_contract_diagnostic: bool = False` to `AppSettings` and an `@model_validator(mode="after")` that rejects diagnostic mode unless `submission_enabled` is true.

Add CLI flag:

```python
parser.add_argument(
    "--real-contract-diagnostic",
    action="store_true",
    help="allow one direct-UI canary for redacted contract discovery",
)
if args.real_contract_diagnostic and not args.enable_submission:
    parser.error("--real-contract-diagnostic requires --enable-submission")
```

Pass the flag into `LocalSubmissionService`. In `_ManagedSubmissionWorker.submit()`, select the new direct worker only for diagnostic mode; otherwise retain the current replay worker unchanged. In `LocalSubmissionService.confirm_and_continue()`, check the mode before any repository transition and raise `FormalModeDisabled("diagnostic mode never continues beyond one canary")`.

- [ ] **Step 4: Verify GREEN and commit**

```powershell
& '.\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_config.py tests/unit/test_local_submission_service.py tests/integration/test_submission_routes.py tests/integration/test_submission_fail_closed.py -p no:cacheprovider --basetemp .pytest-real-contract-task4-green
& '.\.venv\Scripts\python.exe' -m ruff check src/ozon_repair/config.py src/ozon_repair/main.py src/ozon_repair/web/services.py tests/unit/test_config.py tests/unit/test_local_submission_service.py tests/integration/test_submission_routes.py
git diff --check
git add src/ozon_repair/config.py src/ozon_repair/main.py src/ozon_repair/web/services.py tests/unit/test_config.py tests/unit/test_local_submission_service.py tests/integration/test_submission_routes.py
git commit -m "feat: gate real contract diagnostic mode"
```

### Task 5: Prove the local implementation before any Ozon write

**Files:**
- Create: `tests/integration/test_real_diagnostic_page.py`
- Modify: `README.md`

- [ ] **Step 1: Add a localhost Playwright integration page**

Serve a local page whose controlled title field updates its state only after keyboard input, whose category control records focus/clicks, and whose submit handler emits background POST plus update and complete POSTs. Test that:

- title becomes `Пеналы` before the first POST;
- category focus/click count remains zero;
- submit click count is exactly one;
- observer order matches the browser's actual order;
- timeout and disconnect paths never issue a second click;
- verification uses a separate page and closes it;
- stored evidence passes the sensitive-data scanner.

- [ ] **Step 2: Run the focused integration test twice**

```powershell
& '.\.venv\Scripts\python.exe' -m pytest -q tests/integration/test_real_diagnostic_page.py -p no:cacheprovider --basetemp .pytest-real-contract-task5-a
& '.\.venv\Scripts\python.exe' -m pytest -q tests/integration/test_real_diagnostic_page.py -p no:cacheprovider --basetemp .pytest-real-contract-task5-b
```

Expected: both runs pass with one click and zero category interaction.

- [ ] **Step 3: Document the guarded command**

Add this exact diagnostic startup command to `README.md`:

```powershell
& '.\.venv\Scripts\python.exe' -m ozon_repair.main `
  --data-dir 'D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03' `
  --enable-submission `
  --real-contract-diagnostic
```

Document that `/api/submission-runs/canary` is the only permitted write entry in this mode and `/confirm-canary` always returns a conflict/disabled response.

- [ ] **Step 4: Run the complete local gate**

```powershell
& '.\.venv\Scripts\python.exe' -m pytest -q -p no:cacheprovider --basetemp .pytest-real-contract-full
& '.\.venv\Scripts\python.exe' -m ruff check src tests
& '.\.venv\Scripts\python.exe' -m compileall -q src tests
git diff --check
```

Expected: all tests pass, Ruff says `All checks passed!`, compileall and diff check exit zero.

- [ ] **Step 5: Commit**

```powershell
git add tests/integration/test_real_diagnostic_page.py README.md
git commit -m "test: verify real contract diagnostic boundary"
```

### Task 6: Execute the authorized Ozon-839 canary once

**Files:**
- Runtime data only: `data/live-pilot-2026-07-15-03/repair.sqlite3`
- Runtime evidence only: existing `submission_run_items.evidence_json`

- [ ] **Step 1: Verify the repository and create a database backup**

Require a clean tracked worktree and record the current commit. Copy the database to a timestamped `.bak`, then calculate source and backup length plus SHA-256. Abort before Chrome startup if they differ.

- [ ] **Step 2: Run a read-only preflight audit**

Using SQLite queries, prove:

- account `1` and shop `1` are enabled and paired;
- shop company is `3510821` and display name is Ozon-839;
- approved review batch and candidate digest still match;
- task 1 targets item `5481494754`, offer `CJB2731A3@#839`, proposed title `Пеналы`;
- the old task-1 run is a safe pre-submit failure and is eligible for `rearm_verified_safe_canary()`;
- the other 63 tasks are `ready`, `attempts=0`, `submitted_at IS NULL`;
- no active submission run exists.

Any failed assertion aborts without starting diagnostic mode.

After the read-only Ozon page confirms the original title and unchanged protected fields, call `rearm_verified_safe_canary()` once with reviewer `马允杰`, the observed original title, and the prior run/item identifiers. Immediately repeat the 64-task count audit. Do not rearm through direct SQLite statements.

- [ ] **Step 3: Start diagnostic mode and perform selector-only preflight**

Start the guarded command from Task 5. Activate account 1's dedicated Chrome and verify authenticated shop `3510821`. Open the target product and require all pre-click snapshot fields to be readable. This preflight is read-only; if a selector is missing, stop the server and fix the selector under a new local test before requesting any new live authorization.

- [ ] **Step 4: Trigger exactly one canary**

Call `/api/submission-runs/canary` once with account `1`, shop `1`, and the approved batch ID. Do not call `/confirm-canary`, do not retry the HTTP call after a timeout, and do not click the Ozon submit button manually while the worker is running.

- [ ] **Step 5: Reconcile from Ozon and local evidence**

Reopen item `5481494754` and classify:

- `Пеналы` plus explicit review state and unchanged protected fields: accepted canary;
- old title with no review/draft change: safe failure;
- `Пеналы` with unclear state, unreadable page, or any protected-field drift: uncertain/manual review.

Then query the database and prove task 1 alone has `attempts=1`; the other 63 remain untouched. Export only the redacted evidence object for review. Never infer success from HTTP 2xx alone.

Analyze that evidence before any adapter change: separate background POSTs from item/draft writes; state whether draft, update, and complete exist and in what order; identify the exact title field path; correlate item/company/guid/checksum-style fields with earlier page responses without persisting credentials; distinguish HTTP success from a business acknowledgement; and prove the protected-field diff is empty.

- [ ] **Step 6: Stop and report; do not confirm the batch**

Stop the diagnostic server, leave the run awaiting canary confirmation or stopped uncertain, and report the observed paths, order, title path, response statuses, remote title/state, protected-field comparison, and remaining-task counts. Do not implement the final request-replay adapter until this sample is manually reviewed.

### Task 7: Final review checkpoint

**Files:**
- No production changes expected unless review identifies a verified defect.

- [ ] **Step 1: Specification coverage review**

Compare implementation and live evidence against `docs/superpowers/specs/2026-07-17-ozon-real-write-contract-diagnostic-design.md`. Reject completion if the observer can alter traffic, if the click count can exceed one, if continuation is possible in diagnostic mode, if credentials can persist, or if remote readback is skipped.

- [ ] **Step 2: Regression review**

Confirm normal replay mode still uses `BrowserRequestTransport` unchanged, scanner/candidate/review paths are unaffected, and the corrected fake cannot generate write requests before a real title edit.

- [ ] **Step 3: Final verification**

Run the full local gate from Task 5 once more. Do not rerun the real Ozon canary. The one live execution is evidence, not a repeatable test.

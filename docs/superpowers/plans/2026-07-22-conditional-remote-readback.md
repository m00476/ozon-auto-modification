# Conditional Remote Readback Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the fixed two-second post-submit delay with a bounded 15-second condition-based readback that keeps Ozon write acknowledgements observable and never clicks submit twice.

**Architecture:** Keep the existing preflight, input-stability, and one-click submission flow in `RealTitleSubmitter`. Add a private reconciliation result and method in the same module; it owns one temporary verification page, polls it while the original-page contract observer remains active, and returns a normalized terminal reason plus sanitized metrics. Existing repository, API, UI, batch, and acknowledgement-parser boundaries remain unchanged.

**Tech Stack:** Python 3.12+, asyncio, Playwright, pytest, FastAPI local integration fixture, Ruff.

**Design spec:** `docs/superpowers/specs/2026-07-22-conditional-remote-readback-design.md`

---

## File map

- Modify `src/ozon_repair/repair/real_diagnostic.py`: add the bounded reconciliation state machine and integrate it inside the observer lifetime.
- Modify `tests/unit/test_real_diagnostic.py`: prove delayed readback, retries, terminal classifications, metrics, page cleanup, and exactly one click.
- Modify `tests/integration/test_real_diagnostic_page.py`: add a delayed local persistence/acknowledgement scenario using a real Playwright page.

No new production module is needed. The state machine depends directly on `ProductSnapshot`, `ContractSample`, and the submitter's protected-field list, so keeping it private in `real_diagnostic.py` avoids a circular dependency or a new public abstraction.

### Task 1: Specify bounded reconciliation with unit tests

**Files:**
- Modify: `tests/unit/test_real_diagnostic.py:42-150`
- Modify: `tests/unit/test_real_diagnostic.py:285-443`

- [ ] **Step 1: Extend the unit fakes to expose waits and verification navigation**

Add wait tracking to `Page` without introducing real sleeps:

```python
class Page:
    def __init__(self, *, context: Context | None = None) -> None:
        self.context = context or Context()
        self.url = "about:blank"
        self.title = OLD_TITLE
        self.input_values: list[str] = []
        self.selection_all = False
        self.name_clicks = 0
        self.name_key_presses: list[str] = []
        self.name_typed: list[str] = []
        self.category_clicks = 0
        self.submit_clicks = 0
        self.submit_button_count = 1
        self.submit_error: Exception | None = None
        self.waits: list[int] = []
        self.goto_count = 0
        self.closed = False

    async def goto(self, url: str, *, wait_until: str) -> None:
        assert wait_until == "domcontentloaded"
        self.goto_count += 1
        self.url = url

    async def wait_for_timeout(self, milliseconds: int) -> None:
        assert milliseconds >= 0
        self.waits.append(milliseconds)
```

Keep the existing locator methods and `close()` method unchanged.

- [ ] **Step 2: Add a delayed-success test**

Append this test after the current happy-path test:

```python
@pytest.mark.asyncio
async def test_reconciliation_retries_old_title_then_accepts() -> None:
    page = Page()
    observed: list[dict[str, object]] = []
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SnapshotReader(
            snapshot(),
            snapshot(),
            snapshot(),
            snapshot(title="Пеналы", moderation="under_review"),
        ),
        observer_factory=Observer,
        on_diagnostic_observed=observed.append,
        reconciliation_timeout_ms=3_000,
        reconciliation_interval_ms=1_000,
    )

    result = await submitter.run(**TARGET)

    assert result.after.title == "Пеналы"
    verification = observed[0]["verification"]
    assert verification["attempt_count"] == 3
    assert verification["read_failure_count"] == 0
    assert verification["terminal_reason"] == "verified"
    assert isinstance(verification["elapsed_ms"], int)
    assert verification["elapsed_ms"] >= 0
    verification_page = page.context.verification_pages[0]
    assert verification_page.goto_count == 3
    assert verification_page.waits == [1_000, 1_000]
    assert verification_page.closed is True
    assert page.submit_clicks == 1
```

- [ ] **Step 3: Add a transient-read-failure test**

Add a reader that can raise a supplied exception in sequence:

```python
class SequencedSnapshotReader:
    def __init__(self, *values: ProductSnapshot | Exception) -> None:
        self.values = list(values)

    async def read(self, page, *, item_id: str) -> ProductSnapshot:  # type: ignore[no-untyped-def]
        assert page is not None
        value = self.values.pop(0)
        if isinstance(value, Exception):
            raise value
        assert value.item_id == item_id
        return value
```

Then append:

```python
@pytest.mark.asyncio
async def test_reconciliation_recovers_from_transient_read_failure() -> None:
    page = Page()
    observed: list[dict[str, object]] = []
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SequencedSnapshotReader(
            snapshot(),
            PageChanged("temporary read failure"),
            snapshot(title="Пеналы", moderation="under_review"),
        ),
        observer_factory=Observer,
        on_diagnostic_observed=observed.append,
        reconciliation_timeout_ms=2_000,
        reconciliation_interval_ms=1_000,
    )

    result = await submitter.run(**TARGET)

    assert result.after.title == "Пеналы"
    verification = observed[0]["verification"]
    assert verification["attempt_count"] == 2
    assert verification["read_failure_count"] == 1
    assert verification["terminal_reason"] == "verified"
    assert page.submit_clicks == 1
```

- [ ] **Step 4: Add fail-closed terminal-state tests**

Append these focused tests:

```python
@pytest.mark.asyncio
async def test_reconciliation_stops_immediately_for_unexpected_remote_title() -> None:
    page = Page()
    observed: list[dict[str, object]] = []
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SnapshotReader(
            snapshot(),
            snapshot(title="Другой заголовок", moderation="under_review"),
        ),
        observer_factory=Observer,
        on_diagnostic_observed=observed.append,
        reconciliation_timeout_ms=15_000,
        reconciliation_interval_ms=1_000,
    )

    with pytest.raises(RealSubmissionOutcomeUnknown, match="unexpected remote title"):
        await submitter.run(**TARGET)

    verification = observed[0]["verification"]
    assert verification["attempt_count"] == 1
    assert verification["terminal_reason"] == "unexpected_remote_title"
    assert page.context.verification_pages[0].waits == []
    assert page.context.verification_pages[0].closed is True
    assert page.submit_clicks == 1


@pytest.mark.asyncio
async def test_reconciliation_exhausts_window_without_second_click() -> None:
    page = Page()
    observed: list[dict[str, object]] = []
    submitter = RealTitleSubmitter(
        page=page,
        verify_company=verify_company,
        snapshot_reader=SnapshotReader(
            snapshot(), snapshot(), snapshot(), snapshot()
        ),
        observer_factory=Observer,
        on_diagnostic_observed=observed.append,
        reconciliation_timeout_ms=3_000,
        reconciliation_interval_ms=1_000,
    )

    with pytest.raises(RealSubmissionOutcomeUnknown, match="not updated"):
        await submitter.run(**TARGET)

    verification = observed[0]["verification"]
    assert verification["attempt_count"] == 3
    assert verification["terminal_reason"] == "remote_title_not_updated"
    assert page.submit_clicks == 1
```

Retain the existing protected-field-drift and missing-acknowledgement tests; they continue to prove the other two fail-closed branches.

- [ ] **Step 5: Add constructor validation tests**

```python
@pytest.mark.parametrize(
    ("timeout_ms", "interval_ms"),
    [(0, 1_000), (-1, 1_000), (15_000, 0), (15_000, -1), (500, 1_000)],
)
def test_reconciliation_configuration_must_be_positive_and_ordered(
    timeout_ms: int,
    interval_ms: int,
) -> None:
    with pytest.raises(ValueError):
        RealTitleSubmitter(
            page=Page(),
            verify_company=verify_company,
            reconciliation_timeout_ms=timeout_ms,
            reconciliation_interval_ms=interval_ms,
        )
```

- [ ] **Step 6: Run the focused tests and verify RED**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest -q `
  tests/unit/test_real_diagnostic.py::test_reconciliation_retries_old_title_then_accepts `
  tests/unit/test_real_diagnostic.py::test_reconciliation_recovers_from_transient_read_failure `
  tests/unit/test_real_diagnostic.py::test_reconciliation_stops_immediately_for_unexpected_remote_title `
  tests/unit/test_real_diagnostic.py::test_reconciliation_exhausts_window_without_second_click `
  tests/unit/test_real_diagnostic.py::test_reconciliation_configuration_must_be_positive_and_ordered
```

Expected: FAIL because `RealTitleSubmitter` does not accept the new reconciliation parameters and still performs one fixed-delay read.

- [ ] **Step 7: Commit the failing specification tests**

```powershell
git add tests/unit/test_real_diagnostic.py
git commit -m "test: specify conditional remote readback"
```

### Task 2: Implement the private reconciliation state machine

**Files:**
- Modify: `src/ozon_repair/repair/real_diagnostic.py:1-7`
- Modify: `src/ozon_repair/repair/real_diagnostic.py:46-52`
- Modify: `src/ozon_repair/repair/real_diagnostic.py:149-170`
- Modify: `src/ozon_repair/repair/real_diagnostic.py:220-338`

- [ ] **Step 1: Add imports and the private result type**

Add `asyncio`, `math`, and `time`, import `ContractAcknowledgements`, and define the private immutable result directly after `RealDiagnosticResult`:

```python
import asyncio
import inspect
import math
import re
import time

from ozon_repair.repair.diagnostic_acceptance import (
    ContractAcknowledgements,
    contract_acknowledgements,
)


@dataclass(frozen=True)
class _RemoteReconciliation:
    after: ProductSnapshot | None
    acknowledgements: ContractAcknowledgements
    attempt_count: int
    read_failure_count: int
    elapsed_ms: int
    terminal_reason: str
    protected_changes: tuple[str, ...] = ()
```

- [ ] **Step 2: Replace the fixed-wait constructor parameter**

Use explicit internal defaults and fail early on invalid combinations:

```python
def __init__(
    self,
    *,
    page: Any,
    verify_company: CompanyVerifier,
    snapshot_reader: ProductSnapshotReader | Any | None = None,
    observer_factory: ObserverFactory = RealContractObserver,
    on_submission_started: EvidenceCallback | None = None,
    on_diagnostic_observed: EvidenceCallback | None = None,
    seller_base_url: str = "https://seller.ozon.ru",
    reconciliation_timeout_ms: int = 15_000,
    reconciliation_interval_ms: int = 1_000,
) -> None:
    if reconciliation_timeout_ms <= 0:
        raise ValueError("reconciliation_timeout_ms must be positive")
    if reconciliation_interval_ms <= 0:
        raise ValueError("reconciliation_interval_ms must be positive")
    if reconciliation_interval_ms > reconciliation_timeout_ms:
        raise ValueError("reconciliation interval cannot exceed timeout")
    self._page = page
    self._verify_company = verify_company
    self._snapshot_reader = snapshot_reader or ProductSnapshotReader()
    self._observer_factory = observer_factory
    self._on_submission_started = on_submission_started
    self._on_diagnostic_observed = on_diagnostic_observed
    self._seller_base_url = seller_base_url.rstrip("/")
    self._reconciliation_timeout_ms = reconciliation_timeout_ms
    self._reconciliation_interval_ms = reconciliation_interval_ms
```

- [ ] **Step 3: Add the bounded reconciliation method**

Add this method before `_validate_preflight`:

```python
async def _reconcile_remote(
    self,
    *,
    edit_url: str,
    before: ProductSnapshot,
    new_name: str,
    item_id: str,
    contract: ContractSample,
) -> _RemoteReconciliation:
    started = time.monotonic()
    attempt_count = 0
    read_failure_count = 0
    after: ProductSnapshot | None = None
    protected_changes: tuple[str, ...] = ()
    terminal_reason: str | None = None
    verification_page = None
    max_attempts = max(
        1,
        math.ceil(
            self._reconciliation_timeout_ms / self._reconciliation_interval_ms
        ),
    )

    try:
        async with asyncio.timeout(self._reconciliation_timeout_ms / 1_000):
            verification_page = await self._page.context.new_page()
            for attempt_index in range(max_attempts):
                attempt_count += 1
                try:
                    await verification_page.goto(
                        edit_url,
                        wait_until="domcontentloaded",
                    )
                    current = await self._snapshot_reader.read(
                        verification_page,
                        item_id=item_id,
                    )
                except Exception:
                    read_failure_count += 1
                else:
                    after = current
                    protected_changes = tuple(
                        field_name
                        for field_name in self._PROTECTED_FIELDS
                        if getattr(before, field_name) != getattr(current, field_name)
                    )
                    if protected_changes:
                        terminal_reason = "protected_fields_changed"
                        break
                    if current.title not in {before.title, new_name}:
                        terminal_reason = "unexpected_remote_title"
                        break
                    acknowledgements = contract_acknowledgements(
                        contract.events,
                        item_id=item_id,
                    )
                    if current.title == new_name and acknowledgements.accepted:
                        terminal_reason = "verified"
                        break

                if attempt_index + 1 < max_attempts:
                    await verification_page.wait_for_timeout(
                        self._reconciliation_interval_ms
                    )
    except TimeoutError:
        pass
    except Exception:
        read_failure_count += 1
    finally:
        if verification_page is not None:
            try:
                await verification_page.close()
            except Exception:
                if after is None:
                    read_failure_count += 1

    acknowledgements = contract_acknowledgements(
        contract.events,
        item_id=item_id,
    )
    if terminal_reason is None:
        if after is None:
            terminal_reason = "remote_state_unreadable"
        elif after.title == new_name and not acknowledgements.accepted:
            terminal_reason = "required_acknowledgements_missing"
        elif after.title == before.title:
            terminal_reason = "remote_title_not_updated"
        else:
            terminal_reason = "remote_state_incomplete"

    elapsed_ms = max(0, round((time.monotonic() - started) * 1_000))
    return _RemoteReconciliation(
        after=after,
        acknowledgements=acknowledgements,
        attempt_count=attempt_count,
        read_failure_count=read_failure_count,
        elapsed_ms=elapsed_ms,
        terminal_reason=terminal_reason,
        protected_changes=protected_changes,
    )
```

The method catches ordinary page/read errors but deliberately does not catch `asyncio.CancelledError`, so service shutdown cancellation continues to propagate.

- [ ] **Step 4: Keep reconciliation inside the observer lifetime**

Replace the fixed `wait_for_timeout(self._result_wait_ms)` and the later one-shot verification-page block with a call made before leaving `observer.observe()`:

```python
async with observer.observe() as contract:
    trace = InputTrace(original=expected_old_name, candidate=new_name)
    await name_input.click()
    await name_input.press("Control+A")
    await name_input.press("Backspace")
    trace.add(
        "after_clear",
        await name_input.input_value(),
        sample_index=0,
        consecutive_matches=0,
    )
    await name_input.press_sequentially(new_name, delay=20)
    trace.add(
        "after_typing",
        await name_input.input_value(),
        sample_index=0,
        consecutive_matches=0,
    )
    input_evidence = await self._wait_for_stable_value(
        name_input,
        trace=trace,
        item_id=item_id,
        offer_id=offer_id,
    )
    await self._notify(
        self._on_submission_started,
        {
            "endpoint": "ui:发送进行审核",
            "item_id": item_id,
            "company_id": company_id,
            "changed_paths": ["title"],
            "click_count": 1,
        },
    )
    input_evidence["submit_clicked"] = True
    try:
        await submit_button.click()
    except BaseException as error:
        click_error = error
    reconciliation = await self._reconcile_remote(
        edit_url=edit_url,
        before=before,
        new_name=new_name,
        item_id=item_id,
        contract=contract,
    )
```

Do not add any click inside `_reconcile_remote`.

- [ ] **Step 5: Map reconciliation into compatible evidence and outcomes**

After the observer closes, replace the old one-shot verification branches with:

```python
after = reconciliation.after
evidence = self._evidence(
    before=before,
    after=after,
    contract=contract,
    item_id=item_id,
    offer_id=offer_id,
    company_id=company_id,
    outcome="accepted",
    input_evidence=input_evidence,
)
verification = evidence["verification"]
assert isinstance(verification, dict)
verification.update(
    {
        "attempt_count": reconciliation.attempt_count,
        "read_failure_count": reconciliation.read_failure_count,
        "elapsed_ms": reconciliation.elapsed_ms,
        "terminal_reason": reconciliation.terminal_reason,
        "acknowledgements": asdict(reconciliation.acknowledgements),
    }
)
changed_fields = self._changed_fields(before, after) if after is not None else ()
if after is not None:
    verification["changed_fields"] = list(changed_fields)

messages = {
    "remote_state_unreadable": "remote product state could not be read",
    "remote_title_not_updated": "remote title was not updated",
    "required_acknowledgements_missing": (
        "required submission acknowledgements were not observed"
    ),
    "protected_fields_changed": (
        "protected fields changed after title submission"
    ),
    "unexpected_remote_title": "unexpected remote title after submission",
    "remote_state_incomplete": "remote submission state remained incomplete",
}
if reconciliation.terminal_reason != "verified":
    await self._raise_uncertain(
        messages[reconciliation.terminal_reason],
        evidence=evidence,
        cause=click_error,
    )

assert after is not None
await self._notify(self._on_diagnostic_observed, evidence)
return RealDiagnosticResult(
    before,
    after,
    contract,
    changed_fields,
    input_evidence,
)
```

This preserves the existing exception messages used by repository/service tests while adding a distinct message for an unexpected third title.

- [ ] **Step 6: Run the real-diagnostic unit suite and verify GREEN**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_real_diagnostic.py
```

Expected: all tests in `test_real_diagnostic.py` PASS. In particular, every post-click uncertain test must still assert `page.submit_clicks == 1`.

- [ ] **Step 7: Run focused repository/service regressions**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest -q `
  tests/unit/test_submission_repository.py `
  tests/unit/test_submission_service.py `
  tests/unit/test_local_submission_service.py
```

Expected: PASS with no evidence-validation or state-transition regression.

- [ ] **Step 8: Commit the production implementation**

```powershell
git add src/ozon_repair/repair/real_diagnostic.py tests/unit/test_real_diagnostic.py
git commit -m "feat: poll remote title reconciliation"
```

### Task 3: Prove delayed persistence with a real Playwright page

**Files:**
- Modify: `tests/integration/test_real_diagnostic_page.py:30-126`
- Modify: `tests/integration/test_real_diagnostic_page.py:153-270`

- [ ] **Step 1: Add a controlled update delay to the local server**

Extend the fixture signature and update handler:

```python
@contextmanager
def diagnostic_page_server(
    *,
    persist_update: bool = True,
    rewrite_title_after_input: bool = False,
    update_delay_seconds: float = 0.0,
) -> Iterator[tuple[str, dict]]:
    @app.post("/api/v1/item/update")
    async def update(request: Request) -> dict[str, object]:
        payload = await request.json()
        state["writes"].append(("/api/v1/item/update", payload))  # type: ignore[union-attr]
        if update_delay_seconds:
            await asyncio.sleep(update_delay_seconds)
        if persist_update:
            state["title"] = payload["name"]
            state["under_review"] = True
        return {"ok": True, "item_id": ITEM_ID}
```

Leave the surrounding fixture, HTML, state object, and other routes unchanged. The only functional changes in this step are the new argument and the shown delay inside the existing update route.

- [ ] **Step 2: Rename existing constructor arguments**

In all three existing integration tests, replace `result_wait_ms` with bounded reconciliation settings. Use:

```python
reconciliation_timeout_ms=1_000,
reconciliation_interval_ms=50,
```

For the pre-click unstable-input test, these values are never consumed because submission is correctly blocked before the click.

- [ ] **Step 3: Add the delayed-persistence integration test**

```python
@pytest.mark.asyncio
async def test_delayed_update_is_reconciled_while_contract_listener_stays_open() -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        context = await browser.new_context()
        page = await context.new_page()
        evidence: list[dict[str, object]] = []
        with diagnostic_page_server(update_delay_seconds=0.25) as (base_url, state):
            submitter = RealTitleSubmitter(
                page=page,
                verify_company=verify_company,
                observer_factory=lambda observed_page: RealContractObserver(
                    observed_page,
                    expected_origin=base_url,
                ),
                on_diagnostic_observed=evidence.append,
                seller_base_url=base_url,
                reconciliation_timeout_ms=1_500,
                reconciliation_interval_ms=50,
            )

            result = await submitter.run(
                item_id=ITEM_ID,
                offer_id=OFFER_ID,
                expected_old_name=OLD_TITLE,
                new_name=NEW_TITLE,
                company_id="3510821",
            )

            assert result.after.title == NEW_TITLE
            assert [path for path, _ in state["writes"]].count(
                "/api/v1/item/update"
            ) == 1
            assert [path for path, _ in state["writes"]].count(
                "/api/draft_storage/complete"
            ) == 1
            verification = evidence[0]["verification"]
            assert verification["attempt_count"] > 1
            assert verification["terminal_reason"] == "verified"
            assert verification["acknowledgements"] == {
                "update_ack": True,
                "complete_ack": True,
            }
            assert await page.evaluate("window.submitClicks") == 1
            assert await page.evaluate("window.categoryInteractions") == 0
            assert len(context.pages) == 1
        await browser.close()
```

- [ ] **Step 4: Run the Playwright integration file**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest -q `
  tests/integration/test_real_diagnostic_page.py
```

Expected: all tests PASS, including the delayed update and the existing non-persisting one-click case.

- [ ] **Step 5: Commit the integration coverage**

```powershell
git add tests/integration/test_real_diagnostic_page.py
git commit -m "test: cover delayed remote title persistence"
```

### Task 4: Complete regression and safety verification

**Files:**
- Verify: `src/ozon_repair/repair/real_diagnostic.py`
- Verify: `tests/unit/test_real_diagnostic.py`
- Verify: `tests/integration/test_real_diagnostic_page.py`

- [ ] **Step 1: Search for the removed fixed-wait option**

Run:

```powershell
rg -n "result_wait_ms|_result_wait_ms" src tests
```

Expected: no matches.

- [ ] **Step 2: Verify there is still exactly one production submit click**

Run:

```powershell
rg -n "submit_button\.click\(" src/ozon_repair/repair/real_diagnostic.py
```

Expected: exactly one match in `RealTitleSubmitter.run`.

- [ ] **Step 3: Run the complete test suite**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider `
  --basetemp .pytest-conditional-readback-final
```

Expected: all tests PASS; the known environment warning and intentionally skipped test may remain, but there must be no failures.

- [ ] **Step 4: Run lint and compile checks**

Run:

```powershell
.\.venv\Scripts\python.exe -m ruff check src tests
.\.venv\Scripts\python.exe -m compileall -q src tests
git diff --check
```

Expected: Ruff reports `All checks passed!`; compileall is silent with exit code 0; `git diff --check` is silent with exit code 0.

- [ ] **Step 5: Inspect the final diff for scope**

Run:

```powershell
git status --short
git diff --stat HEAD~3..HEAD
git diff HEAD~3..HEAD -- `
  src/ozon_repair/repair/real_diagnostic.py `
  tests/unit/test_real_diagnostic.py `
  tests/integration/test_real_diagnostic_page.py
```

Expected: only the three planned source/test files plus this already-committed plan/spec are in scope. Existing unrelated untracked pytest directories and temporary diagnostic scripts remain untouched.

- [ ] **Step 6: Record the verification result in the implementation handoff**

The handoff must state the exact test count, skipped count, warning count, Ruff result, compile result, current commit IDs, and that no real Ozon request was made. Do not include product titles, credentials, cookies, or raw request data.

Implementation completion is not authorization for a live run. Any real Ozon acceptance must be separately requested with a fresh shop and item-count scope.

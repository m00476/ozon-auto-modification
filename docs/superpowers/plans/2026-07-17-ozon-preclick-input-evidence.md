# Ozon Preclick Input Evidence Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Persist redacted, transactionally consistent evidence showing whether the controlled Ozon title input accepted the approved candidate before any review-submission click.

**Architecture:** Add a focused input-evidence module that hashes observed values and owns the safe `InputStabilityFailed` exception. `RealTitleSubmitter` records clear, typing, and stability samples; successful traces join the final diagnostic evidence, while failed traces travel through the exception into the existing failure transaction without setting `submission_started_at`.

**Tech Stack:** Python 3.12, dataclasses, hashlib, Playwright async API, SQLite, pytest/pytest-asyncio, Ruff.

---

## File map

- Create `src/ozon_repair/repair/input_evidence.py`: value summaries, bounded trace construction, and the dedicated safe exception.
- Create `tests/unit/test_input_evidence.py`: direct proof that evidence is deterministic and contains no raw titles.
- Modify `src/ozon_repair/repair/real_diagnostic.py`: collect the trace around the existing keyboard actions and merge it into successful diagnostic evidence.
- Modify `tests/unit/test_real_diagnostic.py`: stable and unstable controlled-input behavior.
- Modify `tests/integration/test_real_diagnostic_page.py`: browser-level proof of zero category interaction, zero clicks on unstable input, and one click on stable input.
- Modify `src/ozon_repair/repositories/submissions.py`: atomically merge optional safe-failure evidence in `record_failure()`.
- Modify `src/ozon_repair/submissions/service.py`: recognize `InputStabilityFailed` before generic `PageChanged` handling.
- Modify `tests/unit/test_submission_repository.py`: persistence and rollback/security checks.
- Modify `tests/unit/test_submission_service.py`: service-to-repository evidence propagation.

### Task 1: Build the redacted input trace model

**Files:**
- Create: `src/ozon_repair/repair/input_evidence.py`
- Create: `tests/unit/test_input_evidence.py`

- [ ] **Step 1: Write failing summary and exception tests**

Create tests that use distinct original, candidate, empty, and unexpected values. Assert exact length/hash/comparison fields and recursively scan serialized evidence for both raw titles and banned keys.

```python
import hashlib

from ozon_repair.repair.input_evidence import InputStabilityFailed, InputTrace


def test_trace_summarizes_values_without_raw_titles() -> None:
    original = "Original long title"
    candidate = "Пеналы"
    trace = InputTrace(original=original, candidate=candidate)

    trace.add("after_clear", "", sample_index=0, consecutive_matches=0)
    trace.add("after_typing", candidate, sample_index=0, consecutive_matches=1)
    evidence = trace.evidence(
        item_id="5481494754",
        offer_id="CJB2731A3@#839",
        submit_clicked=False,
        failure_reason="edited title did not remain stable before submission",
    )

    assert evidence["samples"][0] == {
        "stage": "after_clear",
        "length": 0,
        "sha256": hashlib.sha256(b"").hexdigest(),
        "equals_original": False,
        "equals_candidate": False,
        "is_empty": True,
        "sample_index": 0,
        "consecutive_matches": 0,
    }
    assert evidence["samples"][1]["equals_candidate"] is True
    serialized = str(evidence)
    assert original not in serialized
    assert candidate not in serialized


def test_input_stability_failure_carries_only_redacted_evidence() -> None:
    evidence = {"submit_clicked": False, "samples": []}
    error = InputStabilityFailed("title unstable", evidence=evidence)

    assert str(error) == "title unstable"
    assert error.evidence == evidence
```

- [ ] **Step 2: Run tests and verify RED**

Run:

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest -q `
  tests/unit/test_input_evidence.py -p no:cacheprovider `
  --basetemp 'D:\ozon_zidongxiugai\.pytest-input-evidence-red'
```

Expected: collection fails because `ozon_repair.repair.input_evidence` does not exist.

- [ ] **Step 3: Implement the minimal focused module**

Implement immutable sample dictionaries generated from `hashlib.sha256(value.encode("utf-8"))`. `InputTrace` may retain original/candidate only in memory for comparisons; `evidence()` must never include them.

```python
"""Redacted evidence for controlled title input before a real submit click."""

import hashlib
from dataclasses import dataclass, field

from ozon_repair.repair.worker import PageChanged


class InputStabilityFailed(PageChanged):
    def __init__(self, message: str, *, evidence: dict[str, object]) -> None:
        super().__init__(message)
        self.evidence = evidence


@dataclass
class InputTrace:
    original: str
    candidate: str
    samples: list[dict[str, object]] = field(default_factory=list)
    required_consecutive_matches: int = 5

    def add(
        self,
        stage: str,
        value: str,
        *,
        sample_index: int,
        consecutive_matches: int,
    ) -> None:
        self.samples.append({
            "stage": stage,
            "length": len(value),
            "sha256": hashlib.sha256(value.encode("utf-8")).hexdigest(),
            "equals_original": value == self.original,
            "equals_candidate": value == self.candidate,
            "is_empty": value == "",
            "sample_index": sample_index,
            "consecutive_matches": consecutive_matches,
        })

    def evidence(
        self,
        *,
        item_id: str,
        offer_id: str,
        submit_clicked: bool,
        failure_reason: str | None,
    ) -> dict[str, object]:
        return {
            "item_id": item_id,
            "offer_id": offer_id,
            "required_consecutive_matches": self.required_consecutive_matches,
            "submit_clicked": submit_clicked,
            "failure_reason": failure_reason,
            "samples": list(self.samples),
        }
```

- [ ] **Step 4: Run focused tests and static checks**

Run the Task 1 pytest command again, then:

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m ruff check `
  src/ozon_repair/repair/input_evidence.py tests/unit/test_input_evidence.py
```

Expected: all tests pass and Ruff prints `All checks passed!`.

- [ ] **Step 5: Commit Task 1**

```powershell
git add src/ozon_repair/repair/input_evidence.py tests/unit/test_input_evidence.py
git commit -m "feat: summarize preclick input evidence"
```

### Task 2: Collect evidence in the one-click diagnostic worker

**Files:**
- Modify: `src/ozon_repair/repair/real_diagnostic.py`
- Modify: `tests/unit/test_real_diagnostic.py`
- Modify: `tests/integration/test_real_diagnostic_page.py`

- [ ] **Step 1: Write failing stable/unstable worker tests**

Extend the fake input so it can return a queued series of values. Add one test where values become candidate for five consecutive samples and one where they revert. Assert:

```python
assert page.name_key_presses == ["Control+A", "Backspace"]
assert "Tab" not in page.name_key_presses
assert page.category_clicks == 0
assert page.submit_clicks == 1
assert result.input_evidence["submit_clicked"] is True
assert result.input_evidence["samples"][-1]["consecutive_matches"] == 5
```

For the unstable path:

```python
with pytest.raises(InputStabilityFailed) as raised:
    await submitter.run(**TARGET)

assert raised.value.evidence["submit_clicked"] is False
assert raised.value.evidence["failure_reason"] == (
    "edited title did not remain stable before submission"
)
assert page.submit_clicks == 0
assert "Tab" not in page.name_key_presses
```

Update the localhost Playwright page with a mode that rewrites the title after keyboard input. Assert the unstable browser case issues zero POSTs and zero submit clicks; retain the existing stable case assertion of one click and zero category interactions.

- [ ] **Step 2: Run worker/browser tests and verify RED**

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest -q `
  tests/unit/test_real_diagnostic.py `
  tests/integration/test_real_diagnostic_page.py `
  -p no:cacheprovider `
  --basetemp 'D:\ozon_zidongxiugai\.pytest-preclick-worker-red'
```

Expected: failures because `RealDiagnosticResult` has no `input_evidence` and unstable input still raises generic `PageChanged` without evidence.

- [ ] **Step 3: Replace the old stability helper with trace-aware logic**

Import `InputStabilityFailed` and `InputTrace`. Add `input_evidence` to `RealDiagnosticResult`. Replace `_wait_for_stable_value()` with a helper that:

1. records `after_clear` immediately after `Backspace`;
2. records `after_typing` immediately after `press_sequentially`;
3. records every stability sample and consecutive-match count;
4. returns redacted evidence after five consecutive matches;
5. raises `InputStabilityFailed` with redacted evidence after 100 samples.

The run flow must remain ordered:

```python
await name_input.click()
await name_input.press("Control+A")
await name_input.press("Backspace")
trace = InputTrace(original=expected_old_name, candidate=new_name)
trace.add("after_clear", await name_input.input_value(), sample_index=0, consecutive_matches=0)
await name_input.press_sequentially(new_name, delay=20)
trace.add("after_typing", await name_input.input_value(), sample_index=0, consecutive_matches=0)
input_evidence = await self._wait_for_stable_value(
    name_input,
    trace=trace,
    item_id=item_id,
    offer_id=offer_id,
)
await self._notify(self._on_submission_started, ...)
await submit_button.click()
input_evidence["submit_clicked"] = True
```

Merge `input_evidence` into `_evidence()` for accepted and uncertain post-click outcomes. Do not invoke `on_diagnostic_observed` for the pre-click failure; persistence belongs to Task 3's failure transaction.

- [ ] **Step 4: Run focused tests twice**

Run the Task 2 pytest command twice with separate basetemp directories ending `-green-a` and `-green-b`.

Expected: both runs pass; stable path click count is 1, unstable path click count is 0, category interaction remains 0.

- [ ] **Step 5: Commit Task 2**

```powershell
git add src/ozon_repair/repair/real_diagnostic.py `
  tests/unit/test_real_diagnostic.py `
  tests/integration/test_real_diagnostic_page.py
git commit -m "feat: observe controlled title stability"
```

### Task 3: Persist safe-failure evidence atomically

**Files:**
- Modify: `src/ozon_repair/repositories/submissions.py`
- Modify: `src/ozon_repair/submissions/service.py`
- Modify: `tests/unit/test_submission_repository.py`
- Modify: `tests/unit/test_submission_service.py`

- [ ] **Step 1: Write failing repository transaction tests**

Add an optional `evidence` argument expectation to `record_failure()`. After a claimed canary fails in preflight, assert the same transaction produces:

```python
repository.record_failure(
    run.id,
    item.task_id,
    uncertain=False,
    error_type="InputStabilityFailed",
    error_message="edited title did not remain stable before submission",
    task_status=TaskStatus.PAGE_CHANGED,
    evidence={"preclick_input": safe_evidence},
)

detail = repository.get(run.id)
failed = detail.items[0]
assert failed.phase is SubmissionPhase.FAILED_SAFE
assert failed.submission_started_at is None
assert failed.evidence["preclick_input"] == safe_evidence
```

Also pass evidence containing `authorization` and assert `ValueError`; then verify the repair task remains `processing` and the submission item remains `processing/preflight`, proving rollback.

- [ ] **Step 2: Write failing service propagation test**

Make a fake worker raise `InputStabilityFailed(..., evidence=safe_evidence)`. Assert the repository spy receives `TaskStatus.PAGE_CHANGED`, `uncertain=False`, and `{"preclick_input": safe_evidence}`. A generic `PageChanged` must still pass no evidence.

- [ ] **Step 3: Run focused tests and verify RED**

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest -q `
  tests/unit/test_submission_repository.py `
  tests/unit/test_submission_service.py `
  -p no:cacheprovider `
  --basetemp 'D:\ozon_zidongxiugai\.pytest-preclick-persistence-red'
```

Expected: failures because `record_failure()` does not accept evidence and the service does not recognize `InputStabilityFailed`.

- [ ] **Step 4: Implement transactional merge and specialized catch**

Add `evidence: dict[str, object] | None = None` to `record_failure()`. Validate it before opening the transaction. Inside the same transaction, select `phase, evidence_json`, merge the supplied top-level evidence keys, and include serialized `evidence_json` in the existing terminal item update. Do not call `record_diagnostic_evidence()` because it only accepts the submitting phase.

In `SubmissionService._submit_item()`, catch `InputStabilityFailed` before the generic safe-error tuple:

```python
except InputStabilityFailed as error:
    self._repository.record_failure(
        run_id,
        item.task_id,
        uncertain=False,
        error_type=type(error).__name__,
        error_message=self._redact(str(error)),
        task_status=TaskStatus.PAGE_CHANGED,
        evidence={"preclick_input": error.evidence},
    )
```

Leave the existing `ConcurrentEdit`, `InvalidTitle`, and generic `PageChanged` branch unchanged.

- [ ] **Step 5: Run repository/service tests and static checks**

Run the Task 3 pytest command again, followed by Ruff on the four touched files.

Expected: all tests pass; sensitive evidence test proves the transaction rolls back.

- [ ] **Step 6: Commit Task 3**

```powershell
git add src/ozon_repair/repositories/submissions.py `
  src/ozon_repair/submissions/service.py `
  tests/unit/test_submission_repository.py `
  tests/unit/test_submission_service.py
git commit -m "feat: persist safe preclick evidence"
```

### Task 4: Complete regression and safety verification

**Files:**
- No production files expected.
- Modify tests only if verification reveals a reproducible missing assertion; use a new RED/GREEN cycle for any production fix.

- [ ] **Step 1: Run the diagnostic boundary tests twice**

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest -q `
  tests/unit/test_input_evidence.py `
  tests/unit/test_real_diagnostic.py `
  tests/unit/test_submission_repository.py `
  tests/unit/test_submission_service.py `
  tests/integration/test_real_diagnostic_page.py `
  -p no:cacheprovider `
  --basetemp 'D:\ozon_zidongxiugai\.pytest-preclick-final-a'

& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest -q `
  tests/unit/test_input_evidence.py `
  tests/unit/test_real_diagnostic.py `
  tests/unit/test_submission_repository.py `
  tests/unit/test_submission_service.py `
  tests/integration/test_real_diagnostic_page.py `
  -p no:cacheprovider `
  --basetemp 'D:\ozon_zidongxiugai\.pytest-preclick-final-b'
```

Expected: both runs pass with no Ozon access.

- [ ] **Step 2: Run the complete local gate**

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest -q `
  -p no:cacheprovider `
  --basetemp 'D:\ozon_zidongxiugai\.pytest-preclick-full'
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m ruff check src tests
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m compileall -q src tests
git diff --check
```

Expected: pytest has zero failures, Ruff prints `All checks passed!`, compileall and diff check exit zero.

- [ ] **Step 3: Verify architecture and runtime remain fail-closed**

Use `git diff` and focused assertions to prove:

- `RepairWorker` still uses `BrowserRequestTransport` and does not import `input_evidence`;
- diagnostic mode still refuses `/confirm-canary`;
- only `RealTitleSubmitter` can create `InputStabilityFailed`;
- failure evidence contains no raw sampled value;
- no server or Chrome process is started by tests;
- no real Ozon request is made.

- [ ] **Step 4: Commit any verification-only test additions**

If Step 3 required new tests, commit only those tests:

```powershell
git add tests
git commit -m "test: lock preclick diagnostic boundary"
```

If no files changed, do not create an empty commit.

## Real-run hold point

This plan ends after local verification. It does not authorize database rearm, Chrome startup, input on the real Ozon page, or a new canary. A future real run requires a fresh database backup, read-only remote comparison, explicit rearm using `rearm_verified_safe_canary()`, and a new single-run authorization.

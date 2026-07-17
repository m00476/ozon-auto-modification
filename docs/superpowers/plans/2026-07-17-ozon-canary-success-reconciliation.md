# Ozon Canary Success Reconciliation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the brittle moderation-text gate with four strong submission proofs and atomically reconcile the already verified run 16 without starting the remaining 63 items.

**Architecture:** Add one pure acceptance module that understands both live `ContractEvent` objects and persisted redacted event dictionaries. `RealTitleSubmitter` uses it before returning `ACCEPTED`; `SubmissionRepository` reuses the same logic when validating and reconciling an existing uncertain canary. The runtime reconciliation is a separate, one-time repository call after all local tests pass.

**Tech Stack:** Python 3.12, dataclasses, SQLite transactions, Playwright event summaries, pytest, Ruff.

---

## File map

- Create `src/ozon_repair/repair/diagnostic_acceptance.py`: pure interpretation of redacted item-update and draft-complete events.
- Create `tests/unit/test_diagnostic_acceptance.py`: exhaustive acknowledgement-shape tests.
- Modify `src/ozon_repair/repair/real_diagnostic.py`: replace the moderation-text success gate with the pure acknowledgement result.
- Modify `tests/unit/test_real_diagnostic.py`: lock run-16-shaped accepted and missing-ack uncertain behavior.
- Modify `src/ozon_repair/repositories/submissions.py`: add strict atomic `reconcile_verified_canary_success()`.
- Modify `tests/unit/test_submission_repository.py`: build an uncertain run with real-shaped redacted evidence and verify success/rejection transactions.
- Runtime-only modification: `data/live-pilot-2026-07-15-03/repair.sqlite3`, through the repository method after a fresh backup.

### Task 1: Pure contract acknowledgement classifier

**Files:**
- Create: `src/ozon_repair/repair/diagnostic_acceptance.py`
- Create: `tests/unit/test_diagnostic_acceptance.py`

- [ ] **Step 1: Write the failing acknowledgement tests**

Create helpers that return persisted-event dictionaries, then cover the accepted run 16 shape and the fail-closed variants:

```python
from copy import deepcopy

import pytest

from ozon_repair.repair.diagnostic_acceptance import contract_acknowledgements


ITEM_ID = "5481494754"


def event(
    sequence: int,
    kind: str,
    path: str,
    *,
    status: int | None = None,
    item_ids: list[str] | None = None,
    title_paths: list[str] | None = None,
    payload_kind: str | None = "object",
    payload_keys: list[str] | None = None,
) -> dict[str, object]:
    return {
        "sequence": sequence,
        "kind": kind,
        "method": "POST",
        "path": path,
        "status": status,
        "safe_headers": {},
        "payload_kind": payload_kind,
        "payload_keys": payload_keys or [],
        "title_paths": title_paths or [],
        "item_ids": item_ids or [],
    }


def accepted_events() -> list[dict[str, object]]:
    return [
        event(1, "request", "/api/v1/item/update", item_ids=[ITEM_ID], title_paths=["name"]),
        event(2, "request", "/api/draft_storage/complete"),
        event(3, "response", "/api/v1/item/update", status=200, item_ids=[ITEM_ID]),
        event(4, "response", "/api/draft_storage/complete", status=200),
    ]


def test_run16_contract_has_both_acknowledgements() -> None:
    result = contract_acknowledgements(accepted_events(), item_id=ITEM_ID)
    assert result.update_ack is True
    assert result.complete_ack is True
    assert result.accepted is True


@pytest.mark.parametrize(
    ("mutation", "expected"),
    [
        (lambda events: events.pop(2), (False, True)),
        (lambda events: events[2].update(status=500), (False, True)),
        (lambda events: events[2].update(item_ids=["other"]), (False, True)),
        (lambda events: events[0].update(title_paths=[]), (False, True)),
        (lambda events: events[3].update(payload_keys=["unexpected"]), (True, False)),
        (lambda events: events[3].update(status=500), (True, False)),
    ],
)
def test_missing_or_invalid_proof_fails_closed(mutation, expected) -> None:  # type: ignore[no-untyped-def]
    events = deepcopy(accepted_events())
    mutation(events)
    result = contract_acknowledgements(events, item_id=ITEM_ID)
    assert (result.update_ack, result.complete_ack) == expected
    assert result.accepted is False


def test_duplicate_or_failed_request_is_not_an_acknowledgement() -> None:
    duplicate = accepted_events()
    duplicate.insert(1, deepcopy(duplicate[0]))
    duplicate[1]["sequence"] = 2
    assert contract_acknowledgements(duplicate, item_id=ITEM_ID).update_ack is False

    failed = accepted_events()
    failed.append(event(5, "request_failed", "/api/draft_storage/complete"))
    assert contract_acknowledgements(failed, item_id=ITEM_ID).complete_ack is False


def test_response_before_request_is_not_an_acknowledgement() -> None:
    events = accepted_events()
    events[0]["sequence"], events[2]["sequence"] = 3, 1
    assert contract_acknowledgements(events, item_id=ITEM_ID).update_ack is False
```

- [ ] **Step 2: Run the tests and verify RED**

Run:

```powershell
& '.\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_diagnostic_acceptance.py -p no:cacheprovider --basetemp .pytest-ack-red
```

Expected: collection fails because `ozon_repair.repair.diagnostic_acceptance` does not exist.

- [ ] **Step 3: Implement the minimal pure classifier**

Create `diagnostic_acceptance.py` with one immutable result and normalization for both object and dictionary events:

```python
"""Fail-closed interpretation of redacted Ozon submission events."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from ozon_repair.repair.contract_observer import ContractEvent


UPDATE_PATH = "/api/v1/item/update"
COMPLETE_PATH = "/api/draft_storage/complete"


@dataclass(frozen=True)
class ContractAcknowledgements:
    update_ack: bool
    complete_ack: bool

    @property
    def accepted(self) -> bool:
        return self.update_ack and self.complete_ack


EventValue = ContractEvent | Mapping[str, object]


def _value(event: EventValue, name: str) -> object:
    return event.get(name) if isinstance(event, Mapping) else getattr(event, name)


def _matches(event: EventValue, *, kind: str, path: str) -> bool:
    return (
        _value(event, "kind") == kind
        and _value(event, "method") == "POST"
        and _value(event, "path") == path
    )


def _events(values: tuple[EventValue, ...], *, kind: str, path: str) -> list[EventValue]:
    return [value for value in values if _matches(value, kind=kind, path=path)]


def _sequence(event: EventValue) -> int:
    value = _value(event, "sequence")
    return int(value) if isinstance(value, int) else -1


def _strings(event: EventValue, name: str) -> set[str]:
    value = _value(event, name)
    if not isinstance(value, (list, tuple)):
        return set()
    return {str(item) for item in value}


def contract_acknowledgements(
    events: Iterable[EventValue], *, item_id: str
) -> ContractAcknowledgements:
    values = tuple(events)
    update_requests = _events(values, kind="request", path=UPDATE_PATH)
    update_responses = _events(values, kind="response", path=UPDATE_PATH)
    update_failed = _events(values, kind="request_failed", path=UPDATE_PATH)
    complete_requests = _events(values, kind="request", path=COMPLETE_PATH)
    complete_responses = _events(values, kind="response", path=COMPLETE_PATH)
    complete_failed = _events(values, kind="request_failed", path=COMPLETE_PATH)

    update_ack = False
    if len(update_requests) == len(update_responses) == 1 and not update_failed:
        request, response = update_requests[0], update_responses[0]
        update_ack = (
            _sequence(request) < _sequence(response)
            and item_id in _strings(request, "item_ids")
            and "name" in _strings(request, "title_paths")
            and isinstance(_value(response, "status"), int)
            and 200 <= int(_value(response, "status")) < 300
            and item_id in _strings(response, "item_ids")
        )

    complete_ack = False
    if len(complete_requests) == len(complete_responses) == 1 and not complete_failed:
        request, response = complete_requests[0], complete_responses[0]
        complete_ack = (
            _sequence(request) < _sequence(response)
            and isinstance(_value(response, "status"), int)
            and 200 <= int(_value(response, "status")) < 300
            and _value(response, "payload_kind") == "object"
            and not _strings(response, "payload_keys")
        )

    return ContractAcknowledgements(update_ack, complete_ack)
```

- [ ] **Step 4: Verify GREEN and lint**

Run:

```powershell
& '.\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_diagnostic_acceptance.py -p no:cacheprovider --basetemp .pytest-ack-green
& '.\.venv\Scripts\python.exe' -m ruff check src/ozon_repair/repair/diagnostic_acceptance.py tests/unit/test_diagnostic_acceptance.py
```

Expected: all new tests pass and Ruff prints `All checks passed!`.

- [ ] **Step 5: Commit Task 1**

```powershell
git add src/ozon_repair/repair/diagnostic_acceptance.py tests/unit/test_diagnostic_acceptance.py
git commit -m "feat: classify diagnostic submission acknowledgements"
```

### Task 2: Use strong acknowledgements in the live diagnostic

**Files:**
- Modify: `src/ozon_repair/repair/real_diagnostic.py:296-331`
- Modify: `tests/unit/test_real_diagnostic.py`

- [ ] **Step 1: Make the fake observer emit an accepted contract**

Update the existing `Observer` test double so its context populates `ContractSample.events` with four `ContractEvent` objects matching Task 1. Provide a constructor flag `accepted_contract: bool = True`; when false, leave the sample empty. The accepted event fields must match the dictionaries in Task 1 exactly.

- [ ] **Step 2: Write two failing behavior tests**

Add:

```python
@pytest.mark.asyncio
async def test_strong_acks_accept_when_moderation_text_is_not_explicit() -> None:
    observed: list[dict[str, object]] = []
    submitter = RealTitleSubmitter(
        page=Page(),
        verify_company=verify_company,
        snapshot_reader=SnapshotReader(
            snapshot(),
            snapshot(title="Пеналы", moderation="before_submission"),
        ),
        observer_factory=Observer,
        on_diagnostic_observed=observed.append,
    )

    result = await submitter.run(**TARGET)

    assert result.after.title == "Пеналы"
    assert observed[0]["outcome"] == "accepted"
    assert observed[0]["verification"]["acknowledgements"] == {
        "update_ack": True,
        "complete_ack": True,
    }


@pytest.mark.asyncio
async def test_missing_contract_ack_is_uncertain_even_with_candidate_title() -> None:
    observed: list[dict[str, object]] = []
    submitter = RealTitleSubmitter(
        page=Page(),
        verify_company=verify_company,
        snapshot_reader=SnapshotReader(
            snapshot(),
            snapshot(title="Пеналы", moderation="under_review"),
        ),
        observer_factory=lambda page: Observer(page, accepted_contract=False),
        on_diagnostic_observed=observed.append,
    )

    with pytest.raises(RealSubmissionOutcomeUnknown, match="acknowledgements"):
        await submitter.run(**TARGET)

    assert observed[0]["outcome"] == "uncertain"
```

- [ ] **Step 3: Run the two tests and verify RED**

```powershell
& '.\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_real_diagnostic.py -k "strong_acks or missing_contract_ack" -p no:cacheprovider --basetemp .pytest-diagnostic-ack-red
```

Expected: the first test raises `RealSubmissionOutcomeUnknown` for moderation; the second incorrectly succeeds.

- [ ] **Step 4: Replace only the moderation gate**

Import `asdict` is already present. Add the Task 1 classifier import, then replace lines 319–324 with:

```python
        acknowledgements = contract_acknowledgements(contract.events, item_id=item_id)
        evidence["verification"]["acknowledgements"] = asdict(acknowledgements)
        if not acknowledgements.accepted:
            await self._raise_uncertain(
                "required submission acknowledgements were not observed",
                evidence=evidence,
                cause=click_error,
            )
```

Do not remove `moderation` from `ProductSnapshot`, do not change input stability, click count, title equality, or protected-field comparison.

- [ ] **Step 5: Verify focused and existing diagnostic tests**

```powershell
& '.\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_real_diagnostic.py tests/integration/test_real_diagnostic_page.py -p no:cacheprovider --basetemp .pytest-diagnostic-ack-green
& '.\.venv\Scripts\python.exe' -m ruff check src/ozon_repair/repair/real_diagnostic.py tests/unit/test_real_diagnostic.py
```

Expected: all focused tests pass; click-count and unstable-input tests remain green.

- [ ] **Step 6: Commit Task 2**

```powershell
git add src/ozon_repair/repair/real_diagnostic.py tests/unit/test_real_diagnostic.py
git commit -m "fix: accept strongly acknowledged title submissions"
```

### Task 3: Atomic reconciliation of a verified uncertain canary

**Files:**
- Modify: `src/ozon_repair/repositories/submissions.py`
- Modify: `tests/unit/test_submission_repository.py`

- [ ] **Step 1: Add a run-16-shaped test helper**

In the repository test file, create `_uncertain_verified_canary()` that creates a run, claims its canary, records submission start, records diagnostic evidence with:

- click count 1;
- the seven stable-input samples from run 16;
- before and after snapshots differing only in title;
- the four accepted contract events from Task 1;

then calls `record_failure(..., uncertain=True, error_type="RealSubmissionOutcomeUnknown", error_message="remote moderation state is not explicit")`. Return the database, repository, run, and canary item.

- [ ] **Step 2: Write the successful reconciliation test**

```python
def test_reconcile_verified_canary_success_is_atomic_and_pauses(tmp_path) -> None:  # type: ignore[no-untyped-def]
    database, repository, run, item = _uncertain_verified_canary(tmp_path)

    reconciled = repository.reconcile_verified_canary_success(
        run_id=run.id,
        task_id=item.task_id,
        item_id=item.item_id,
        offer_id=item.offer_id,
        observed_remote_title=item.proposed_name,
        confirmed_by="马允杰",
        title_error_absent=True,
        remote_status_note="准备出售/库存不足",
    )

    assert reconciled.state is SubmissionState.AWAITING_CANARY_CONFIRMATION
    assert reconciled.stop_requested is False
    assert reconciled.confirmed_by is None
    detail = repository.get(run.id)
    assert detail.items[0].state is SubmissionItemState.SUBMITTED
    assert detail.items[0].phase is SubmissionPhase.SUBMITTED
    assert detail.items[0].update_ack is True
    assert detail.items[0].draft_ack is True
    assert detail.items[0].evidence["manual_success_reconciliation"]["confirmed_by"] == "马允杰"
    assert all(other.state is SubmissionItemState.PENDING for other in detail.items[1:])
    with closing(database.factory()) as connection:  # type: ignore[operator]
        tasks = connection.execute(
            "SELECT id,status,attempts,submitted_at FROM repair_tasks ORDER BY id"
        ).fetchall()
    assert tuple(tasks[0][1:3]) == (TaskStatus.SUBMITTED, 1)
    assert tasks[0][3] is not None
    assert all(tuple(row[1:3]) == (TaskStatus.READY, 0) and row[3] is None for row in tasks[1:])
```

- [ ] **Step 3: Write fail-closed parameter tests**

Use a fresh helper instance per case and mutate exactly one fact before calling the method. Cover:

```python
@pytest.mark.parametrize(
    "case",
    [
        "remote_title_mismatch",
        "title_error_still_present",
        "missing_update_ack",
        "missing_complete_ack",
        "protected_field_drift",
        "unstable_input",
        "second_item_started",
        "wrong_item_state",
    ],
)
def test_reconcile_verified_canary_rejects_incomplete_proof(tmp_path, case) -> None:  # type: ignore[no-untyped-def]
    database, repository, run, item = _uncertain_verified_canary(tmp_path)
    _mutate_reconciliation_case(database, run.id, item.task_id, case)
    with pytest.raises(SubmissionConflict):
        repository.reconcile_verified_canary_success(
            run_id=run.id,
            task_id=item.task_id,
            item_id=item.item_id,
            offer_id=item.offer_id,
            observed_remote_title=(
                "different" if case == "remote_title_mismatch" else item.proposed_name
            ),
            confirmed_by="马允杰",
            title_error_absent=case != "title_error_still_present",
            remote_status_note="准备出售/库存不足",
        )
    assert repository.get(run.id).run.state is SubmissionState.STOPPED_UNCERTAIN
```

The mutation helper may update test fixture rows directly because it constructs invalid fixtures; production reconciliation must never issue caller-directed state updates.

- [ ] **Step 4: Run repository tests and verify RED**

```powershell
& '.\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_submission_repository.py -k "reconcile_verified" -p no:cacheprovider --basetemp .pytest-reconcile-red
```

Expected: tests fail because `reconcile_verified_canary_success` does not exist.

- [ ] **Step 5: Implement the strict transaction**

Add the Task 1 classifier import. Implement the exact public signature from Step 2. The method must:

1. normalize reviewer and status note and reject empty/oversized values;
2. `BEGIN IMMEDIATE`;
3. select the run, canary item, and repair task in one joined query;
4. compare every database state from design section 5.1;
5. prove all non-canary run items are pending with no timestamps;
6. parse and validate `evidence_json`;
7. check the final stability sample, before/after title, changed fields, protected fields, and Task 1 acknowledgements;
8. merge this exact evidence shape:

```python
evidence["manual_success_reconciliation"] = {
    "confirmed_by": reviewer,
    "confirmed_at": now,
    "remote_title": observed_remote_title,
    "title_error_absent": True,
    "remote_status_note": status_note,
    "outcome": "verified_success",
}
```

9. call existing `_validate_evidence()`;
10. perform compare-and-set updates for exactly one run item, one task, and one run;
11. require all three row counts to equal 1, commit, and return `_load_run()`;
12. rollback on every exception.

Use the existing enum values `SUBMITTED`, `SubmissionPhase.SUBMITTED`, `TaskStatus.SUBMITTED`, and `AWAITING_CANARY_CONFIRMATION`. Keep `confirmed_by` and `canary_confirmed_at` null because batch confirmation is a later user action.

- [ ] **Step 6: Verify GREEN, rollback behavior, and lint**

```powershell
& '.\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_submission_repository.py -k "reconcile_verified" -p no:cacheprovider --basetemp .pytest-reconcile-green
& '.\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_submission_repository.py tests/unit/test_submission_service.py -p no:cacheprovider --basetemp .pytest-reconcile-boundary
& '.\.venv\Scripts\python.exe' -m ruff check src/ozon_repair/repositories/submissions.py tests/unit/test_submission_repository.py
```

Expected: all focused tests pass and Ruff reports no errors.

- [ ] **Step 7: Commit Task 3**

```powershell
git add src/ozon_repair/repositories/submissions.py tests/unit/test_submission_repository.py
git commit -m "feat: reconcile verified uncertain canary"
```

### Task 4: Full verification and one-time run 16 reconciliation

**Files:**
- Runtime only: `data/live-pilot-2026-07-15-03/repair.sqlite3`

- [ ] **Step 1: Run the focused boundary twice**

```powershell
& '.\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_diagnostic_acceptance.py tests/unit/test_real_diagnostic.py tests/unit/test_submission_repository.py tests/unit/test_submission_service.py tests/integration/test_real_diagnostic_page.py -p no:cacheprovider --basetemp .pytest-reconcile-final-a
& '.\.venv\Scripts\python.exe' -m pytest -q tests/unit/test_diagnostic_acceptance.py tests/unit/test_real_diagnostic.py tests/unit/test_submission_repository.py tests/unit/test_submission_service.py tests/integration/test_real_diagnostic_page.py -p no:cacheprovider --basetemp .pytest-reconcile-final-b
```

Expected: both runs pass with identical test counts.

- [ ] **Step 2: Run the complete local gate**

```powershell
& '.\.venv\Scripts\python.exe' -m pytest -q -p no:cacheprovider --basetemp .pytest-reconcile-full
& '.\.venv\Scripts\python.exe' -m ruff check src tests
& '.\.venv\Scripts\python.exe' -m compileall -q src tests
git diff --check
```

Expected: all tests pass; Ruff says `All checks passed!`; compileall and diff check exit zero.

- [ ] **Step 3: Create and verify a fresh database backup**

Require no server on port 8765, no account-1 managed Chrome, and a missing or zero-length WAL. Copy the database to `repair.before-run16-reconciliation-<timestamp>.bak`, then verify byte length and SHA-256 match.

- [ ] **Step 4: Read-only audit run 16 immediately before mutation**

Prove run 16 and task 1 still have the exact states and evidence in design sections 1 and 5. Prove the other 63 run items are pending/unstarted, other 63 tasks are ready/attempts 0/unsubmitted, and there is no other active shop run.

- [ ] **Step 5: Call the repository method once**

Use a one-time Python command that imports `create_connection_factory` and `SubmissionRepository`, then calls:

```python
repository.reconcile_verified_canary_success(
    run_id=16,
    task_id=1,
    item_id="5481494754",
    offer_id="CJB2731A3@#839",
    observed_remote_title="\u041f\u0435\u043d\u0430\u043b\u044b",
    confirmed_by="\u9a6c\u5141\u6770",
    title_error_absent=True,
    remote_status_note="\u51c6\u5907\u51fa\u552e/\u5e93\u5b58\u4e0d\u8db3",
)
```

Do not call an HTTP endpoint and do not start Chrome.

- [ ] **Step 6: Final read-only audit**

Require:

- run 16 is `awaiting_canary_confirmation`, `stop_requested=0`, `confirmed_by IS NULL`;
- item 1 is `submitted/submitted`, both ack columns are 1;
- task 1 is `submitted`, attempts 1, submitted_at non-null;
- the manual reconciliation evidence is present and contains no secrets;
- the other 63 tasks and run items are unchanged;
- no submission service, Chrome, or Ozon request was started.

- [ ] **Step 7: Stop and report**

Do not call `/confirm-canary`. Report the code commits, test counts, backup path, run 16 state, and remaining task counts. Ask for a separate explicit decision before any batch continuation.

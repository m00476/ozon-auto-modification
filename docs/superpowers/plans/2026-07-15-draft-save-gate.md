# Ozon Draft Save Gate Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Wait for Ozon to persist the edited title draft before clicking the final review-submission button.

**Architecture:** Extend `RepairWorker` with one pre-click response gate for `/api/draft_storage/update`. The worker registers the listener before typing, verifies the exact candidate both before and after the successful draft acknowledgement, and only then arms the existing final acknowledgement listeners and clicks submit.

**Tech Stack:** Python 3.12, Playwright, pytest, Ruff

---

### Task 1: Add the draft-save gate with TDD

**Files:**
- Modify: `src/ozon_repair/repair/worker.py`
- Modify: `tests/conftest.py`
- Modify: `tests/unit/test_repair_worker.py`
- Modify: `tests/integration/test_repair_page.py`

- [ ] **Step 1: Extend the fake page and write failing tests**

Track response-listener registration and event order in `FakeEditPage`. Make keyboard input emit a successful `/api/draft_storage/update` response by default. Add tests proving the draft listener is registered before keyboard input, final submit occurs only after the draft acknowledgement, failed draft acknowledgement produces `DraftSaveFailed`, and a title rewritten after draft save produces `InvalidTitle`; both failures must leave `submit_clicks == 0`.

```python
@pytest.mark.asyncio
async def test_worker_waits_for_draft_save_before_submit(worker_deps) -> None:
    result = await RepairWorker(**worker_deps).submit_validated_fixture()
    assert result is SubmissionResult.ACCEPTED
    assert worker_deps.page.event_order == [
        "draft_listener", "title_input", "draft_ack", "final_listeners", "submit"
    ]

@pytest.mark.asyncio
async def test_worker_refuses_failed_draft_save(worker_deps) -> None:
    worker_deps.page.draft_update_ok = False
    with pytest.raises(DraftSaveFailed):
        await RepairWorker(**worker_deps).submit_validated_fixture()
    assert worker_deps.page.submit_clicks == 0
```

- [ ] **Step 2: Run focused tests and verify RED**

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp .pytest-draft-red tests\unit\test_repair_worker.py
```

Expected: failures because `DraftSaveFailed` and the pre-click draft listener do not exist.

- [ ] **Step 3: Implement the minimal worker gate**

Add `DraftSaveFailed(PageChanged)` and an exact draft response predicate. Register a 45-second draft response listener before `_replace_name`, await it after exact input verification, require `response.ok`, and re-read the input value before arming the final listeners.

```python
async with self._page.expect_response(
    self._is_draft_update_response, timeout=45_000
) as draft_event:
    if not await self._replace_name(name_input, new_name):
        await self._replace_name(name_input, current_name)
        raise InvalidTitle("title input did not retain the exact candidate")
draft_response = await draft_event.value
if not draft_response.ok:
    await self._replace_name(name_input, current_name)
    raise DraftSaveFailed("Ozon draft update was not accepted")
if await name_input.input_value() != new_name:
    await self._replace_name(name_input, current_name)
    raise InvalidTitle("title changed after Ozon draft save")
```

- [ ] **Step 4: Update the local integration fixture**

Make the local edit page issue `/api/draft_storage/update` from the input `change` event before the test button can issue final update/complete requests. Record the draft payload and assert it contains the candidate title.

- [ ] **Step 5: Run focused tests and verify GREEN**

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp .pytest-draft-green tests\unit\test_repair_worker.py tests\integration\test_repair_page.py tests\unit\test_submission_service.py
```

Expected: all focused tests pass; draft failures remain definite pre-click failures.

- [ ] **Step 6: Commit Task 1**

```powershell
git add src\ozon_repair\repair\worker.py tests\conftest.py tests\unit\test_repair_worker.py tests\integration\test_repair_page.py
git commit -m "fix: wait for Ozon draft save before submit"
```

### Task 2: Verify and resume the one-item pilot

**Files:**
- Runtime data only: `D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03\repair.sqlite3`

- [ ] **Step 1: Run full local verification**

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp .pytest-draft-full
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m ruff check src tests
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m compileall -q src tests
git diff --check
```

- [ ] **Step 2: Preserve run 2 and requeue only the confirmed unmodified canary**

After backing up the v4 database, require run 2 to be `stopped_uncertain`, task 1 to be `submission_failed` with no `submitted_at`, and the browser performance evidence to contain no `/api/v1/item/update`. Restore task 1 to `ready`, attempts 0, and clear its current error; do not alter runs 1 or 2.

- [ ] **Step 3: Restart the service with the new worker**

Close the current account-1 Chrome and service, restart from the feature worktree with `--enable-submission`, and verify version 4, two preserved terminal runs, 64 ready tasks, and zero foreign-key errors.

- [ ] **Step 4: Execute exactly one new canary request**

Issue one CSRF-protected `POST /api/submission-runs/canary`. Do not retry automatically. Success requires run 3 state `awaiting_canary_confirmation`, item 1 state `submitted`, `update_ack=1`, `draft_ack=1`, 63 pending run items, and 63 remaining ready tasks.

- [ ] **Step 5: Stop for manual Ozon verification**

Report the item link, offer ID, old and new titles, and all database acknowledgements. Do not call `confirm-canary` until the user explicitly confirms the Ozon page.

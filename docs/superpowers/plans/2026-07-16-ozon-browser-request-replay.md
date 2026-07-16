# Ozon Browser-Context Request Replay Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the production title-write path with fail-closed capture-and-replay of Ozon's real page-generated requests while preserving the dedicated Chrome login session and one-canary approval gate.

**Architecture:** Keep `SubmissionService`, `SubmissionRepository`, and `RepairWorker` as the existing orchestration boundary. Add a focused request-contract module and a browser-context transport: the page may generate request templates while Playwright blocks every write, then the transport replays verified payloads with same-origin `fetch`; no Cookie or token leaves Chrome. Persist draft and final-submission phases so restart recovery checks remote state before any retry.

**Tech Stack:** Python 3.13, FastAPI, Playwright async API/CDP Chrome session, SQLite, pytest, Ruff.

---

## File structure

- Create `src/ozon_repair/repair/request_contracts.py`: parse serialized `data.values`, locate the unique title field, patch only that field, compare request structures, and validate endpoint relationships.
- Create `src/ozon_repair/repair/browser_requests.py`: capture page-generated write templates while fulfilling them locally, strip forbidden headers, and replay verified requests with browser-owned credentials.
- Modify `src/ozon_repair/repair/worker.py`: retain navigation and semantic preflight checks, but replace UI-originated writes with blocked template capture followed by direct browser-context replay and remote readback.
- Modify `src/ozon_repair/submissions/service.py`: persist the `draft_saved` and `submitting` boundaries through callbacks supplied to the worker.
- Modify `src/ozon_repair/repositories/submissions.py`: atomically store phases and recovery evidence; never claim the next item after an uncertain result.
- Modify `src/ozon_repair/submissions/models.py`: expose durable item phase and timestamps.
- Modify `src/ozon_repair/db.py`: migrate submission items to schema version 5 without losing run history.
- Modify `tests/conftest.py`: replace the old direct-write fake with a route-aware fake that distinguishes blocked template generation from real replay.
- Create `tests/unit/test_request_contracts.py`: contract parsing, unique-title replacement, structure diff, and redaction tests.
- Create `tests/unit/test_browser_requests.py`: endpoint allowlist, blocked capture, header filtering, replay order, and response-contract tests.
- Modify `tests/unit/test_repair_worker.py`: prove all UI-generated writes are blocked and only verified replay reaches the fake server.
- Modify `tests/unit/test_submission_repository.py`, `tests/unit/test_submission_schema.py`, and `tests/unit/test_submission_service.py`: durable phase and restart behavior.
- Modify `tests/integration/test_repair_page.py`: exercise the complete local browser capture/replay/readback sequence.
- Modify `tests/integration/test_submission_fail_closed.py`: prove one canary pauses and the remaining 63-equivalent fixture items receive zero calls.
- Create `docs/runbooks/ozon-browser-request-replay.md`: exact local verification, safe live canary, evidence, rollback, and stop procedures.

## Task 1: Implement strict request-contract parsing

**Files:**
- Create: `src/ozon_repair/repair/request_contracts.py`
- Create: `tests/unit/test_request_contracts.py`

- [ ] **Step 1: Write failing tests for serialized draft values and final payloads**

```python
import json

import pytest

from ozon_repair.repair.request_contracts import (
    ContractMismatch,
    patch_title_request,
)


def test_patches_only_name_inside_serialized_values() -> None:
    payload = {
        "guid": "draft-1",
        "data": {
            "values": json.dumps(
                {"name": "Old", "price": "100", "images": ["one"]},
                ensure_ascii=False,
                separators=(",", ":"),
            )
        },
    }

    patched = patch_title_request(payload, expected="Old", proposed="Пеналы")

    assert json.loads(patched.payload["data"]["values"]) == {
        "name": "Пеналы",
        "price": "100",
        "images": ["one"],
    }
    assert patched.changed_paths == ("data.values.$json.name",)


def test_patches_only_top_level_item_name() -> None:
    payload = {"item_id": "5481494754", "name": "Old", "price": "100"}
    patched = patch_title_request(payload, expected="Old", proposed="Пеналы")
    assert patched.payload == {
        "item_id": "5481494754",
        "name": "Пеналы",
        "price": "100",
    }
    assert patched.changed_paths == ("name",)


@pytest.mark.parametrize(
    "payload",
    [
        {"name": "Different"},
        {"name": "Old", "nested": {"name": "Old"}},
        {"data": {"values": "not-json"}},
    ],
)
def test_rejects_missing_duplicate_or_invalid_title(payload: object) -> None:
    with pytest.raises(ContractMismatch):
        patch_title_request(payload, expected="Old", proposed="Пеналы")
```

- [ ] **Step 2: Run tests and verify the missing module failure**

Run: `..\..\.venv\Scripts\python.exe -m pytest tests/unit/test_request_contracts.py -q`

Expected: collection fails with `ModuleNotFoundError: ozon_repair.repair.request_contracts`.

- [ ] **Step 3: Add immutable contract records and a unique name-only patcher**

```python
"""Fail-closed parsing for Ozon page-generated title requests."""

import copy
import json
from dataclasses import dataclass
from typing import Any


class ContractMismatch(RuntimeError):
    """The captured Ozon request cannot be proven to be a name-only edit."""


@dataclass(frozen=True)
class PatchedRequest:
    payload: dict[str, Any]
    changed_paths: tuple[str, ...]


def patch_title_request(
    payload: object, *, expected: str, proposed: str
) -> PatchedRequest:
    if not isinstance(payload, dict):
        raise ContractMismatch("request payload is not an object")
    matches: list[str] = []

    def patch(value: object, path: str) -> object:
        if isinstance(value, dict):
            result: dict[str, object] = {}
            for key, item in value.items():
                child = f"{path}.{key}" if path else str(key)
                if key == "name" and item == expected:
                    matches.append(child)
                    result[key] = proposed
                else:
                    result[key] = patch(item, child)
            return result
        if isinstance(value, list):
            return [patch(item, f"{path}[{index}]") for index, item in enumerate(value)]
        return copy.deepcopy(value)

    patched = copy.deepcopy(payload)
    serialized = payload.get("data")
    if isinstance(serialized, dict) and "values" in serialized:
        raw = serialized["values"]
        if not isinstance(raw, str):
            raise ContractMismatch("data.values is not serialized JSON")
        try:
            decoded = json.loads(raw)
        except json.JSONDecodeError as error:
            raise ContractMismatch("data.values is invalid JSON") from error
        decoded = patch(decoded, "data.values.$json")
        patched_data = copy.deepcopy(serialized)
        patched_data["values"] = json.dumps(
            decoded, ensure_ascii=False, separators=(",", ":")
        )
        patched["data"] = patched_data
    else:
        patched = patch(payload, "")

    if len(matches) != 1:
        raise ContractMismatch(f"expected one original name, found {len(matches)}")
    assert isinstance(patched, dict)
    return PatchedRequest(patched, tuple(matches))
```

Add this nested-array assertion to the test file; do not use `eval`, JSONPath, substring replacement, or global string replacement:

```python
def test_patches_name_inside_serialized_array() -> None:
    payload = {
        "data": {
            "values": json.dumps(
                {"sections": [{"name": "Old", "price": "100"}]},
                ensure_ascii=False,
            )
        }
    }
    patched = patch_title_request(payload, expected="Old", proposed="Пеналы")
    decoded = json.loads(patched.payload["data"]["values"])
    assert decoded == {"sections": [{"name": "Пеналы", "price": "100"}]}
```

- [ ] **Step 4: Run focused tests**

Run: `..\..\.venv\Scripts\python.exe -m pytest tests/unit/test_request_contracts.py -q`

Expected: all tests pass.

- [ ] **Step 5: Commit the contract parser**

```powershell
git add src/ozon_repair/repair/request_contracts.py tests/unit/test_request_contracts.py
git commit -m "feat: validate Ozon title request contracts"
```

## Task 2: Capture templates without allowing UI writes

**Files:**
- Create: `src/ozon_repair/repair/browser_requests.py`
- Create: `tests/unit/test_browser_requests.py`
- Modify: `tests/conftest.py`

- [ ] **Step 1: Write tests for endpoint allowlisting and local fulfillment**

```python
import pytest

from ozon_repair.repair.browser_requests import (
    BrowserRequestTransport,
    UnexpectedWriteRequest,
)


@pytest.mark.asyncio
async def test_capture_fulfills_page_write_without_network(fake_route_page) -> None:
    transport = BrowserRequestTransport(fake_route_page)
    async with transport.capture_templates(item_id="5481494754") as captured:
        await fake_route_page.emit_post(
            "/api/draft_storage/update",
            {"data": {"values": '{"name":"Пеналы"}'}},
        )
    assert captured.paths == ("/api/draft_storage/update",)
    assert fake_route_page.remote_write_calls == []


@pytest.mark.asyncio
async def test_capture_rejects_unknown_seller_write(fake_route_page) -> None:
    transport = BrowserRequestTransport(fake_route_page)
    with pytest.raises(UnexpectedWriteRequest):
        async with transport.capture_templates(item_id="5481494754"):
            await fake_route_page.emit_post("/api/unknown/write", {"x": 1})
```

- [ ] **Step 2: Run the focused tests and verify failure**

Run: `..\..\.venv\Scripts\python.exe -m pytest tests/unit/test_browser_requests.py -q`

Expected: missing module/classes failure.

- [ ] **Step 3: Implement the route-backed capture boundary**

Create these public records and methods:

```python
@dataclass(frozen=True)
class CapturedBrowserRequest:
    path: str
    method: str
    headers: dict[str, str]
    payload: dict[str, object]


class BrowserRequestTransport:
    ALLOWED_PATHS = (
        "/api/draft_storage/update",
        "/api/v1/item/update",
        "/api/draft_storage/complete",
    )

    def __init__(self, page: Any) -> None:
        self._page = page

    def _safe_headers(self, headers: dict[str, str]) -> dict[str, str]:
        allowed = {"content-type", "x-o3-company-id", "x-o3-language", "x-o3-app-name"}
        return {key.lower(): value for key, value in headers.items() if key.lower() in allowed}
```

`capture_templates()` must install Playwright routes before the UI action, copy only JSON bodies for the three allowlisted paths, and `route.fulfill()` with local acknowledgements (`{}` for draft/complete and `[{'item_id': item_id}]` for item update). It must remove every route in `finally`. Any POST to a seller path outside the allowlist raises `UnexpectedWriteRequest`; no captured body or headers are logged verbatim.

- [ ] **Step 4: Extend the fake page and verify zero remote calls**

Add `route()`, `unroute()`, and `emit_post()` behavior to the route-aware test fake. Track `remote_write_calls`, `fulfilled_paths`, and `removed_routes`. Tests must prove cleanup occurs when the UI action raises.

- [ ] **Step 5: Run the transport and existing worker tests**

Run: `..\..\.venv\Scripts\python.exe -m pytest tests/unit/test_browser_requests.py tests/unit/test_repair_worker.py -q`

Expected: new tests pass; existing worker tests remain green before worker integration.

- [ ] **Step 6: Commit capture-only transport**

```powershell
git add src/ozon_repair/repair/browser_requests.py tests/unit/test_browser_requests.py tests/conftest.py
git commit -m "feat: capture Ozon write templates without sending"
```

## Task 3: Replay verified requests inside the browser session

**Files:**
- Modify: `src/ozon_repair/repair/browser_requests.py`
- Modify: `tests/unit/test_browser_requests.py`

- [ ] **Step 1: Add failing tests for replay order, credentials, and response contracts**

```python
@pytest.mark.asyncio
async def test_replay_uses_exact_order_and_browser_credentials(fake_route_page) -> None:
    transport = BrowserRequestTransport(fake_route_page)
    result = await transport.replay(
        [draft_request, update_request, complete_request],
        expected_item_id="5481494754",
    )
    assert fake_route_page.fetch_calls == [
        "/api/draft_storage/update",
        "/api/v1/item/update",
        "/api/draft_storage/complete",
    ]
    assert all(call["credentials"] == "same-origin" for call in fake_route_page.fetch_options)
    assert result.draft_saved is True
    assert result.update_ack is True
    assert result.complete_ack is True


@pytest.mark.asyncio
async def test_replay_stops_before_complete_when_item_ack_is_wrong(fake_route_page) -> None:
    fake_route_page.fetch_responses["/api/v1/item/update"] = [{"item_id": "other"}]
    with pytest.raises(ResponseContractMismatch):
        await BrowserRequestTransport(fake_route_page).replay(
            [draft_request, update_request, complete_request],
            expected_item_id="5481494754",
        )
    assert "/api/draft_storage/complete" not in fake_route_page.fetch_calls
```

- [ ] **Step 2: Implement same-origin replay with a fixed JavaScript bridge**

```python
async def _fetch(self, request: CapturedBrowserRequest) -> BrowserResponse:
    result = await self._page.evaluate(
        """async ({path, method, headers, payload}) => {
          const response = await fetch(path, {
            method,
            credentials: 'same-origin',
            headers,
            body: JSON.stringify(payload),
          });
          const text = await response.text();
          let body = null;
          try { body = text ? JSON.parse(text) : null; } catch (_) {}
          return {ok: response.ok, status: response.status, body};
        }""",
        {
            "path": request.path,
            "method": request.method,
            "headers": request.headers,
            "payload": request.payload,
        },
    )
    return BrowserResponse.from_mapping(result)
```

Before calling `_fetch`, validate that the current page origin is exactly `https://seller.ozon.ru`, every method is `POST`, paths are in the fixed allowlist, and the captured company header matches the verified shop company. Never accept absolute URLs, redirects, credentials headers, `cookie`, `authorization`, `host`, or `content-length` from captured data.

- [ ] **Step 3: Validate every response before the next request**

Require draft update HTTP 2xx; require item update JSON to contain exactly the expected item id somewhere in its documented response shape; require complete HTTP 2xx with JSON `{}`. A network error after item update begins is `SubmissionOutcomeUnknown`, not a retryable exception.

- [ ] **Step 4: Run focused tests**

Run: `..\..\.venv\Scripts\python.exe -m pytest tests/unit/test_browser_requests.py -q`

Expected: all tests pass, including forbidden-header and wrong-origin cases.

- [ ] **Step 5: Commit browser-context replay**

```powershell
git add src/ozon_repair/repair/browser_requests.py tests/unit/test_browser_requests.py
git commit -m "feat: replay verified Ozon requests in browser session"
```

## Task 4: Refactor `RepairWorker` to capture, replay, and read back

**Files:**
- Modify: `src/ozon_repair/repair/worker.py`
- Modify: `tests/unit/test_repair_worker.py`
- Modify: `tests/conftest.py`

- [ ] **Step 1: Replace UI-success assertions with blocked-capture assertions**

Add tests that assert:

```python
assert worker_deps.page.ui_remote_write_calls == []
assert worker_deps.page.replayed_paths == [
    "/api/draft_storage/update",
    "/api/v1/item/update",
    "/api/draft_storage/complete",
]
assert worker_deps.page.current_name == "Пеналы"
assert worker_deps.page.untouched_fields == original_untouched_fields
```

Add separate tests for duplicate `name` fields, changed `item_id`, wrong company header, failed draft readback, final timeout, and route cleanup. Each failure must prove the next endpoint was not replayed.

- [ ] **Step 2: Inject the transport without changing the worker's public submit parameters**

```python
class RepairWorker:
    def __init__(
        self,
        *,
        page: Any,
        verify_company: CompanyVerifier,
        request_transport_factory: Callable[[Any], BrowserRequestTransport] = BrowserRequestTransport,
        on_draft_saved: Callable[[], None | Awaitable[None]] | None = None,
        on_submission_started: Callable[[], None | Awaitable[None]] | None = None,
        **existing: Any,
    ) -> None:
        ...
```

Keep the existing `submit(item_id, expected_old_name, new_name, company_id)` signature so `SubmissionService` and current callers remain stable.

- [ ] **Step 3: Implement the new worker sequence**

The method must execute this exact order:

1. verify company and navigate;
2. wait for the exact original title;
3. install capture routes;
4. change the UI title only to make Ozon generate a draft template; the route fulfills it locally, so Ozon receives zero writes;
5. patch and structurally validate the captured draft payload;
6. replay only `/api/draft_storage/update` through browser `fetch`;
7. call `on_draft_saved`, reload the edit page, and read back the exact candidate from Ozon;
8. install capture routes again and click the page submission action only to generate item-update and complete templates; both are locally fulfilled;
9. validate item id, company id, draft guid relationship, and title-only diff;
10. call `on_submission_started`, then replay item update and complete in order;
11. reload and verify the candidate remains the server value;
12. return `SubmissionResult.ACCEPTED` only after both acknowledgements and readback.

The old `_replace_masked_name()` and `_replace_controlled_name()` remain only as template-generation fallbacks. They are never allowed to reach Ozon because routes are already installed.

- [ ] **Step 4: Run worker tests**

Run: `..\..\.venv\Scripts\python.exe -m pytest tests/unit/test_repair_worker.py -q`

Expected: all tests pass and every successful case proves three replay calls and zero UI-originated remote writes.

- [ ] **Step 5: Commit the worker refactor**

```powershell
git add src/ozon_repair/repair/worker.py tests/unit/test_repair_worker.py tests/conftest.py
git commit -m "refactor: submit Ozon titles through request replay"
```

## Task 5: Persist draft and final-submission phases

**Files:**
- Modify: `src/ozon_repair/db.py`
- Modify: `src/ozon_repair/submissions/models.py`
- Modify: `src/ozon_repair/repositories/submissions.py`
- Modify: `tests/unit/test_submission_schema.py`
- Modify: `tests/unit/test_submission_repository.py`

- [ ] **Step 1: Write a version-5 migration test**

The test must seed a version-4 run, migrate, and assert these new item columns preserve all existing rows:

```sql
phase TEXT NOT NULL DEFAULT 'pending' CHECK(phase IN (
  'pending', 'preflight', 'draft_saved', 'submitting', 'submitted',
  'failed_safe', 'draft_saved_not_submitted', 'manual_review_required'
)),
draft_saved_at TEXT,
submission_started_at TEXT,
evidence_json TEXT NOT NULL DEFAULT '{}'
```

Expected database version: `5`.

- [ ] **Step 2: Implement the migration by table copy**

Follow the existing version-4 migration pattern: disable foreign keys, create `submission_run_items_v5`, copy rows with phase derived from the old state, replace the table, recreate indexes, run `PRAGMA foreign_key_check`, set `user_version=5`, and always re-enable foreign keys.

- [ ] **Step 3: Extend immutable models**

Add `SubmissionPhase`, `phase`, `draft_saved_at`, `submission_started_at`, and parsed read-only evidence to `SubmissionItem`. Update all constructors in tests explicitly; do not hide the migration behind mutable defaults.

- [ ] **Step 4: Add atomic repository transitions**

```python
def record_draft_saved(self, run_id: int, task_id: int, evidence: dict[str, object]) -> None:
    self._transition_phase(
        run_id,
        task_id,
        expected=SubmissionPhase.PREFLIGHT,
        target=SubmissionPhase.DRAFT_SAVED,
        timestamp_column="draft_saved_at",
        evidence=evidence,
    )


def record_submission_started(self, run_id: int, task_id: int, evidence: dict[str, object]) -> None:
    self._transition_phase(
        run_id,
        task_id,
        expected=SubmissionPhase.DRAFT_SAVED,
        target=SubmissionPhase.SUBMITTING,
        timestamp_column="submission_started_at",
        evidence=evidence,
    )
```

`evidence_json` must contain only endpoint names, status codes, item/company ids, changed paths, and SHA-256 digests. Reject keys containing `cookie`, `token`, `authorization`, `csrf`, or `password`.

- [ ] **Step 5: Update recovery tests**

Prove recovery maps interrupted phases as follows:

- `preflight` -> `failed_safe`;
- `draft_saved` -> `draft_saved_not_submitted`;
- `submitting` -> `manual_review_required`;
- no phase is automatically reclaimed or retried.

- [ ] **Step 6: Run schema and repository tests**

Run: `..\..\.venv\Scripts\python.exe -m pytest tests/unit/test_submission_schema.py tests/unit/test_submission_repository.py -q`

Expected: all tests pass and `PRAGMA foreign_key_check` is empty.

- [ ] **Step 7: Commit durable phases**

```powershell
git add src/ozon_repair/db.py src/ozon_repair/submissions/models.py src/ozon_repair/repositories/submissions.py tests/unit/test_submission_schema.py tests/unit/test_submission_repository.py
git commit -m "feat: persist Ozon submission phases"
```

## Task 6: Wire phase callbacks through `SubmissionService`

**Files:**
- Modify: `src/ozon_repair/submissions/service.py`
- Modify: `tests/unit/test_submission_service.py`
- Modify: `tests/integration/test_submission_fail_closed.py`

- [ ] **Step 1: Write failing callback-order tests**

Use a fake worker that calls its injected callbacks. Assert repository events are exactly:

```python
[
    ("claim", 1),
    ("draft_saved", 1),
    ("submission_started", 1),
    ("submitted", 1),
]
```

Add failure cases after each callback and assert the service records definite failure before draft, `draft_saved_not_submitted` after draft, and uncertain/manual review after submission starts.

- [ ] **Step 2: Pass task-scoped callbacks from the service**

Add a small immutable `SubmissionHooks` record and change `WorkerFactory` to accept it:

```python
@dataclass(frozen=True)
class SubmissionHooks:
    draft_saved: Callable[[dict[str, object]], None]
    submission_started: Callable[[dict[str, object]], None]
```

Construct hooks inside `_submit_item()` with the current `run_id` and `task_id`; never let the browser layer access SQLite directly.

- [ ] **Step 3: Keep the canary hard stop**

Update the integration test to create 64 fixture tasks, run one canary, and assert:

```python
assert detail.run.state is SubmissionState.AWAITING_CANARY_CONFIRMATION
assert worker.item_ids == ["item-1"]
assert remaining_ready == 63
assert remaining_attempts == 0
```

Do not invoke `confirm_and_continue()` in the new canary acceptance test.

- [ ] **Step 4: Run service and fail-closed integration tests**

Run: `..\..\.venv\Scripts\python.exe -m pytest tests/unit/test_submission_service.py tests/integration/test_submission_fail_closed.py -q`

Expected: all tests pass; every failure stops before claiming another item.

- [ ] **Step 5: Commit orchestration wiring**

```powershell
git add src/ozon_repair/submissions/service.py tests/unit/test_submission_service.py tests/integration/test_submission_fail_closed.py
git commit -m "feat: checkpoint controlled Ozon submissions"
```

## Task 7: Prove the browser flow against a local server

**Files:**
- Modify: `tests/integration/test_repair_page.py`
- Create: `docs/runbooks/ozon-browser-request-replay.md`

- [ ] **Step 1: Change the local server to separate template attempts from remote writes**

Record `server_writes`, `draft_title`, and endpoint order. The edit page must render `draft_title` after reload. Playwright route fulfillment must not change `server_writes`; only browser-context replay may reach the server.

- [ ] **Step 2: Assert the complete local sequence**

```python
assert state["server_writes"] == [
    "/api/draft_storage/update",
    "/api/v1/item/update",
    "/api/draft_storage/complete",
]
assert state["draft_title"] == "Пеналы"
assert await page.locator("#name").input_value() == "Пеналы"
assert state["unchanged"] == original_unchanged
```

Also test a wrong update acknowledgement and assert complete is never called.

- [ ] **Step 3: Write the operational runbook**

The runbook must contain exact commands for database backup and SHA-256 verification, starting with `--enable-submission`, confirming account/shop/company/item/offer/candidate, executing exactly one canary, querying SQLite phases, manually checking Ozon, stopping Chrome/service, and restoring only a pre-submit draft. It must state that the remaining 63 tasks require a new explicit approval.

- [ ] **Step 4: Run local browser integration**

Run: `..\..\.venv\Scripts\python.exe -m pytest tests/integration/test_repair_page.py -q`

Expected: all tests pass with no external network.

- [ ] **Step 5: Commit integration proof and runbook**

```powershell
git add tests/integration/test_repair_page.py docs/runbooks/ozon-browser-request-replay.md
git commit -m "test: prove browser-context Ozon request replay"
```

## Task 8: Full local verification and pre-live audit

**Files:**
- Modify only files required to fix failures introduced by Tasks 1-7.

- [ ] **Step 1: Run the full test suite**

Run: `..\..\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp .pytest-browser-replay`

Expected: all tests pass; the existing single intentional skip remains documented.

- [ ] **Step 2: Run static checks**

```powershell
..\..\.venv\Scripts\python.exe -m ruff check src tests
..\..\.venv\Scripts\python.exe -m compileall -q src tests
git diff --check
```

Expected: Ruff reports `All checks passed!`; compileall has no output; `git diff --check` has no output.

- [ ] **Step 3: Audit production write sites**

Run: `rg -n "draft_storage/update|api/v1/item/update|draft_storage/complete|fetch\(" src tests`

Expected: production writes are centralized in `browser_requests.py`; `worker.py` only calls the transport; UI template generation is always inside the route-blocking context.

- [ ] **Step 4: Audit safety and data state**

Use the backup database, not the live database, to prove the selected batch has 64 approved tasks, one canary identity, 63 untouched tasks, no active run, and no stored credential-like evidence keys.

- [ ] **Step 5: Confirm the worktree contains only intentional changes**

Run: `git status --short`

Expected: no uncommitted source or test changes. If a check required a fix, return to the task that owns that file, rerun its focused tests, and commit it there before repeating Task 8.

## Task 9: Execute one real canary only after explicit approval

**Files:**
- No source changes expected.
- Runtime data: `D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03`

- [ ] **Step 1: Stop and request explicit live-write approval**

Report the full local verification evidence, the exact canary identity, and the database backup SHA-256. Do not start Chrome in submission mode or send any Ozon write until the user explicitly approves this Task 9 live run.

- [ ] **Step 2: Back up the live database**

Copy `repair.sqlite3` to a timestamped `repair.before-browser-replay-canary-*.sqlite3`, then compare file length and SHA-256. Abort if either check fails.

- [ ] **Step 3: Verify fixed canary identity**

Require account 1, shop 1/Ozon-839, `company_id=3510821`, item `5481494754`, offer `CJB2731A3@#839`, reviewer `马允杰`, and candidate `Пеналы`. Require 63 other tasks to remain `ready`, attempts 0, and `submitted_at IS NULL`.

- [ ] **Step 4: Execute one canary**

Start the local service with `--enable-submission`, attach the fixed Chrome profile, verify login and company, and invoke only the canary endpoint once. Do not call `confirm-canary`.

- [ ] **Step 5: Verify and stop**

Require the canary run to stop at `awaiting_canary_confirmation`, confirm remote title `Пеналы`, inspect request evidence and phase timestamps, verify the other 63 tasks are untouched, then stop the service and Chrome.

- [ ] **Step 6: Hand off for human confirmation**

Ask the user to reopen the Ozon item and confirm title, other fields, and review state. Even after confirmation, do not begin the remaining 63 items without a separate explicit approval.

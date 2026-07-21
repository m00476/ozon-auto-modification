# Blocked Seller Request Diagnostic Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Persist and display only the safe HTTP method and normalized path of the first Seller request blocked during read-only error-contract discovery.

**Architecture:** Add one immutable diagnostic value object shared by the browser guard and repository validation boundary. Carry its nullable fields through the existing discovery failure transition, SQLite run row, GET projection, and local control page while preserving the generic error message and fail-closed network behavior. No endpoint is allowlisted or replayed by this change.

**Tech Stack:** Python 3.12, dataclasses, asyncio, Playwright routing, SQLite migrations, FastAPI, vanilla JavaScript, pytest, Ruff

---

## File map

- Modify `src/ozon_repair/error_contract/models.py`: define and validate the immutable safe diagnostic value.
- Modify `src/ozon_repair/error_contract/guard.py`: attach structured metadata to `WriteRequestBlocked` after aborting the request.
- Modify `src/ozon_repair/error_contract/__init__.py`: export the diagnostic model with the existing public API.
- Modify `src/ozon_repair/db.py`: add the forward-only SQLite v9 migration.
- Modify `src/ozon_repair/repositories/error_contracts.py`: revalidate, atomically persist, and project nullable fields.
- Modify `src/ozon_repair/error_contract/service.py`: forward fields without parsing exception text.
- Modify `src/ozon_repair/web/static/app.js`: conditionally render one plain-text diagnostic metric.
- Modify only the focused tests named below; do not create a general network log.

### Task 1: Safe diagnostic model and structured guard exception

**Files:**
- Modify: `src/ozon_repair/error_contract/models.py`
- Modify: `src/ozon_repair/error_contract/guard.py`
- Modify: `src/ozon_repair/error_contract/__init__.py`
- Test: `tests/unit/test_domain_models.py`
- Test: `tests/unit/test_read_only_discovery_guard.py`
- Test: `tests/integration/test_read_only_discovery_guard_playwright.py`

- [ ] **Step 1: Write the failing domain tests**

Add these cases to `test_domain_models.py`:

```python
import pytest

from ozon_repair.error_contract.models import blocked_request_diagnostic


def test_blocked_request_diagnostic_accepts_safe_normalized_metadata() -> None:
    diagnostic = blocked_request_diagnostic("post", "/api/example")
    assert diagnostic is not None
    assert (diagnostic.method, diagnostic.path) == ("POST", "/api/example")


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/example"),
        ("POST", "api/example"),
        ("POST", "//seller.ozon.ru/api/example"),
        ("POST", "/api/example?token=secret"),
        ("POST", "/api/example#fragment"),
        ("POST", "/api\\example"),
        ("POST", "/https://seller.ozon.ru/api/example"),
        ("POST", "/api/%3Ftoken"),
        ("POST", "/user@example/api"),
        ("POST", "/api/example\nsecret"),
        ("POST", "/" + "x" * 512),
    ],
)
def test_blocked_request_diagnostic_rejects_unsafe_metadata(
    method: object, path: object
) -> None:
    assert blocked_request_diagnostic(method, path) is None
```

The maximum accepted path length is 512; the last case is 513.

- [ ] **Step 2: Run the domain tests and verify RED**

Run:

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest -q tests/unit/test_domain_models.py
```

Expected: collection fails because `blocked_request_diagnostic` does not exist.

- [ ] **Step 3: Implement the value object and validator**

Add this focused surface to `models.py`:

```python
_BLOCKED_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_MAX_BLOCKED_PATH_LENGTH = 512


@dataclass(frozen=True)
class BlockedRequestDiagnostic:
    method: str
    path: str


def blocked_request_diagnostic(
    method: object, path: object
) -> BlockedRequestDiagnostic | None:
    if not isinstance(method, str) or not isinstance(path, str):
        return None
    safe_method = method.upper()
    if safe_method not in _BLOCKED_METHODS:
        return None
    if not path.startswith("/") or path.startswith("//"):
        return None
    if len(path) > _MAX_BLOCKED_PATH_LENGTH:
        return None
    if any(
        character.isspace() or ord(character) < 32 or ord(character) == 127
        for character in path
    ):
        return None
    if any(marker in path for marker in ("?", "#", "\\", "//", "%", ":", "@")):
        return None
    return BlockedRequestDiagnostic(method=safe_method, path=path)
```

Export both names from `error_contract/__init__.py`. Do not modify existing evidence models.

- [ ] **Step 4: Run the domain tests and verify GREEN**

Run the Step 2 command. Expected: all tests pass.

- [ ] **Step 5: Write failing guard tests for structured evidence**

Change path-text assertions to attribute assertions and add this query-removal case:

```python
with pytest.raises(WriteRequestBlocked) as caught:
    async with ReadOnlyDiscoveryGuard().protect(page):
        route = await page.emit(
            "POST",
            "https://seller.ozon.ru/api/example?token=secret#fragment",
        )
        assert route.aborted_with == "blockedbyclient"

assert caught.value.diagnostic is not None
assert caught.value.diagnostic.method == "POST"
assert caught.value.diagnostic.path == "/api/example"
assert "secret" not in str(caught.value)
```

Assert `diagnostic is None` for ambiguous path, redirect response, setup failure, and guard internal failure. Retain all existing abort/continue/fetch assertions.

- [ ] **Step 6: Run guard tests and verify RED**

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest -q tests/unit/test_read_only_discovery_guard.py tests/integration/test_read_only_discovery_guard_playwright.py
```

Expected: failures because the exception has no structured diagnostic.

- [ ] **Step 7: Implement the structured exception and guard wiring**

In `guard.py`, use:

```python
class WriteRequestBlocked(RuntimeError):
    """An unapproved Seller request was blocked before network send."""

    def __init__(self, *, method: object = None, path: object = None) -> None:
        self.diagnostic = blocked_request_diagnostic(method, path)
        super().__init__("seller request was blocked")
```

Construct `WriteRequestBlocked(method=method, path=normalized_path)` only for an explicit unapproved normalized route. Construct `WriteRequestBlocked()` for ambiguity, redirects, and guard failures. Do not change `_READ_ONLY_POST_PATHS`, abort ordering, redirect handling, service-worker bypass, or cleanup.

- [ ] **Step 8: Run all Task 1 tests and verify GREEN**

Run the Step 2 and Step 6 commands. Expected: all selected tests pass without external access.

- [ ] **Step 9: Commit Task 1**

```powershell
git add src/ozon_repair/error_contract/models.py src/ozon_repair/error_contract/guard.py src/ozon_repair/error_contract/__init__.py tests/unit/test_domain_models.py tests/unit/test_read_only_discovery_guard.py tests/integration/test_read_only_discovery_guard_playwright.py
git commit -m "feat: structure blocked request diagnostics"
```

### Task 2: SQLite v9 migration and repository persistence

**Files:**
- Modify: `src/ozon_repair/db.py`
- Modify: `src/ozon_repair/repositories/error_contracts.py`
- Test: `tests/unit/test_db.py`
- Test: `tests/unit/test_error_contract_repository.py`
- Test: `tests/unit/test_submission_schema.py`

- [ ] **Step 1: Write failing migration tests**

Require the new columns and version:

```python
assert {"blocked_request_method", "blocked_request_path"} <= run_columns
assert connection.execute("PRAGMA user_version").fetchone()[0] == 9
```

Add a v8-upgrade test by migrating a memory database, inserting a historical failed discovery row, removing the two v9 columns, resetting the version, and migrating again:

```python
connection = sqlite3.connect(":memory:")
migrate(connection)
connection.execute(
    "INSERT INTO accounts(id, account_code, email_hint, user_data_dir, status, created_at) "
    "VALUES (1, 'a', 'm', 'p', 'authenticated', 'now')"
)
connection.execute(
    "INSERT INTO shops(id, account_id, company_id, display_name) "
    "VALUES (1, 1, 'c', 's')"
)
connection.execute(
    "INSERT INTO error_contract_discovery_runs "
    "(id, account_id, shop_id, state, stage, requested_samples, started_at, "
    "completed_at, error_type, error_message) "
    "VALUES (1, 1, 1, 'failed', 'finished', 30, 'start', 'end', "
    "'write_request_blocked', 'seller write request was blocked')"
)
connection.execute(
    "ALTER TABLE error_contract_discovery_runs DROP COLUMN blocked_request_method"
)
connection.execute(
    "ALTER TABLE error_contract_discovery_runs DROP COLUMN blocked_request_path"
)
connection.execute("PRAGMA user_version=8")
connection.commit()

migrate(connection)
row = connection.execute(
    "SELECT blocked_request_method, blocked_request_path "
    "FROM error_contract_discovery_runs WHERE id=1"
).fetchone()
assert tuple(row) == (None, None)
```

Update the submission-schema fixture's expected schema version to 9.

- [ ] **Step 2: Run migration tests and verify RED**

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest -q tests/unit/test_db.py tests/unit/test_submission_schema.py
```

Expected: missing columns and version 8 assertions fail.

- [ ] **Step 3: Implement the forward-only v9 migration**

Add after the v8 block:

```python
if version < 9:
    try:
        connection.execute("BEGIN")
        connection.execute(
            "ALTER TABLE error_contract_discovery_runs "
            "ADD COLUMN blocked_request_method TEXT"
        )
        connection.execute(
            "ALTER TABLE error_contract_discovery_runs "
            "ADD COLUMN blocked_request_path TEXT"
        )
        connection.execute("PRAGMA user_version=9")
        connection.commit()
    except Exception:
        connection.rollback()
        raise
```

Do not backfill or rebuild unrelated tables.

- [ ] **Step 4: Run migration tests and verify GREEN**

Run the Step 2 command. Expected: all selected tests pass.

- [ ] **Step 5: Write failing repository tests**

Add the safe case:

```python
run_id = repo.start(ScanTarget(1, 1), 30)
repo.fail(
    run_id,
    "write_request_blocked",
    "seller write request was blocked",
    blocked_request_method="post",
    blocked_request_path="/api/example",
)
run = repo.get(run_id)["run"]
assert run["blocked_request_method"] == "POST"
assert run["blocked_request_path"] == "/api/example"
```

Parameterize the unsafe pairs from Task 1 and assert both persisted fields are `None` while the terminal failure still persists. Extend successful-run expectations with both fields `None`.

- [ ] **Step 6: Run repository tests and verify RED**

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest -q tests/unit/test_error_contract_repository.py
```

Expected: `fail()` rejects new keyword arguments or the GET row lacks new keys.

- [ ] **Step 7: Implement atomic persistence and projection**

Extend `fail()` as follows:

```python
def fail(
    self,
    run_id: int,
    error_type: str,
    error_message: str,
    *,
    blocked_request_method: object = None,
    blocked_request_path: object = None,
) -> None:
    diagnostic = blocked_request_diagnostic(
        blocked_request_method, blocked_request_path
    )
```

Write the normalized values, or two nulls, in the same failure `UPDATE`. Add both columns to `get()`'s SELECT. Do not parse error text and do not populate diagnostics in `recover_interrupted()`.

- [ ] **Step 8: Run all Task 2 tests and verify GREEN**

Run the Step 2 and Step 6 commands. Expected: migration and repository tests pass.

- [ ] **Step 9: Commit Task 2**

```powershell
git add src/ozon_repair/db.py src/ozon_repair/repositories/error_contracts.py tests/unit/test_db.py tests/unit/test_error_contract_repository.py tests/unit/test_submission_schema.py
git commit -m "feat: persist blocked request diagnostics"
```

### Task 3: Service forwarding and GET evidence

**Files:**
- Modify: `src/ozon_repair/error_contract/service.py`
- Test: `tests/unit/test_error_contract_discovery_service.py`
- Test: `tests/integration/test_error_contract_discovery_isolation.py`

- [ ] **Step 1: Write failing service tests**

Update the fake repository to accept and record keyword diagnostics. Raise:

```python
raise WriteRequestBlocked(method="POST", path="/api/example")
```

Then require:

```python
assert rig.repository.calls[-1] == (
    "fail",
    41,
    "write_request_blocked",
    "seller write request was blocked",
    "POST",
    "/api/example",
)
```

Add ambiguous `WriteRequestBlocked()` and non-guard failure cases that require two final `None` values.

- [ ] **Step 2: Run service tests and verify RED**

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest -q tests/unit/test_error_contract_discovery_service.py
```

Expected: call-shape assertions fail because metadata is not forwarded.

- [ ] **Step 3: Implement minimal forwarding**

Extend the protocol and `_record_failure()` with matching keyword-only fields. At the primary exception boundary use:

```python
diagnostic = error.diagnostic if isinstance(error, WriteRequestBlocked) else None
self._record_failure(
    run_id,
    self._safe_error_type(error),
    self._safe_message(error),
    blocked_request_method=diagnostic.method if diagnostic else None,
    blocked_request_path=diagnostic.path if diagnostic else None,
)
```

Keep the generic message exactly `seller write request was blocked`. All other failure paths pass null diagnostics.

- [ ] **Step 4: Run service tests and verify GREEN**

Run the Step 2 command. Expected: all service tests pass.

- [ ] **Step 5: Extend the isolated integration test**

Make the fake page emit `POST https://seller.ozon.ru/api/example?token=secret`. Assert the database and GET JSON contain `POST` plus `/api/example`; assert `token`, `secret`, and the complete URL are absent from `response.text`. Retain `page.sent == []`, unchanged business snapshots, zero samples, and unchanged generic errors.

- [ ] **Step 6: Run isolation tests and verify GREEN**

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest -q tests/integration/test_error_contract_discovery_isolation.py
```

Expected: all isolation tests pass without external network access.

- [ ] **Step 7: Commit Task 3**

```powershell
git add src/ozon_repair/error_contract/service.py tests/unit/test_error_contract_discovery_service.py tests/integration/test_error_contract_discovery_isolation.py
git commit -m "feat: expose safe blocked request evidence"
```

### Task 4: Conditional plain-text control-page display

**Files:**
- Modify: `src/ozon_repair/web/static/app.js`
- Test: `tests/integration/test_error_contract_discovery_ui.py`

- [ ] **Step 1: Write failing UI tests**

For a failed-run fixture containing the two safe fields, assert:

```python
expect(page.locator("#error-contract-summary")).to_contain_text("被阻断请求")
expect(page.locator("#error-contract-summary")).to_contain_text(
    "POST /api/example"
)
assert page.locator("#error-contract-summary a").count() == 0
```

For a fixture with both fields null, assert the label is absent. Retain the existing `window.contractInjected` and `innerHTML` safety checks.

- [ ] **Step 2: Run UI tests and verify RED**

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest -q tests/integration/test_error_contract_discovery_ui.py
```

Expected: the new label and value are absent.

- [ ] **Step 3: Implement conditional `textContent` rendering**

Build a conditional row before the existing metric loop:

```javascript
const blockedRequest=(typeof run.blocked_request_method==='string'
  &&typeof run.blocked_request_path==='string')
  ?run.blocked_request_method+' '+run.blocked_request_path
  :null;
const metricRows=[
  ['请求方法',run.contract_method],
  ['请求路径',run.contract_path],
  ['错误字段路径',run.response_field_path],
];
if(blockedRequest!==null){
  metricRows.push(['被阻断请求',blockedRequest]);
}
metricRows.push(
  ['观察响应',run.observed_response_count],
  ['候选证据',run.candidate_count],
  ['有效样本',String(run.valid_sample_count??0)+'/30'],
  ['完全匹配',run.matched_count],
  ['不匹配',run.mismatch_count],
  ['页面缺失',run.missing_count],
);
```

Feed `metricRows` into the existing DOM loop. Keep `description.textContent`; do not add links, HTML parsing, or endpoints.

- [ ] **Step 4: Run UI tests and verify GREEN**

Run the Step 2 command. Expected: all UI and injection tests pass.

- [ ] **Step 5: Commit Task 4**

```powershell
git add src/ozon_repair/web/static/app.js tests/integration/test_error_contract_discovery_ui.py
git commit -m "feat: show blocked request diagnostic"
```

### Task 5: Security regression and completion evidence

**Files:**
- Modify only a previously listed file if a verified test exposes a scoped defect.
- Verify the entire repository.

- [ ] **Step 1: Run the complete focused suite**

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest -q tests/unit/test_domain_models.py tests/unit/test_read_only_discovery_guard.py tests/integration/test_read_only_discovery_guard_playwright.py tests/unit/test_db.py tests/unit/test_submission_schema.py tests/unit/test_error_contract_repository.py tests/unit/test_error_contract_discovery_service.py tests/integration/test_error_contract_discovery_isolation.py tests/integration/test_error_contract_discovery_ui.py
```

Expected: all selected tests pass; only the already-known Starlette warning may remain.

- [ ] **Step 2: Run the full regression suite**

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest -q
```

Expected: the 905-pass, 1-skip baseline increases only by new tests, with no new failure or warning.

- [ ] **Step 3: Run static and diff verification**

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m ruff check src tests
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m compileall -q src tests
git diff --check
git status --short
```

Expected: Ruff reports `All checks passed!`; compileall and diff-check report no errors. Preserve the pre-existing `.pytest-worktree-baseline/` and `.pytest-worktree-baseline-full/` directories.

- [ ] **Step 4: Audit the final safety boundary**

```powershell
git diff ddd182d...HEAD -- src tests
```

Confirm `_READ_ONLY_POST_PATHS` is unchanged; no Chrome/Ozon/replay/submission call was added; no full URL, query, body, header, cookie, response, or credential field was added; the generic message is unchanged; invalid metadata becomes null; and GET/UI expose only method plus normalized path.

- [ ] **Step 5: Commit only a verified correction**

If verification exposes a defect, first add a failing regression test, make the smallest correction, rerun all checks, then commit only affected files:

```powershell
git add tests/unit/test_error_contract_discovery_service.py src/ozon_repair/error_contract/service.py
git commit -m "fix: preserve blocked diagnostic safety"
```

If no defect exists, do not create an empty commit; report exact command results.

## Operational boundary

This plan authorizes offline code and local fixture testing only. It does not authorize launching Chrome, connecting to Ozon, retrying discovery, changing the read-only allowlist, or submitting a product. Any future Ozon-839 discovery requires separate explicit authorization after offline verification is reviewed.

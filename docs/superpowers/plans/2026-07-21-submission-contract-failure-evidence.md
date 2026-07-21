# Submission Contract Failure Evidence Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Preserve fixed, redacted reasons for pre-replay Ozon submission contract failures in the existing task evidence without changing submission behavior.

**Architecture:** Add one shared payload-structure summarizer and one evidence-carrying base exception in the repair layer. Existing browser/request contract exceptions populate that safe evidence at the failure source, the worker preserves it while wrapping, and the submission service persists it through the existing repository evidence field.

**Tech Stack:** Python 3.12, asyncio, Playwright request routing, SQLite repository, pytest, Ruff

---

### Task 1: Shared payload structure evidence

**Files:**
- Create: `src/ozon_repair/repair/contract_evidence.py`
- Modify: `src/ozon_repair/repair/contract_observer.py`
- Create: `tests/unit/test_contract_evidence.py`
- Test: `tests/unit/test_contract_observer.py`

- [ ] **Step 1: Write failing tests for value-free structural evidence**

Add tests that call the wished-for `summarize_payload_structure()` API with nested objects, arrays, a serialized `data.values` object, title fields, and banned credential-like keys. Assert the returned mapping contains only `payload_kind`, sorted `payload_keys`, sorted `title_paths`, and a 64-character lowercase `structure_sha256`. Assert that JSON serialization of the evidence contains none of the supplied title, item ID, token, header value, or query value.

```python
summary = summarize_payload_structure(
    {
        "data": {"values": json.dumps({"name": "Secret title", "item_id": "55"})},
        "access_token": "secret-token",
    }
)
evidence = summary.to_evidence()
assert evidence["payload_kind"] == "object"
assert "data.values.$json.name" in evidence["title_paths"]
assert len(evidence["structure_sha256"]) == 64
serialized = json.dumps(evidence)
assert "Secret title" not in serialized
assert "secret-token" not in serialized
assert "55" not in serialized
```

- [ ] **Step 2: Run the new test and verify RED**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_contract_evidence.py
```

Expected: collection fails because `ozon_repair.repair.contract_evidence` does not exist.

- [ ] **Step 3: Implement the minimal shared summarizer**

Create an immutable `PayloadStructureSummary` with `kind`, `keys`, `title_paths`, and `structure_sha256`. Recursively skip keys whose case-folded names contain `cookie`, `authorization`, `token`, `csrf`, or `password`; decode only the special serialized `data.values` field; represent scalar values only by fixed type labels; canonicalize with sorted JSON; hash only that canonical structure.

Expose:

```python
@dataclass(frozen=True)
class PayloadStructureSummary:
    kind: str
    keys: tuple[str, ...]
    title_paths: tuple[str, ...]
    structure_sha256: str

    def to_evidence(self) -> dict[str, object]: ...


def summarize_payload_structure(payload: object) -> PayloadStructureSummary: ...
```

Do not include item IDs, scalar values, headers, URLs, or query parameters.

- [ ] **Step 4: Make `RealContractObserver` reuse the shared rules**

Replace its local banned-key/title/key discovery with `summarize_payload_structure(payload)`. Keep the observer's existing item-ID collection and public evidence unchanged so this task does not change prior diagnostic contracts.

- [ ] **Step 5: Run focused tests and verify GREEN**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_contract_evidence.py tests/unit/test_contract_observer.py
```

Expected: all selected tests pass.

### Task 2: Source-specific contract failure reasons

**Files:**
- Modify: `src/ozon_repair/repair/contract_evidence.py`
- Modify: `src/ozon_repair/repair/browser_requests.py`
- Modify: `src/ozon_repair/repair/request_contracts.py`
- Test: `tests/unit/test_browser_requests.py`
- Test: `tests/unit/test_request_contracts.py`

- [ ] **Step 1: Write failing browser failure evidence tests**

Extend browser request tests to assert:

```python
with pytest.raises(UnexpectedWriteRequest) as captured:
    async with transport.capture_templates(item_id="item-1"):
        await page.emit_post("/api/unknown/tail-write?secret=query", {"name": "Secret"})

assert captured.value.reason_code == "unexpected_write"
assert captured.value.evidence == {
    "reason_code": "unexpected_write",
    "method": "POST",
    "path": "/api/unknown/tail-write",
}
```

Add count mismatch, non-object payload, replay validation, and drain timeout assertions. Every assertion must inspect structured fields, not parse exception text.

- [ ] **Step 2: Write failing title structure evidence tests**

Extend request contract tests so wrong original and duplicate matching titles both raise `ContractMismatch` with `reason_code == "title_structure_mismatch"`, `expected_count == 1`, the correct `observed_count`, safe title paths, and a structure hash. Assert neither expected nor proposed titles appear in serialized evidence.

- [ ] **Step 3: Run focused tests and verify RED**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_browser_requests.py tests/unit/test_request_contracts.py
```

Expected: new assertions fail because the exceptions do not expose `reason_code` or `evidence`.

- [ ] **Step 4: Add the evidence-carrying low-level exception base**

In `contract_evidence.py`, add:

```python
class ContractEvidenceError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        reason_code: str = "contract_mismatch",
        evidence: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.evidence = {"reason_code": reason_code, **dict(evidence or {})}
```

Make `UnexpectedWriteRequest` and `ContractMismatch` inherit from it.

- [ ] **Step 5: Populate fixed evidence at browser failure sources**

Use these mappings without adding raw text parsing:

- unapproved route: `unexpected_write` with normalized `method` and `path`;
- missing/duplicate captured request: `capture_count_mismatch` with `path`, `expected_count`, `observed_count`;
- non-object payload: `payload_not_object` with `method`, `path`, `payload_kind`;
- `_validate_request` failures: `replay_validation_mismatch` with fixed `check`, `method`, `path`;
- drain timeout: `capture_drain_timeout` with integer `in_flight` and `observed_count`.

Never include origin, query, headers, payloads, item IDs, company IDs, or their values in evidence.

- [ ] **Step 6: Populate title structure evidence at parsing failure sources**

For all structural failures in `validate_title_request()` and `patch_title_request()`, combine `summarize_payload_structure(payload).to_evidence()` with fixed counts where known. Use `title_structure_mismatch` for invalid `data.values`, wrong match count, duplicate match count, blank proposal, and payload type errors.

- [ ] **Step 7: Run focused tests and verify GREEN**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_browser_requests.py tests/unit/test_request_contracts.py tests/unit/test_contract_evidence.py tests/unit/test_contract_observer.py
```

Expected: all selected tests pass.

### Task 3: Preserve and persist contract evidence

**Files:**
- Modify: `src/ozon_repair/submissions/errors.py`
- Modify: `src/ozon_repair/repair/worker.py`
- Modify: `src/ozon_repair/submissions/service.py`
- Test: `tests/unit/test_repair_worker.py`
- Test: `tests/unit/test_submission_service.py`
- Test: `tests/unit/test_submission_repository.py`

- [ ] **Step 1: Write failing worker propagation tests**

Update the existing wrong-original, duplicate-title, and tail-write tests to capture `SubmissionContractChanged`. Assert the error retains the generic public message but has distinct evidence:

```python
assert error.value.evidence["reason_code"] == "title_structure_mismatch"
assert error.value.evidence["observed_count"] == 0
```

For the tail write, construct the fake `UnexpectedWriteRequest` with safe structured evidence and assert the wrapped evidence contains only `reason_code`, `method`, and normalized `path`. Keep existing assertions that no replay or checkpoint occurred.

- [ ] **Step 2: Write failing service persistence tests**

Add one legacy canary and one bounded batch test using:

```python
SubmissionContractChanged(
    "contract changed",
    evidence={
        "reason_code": "unexpected_write",
        "method": "POST",
        "path": "/api/unknown/tail-write",
    },
)
```

Assert `failure_evidence` receives `{"contract_failure": error.evidence}`. For bounded mode also assert only task 1 was attempted and the run stopped.

- [ ] **Step 3: Run worker/service tests and verify RED**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_repair_worker.py tests/unit/test_submission_service.py
```

Expected: tests fail because `SubmissionContractChanged` does not accept or expose evidence and the service does not persist it.

- [ ] **Step 4: Add evidence to the wrapper exception**

Implement a minimal constructor in `SubmissionContractChanged`:

```python
def __init__(
    self,
    message: str,
    *,
    evidence: Mapping[str, object] | None = None,
) -> None:
    super().__init__(message)
    self.evidence = dict(evidence or {})
```

- [ ] **Step 5: Preserve evidence in `RepairWorker`**

Keep the existing generic message and exception chaining, adding only:

```python
raise SubmissionContractChanged(
    "captured submission template is invalid",
    evidence=error.evidence,
) from error
```

- [ ] **Step 6: Persist evidence in both orchestration paths**

In legacy `_submit_item()`, add a dedicated `SubmissionContractChanged` branch before the generic exception branch while preserving the existing `uncertain=True` classification. In bounded `_submit_bounded_item()`, split the combined `CompanyMismatch`/`SubmissionContractChanged` catch so only the latter passes:

```python
evidence={"contract_failure": error.evidence}
```

Keep `continue_run=False`, task status, redaction, attempt count, and all other classification behavior unchanged.

- [ ] **Step 7: Verify repository safety and focused GREEN**

Add a repository round-trip assertion for safe `contract_failure` evidence and retain existing rejection tests for forbidden keys/values. Run:

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_repair_worker.py tests/unit/test_submission_service.py tests/unit/test_submission_repository.py
```

Expected: all selected tests pass.

### Task 4: Offline regression gate and commit

**Files:**
- Modify only files listed in Tasks 1-3

- [ ] **Step 1: Run the complete focused repair/submission suite**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_contract_evidence.py tests/unit/test_contract_observer.py tests/unit/test_browser_requests.py tests/unit/test_request_contracts.py tests/unit/test_repair_worker.py tests/unit/test_submission_service.py tests/unit/test_submission_repository.py tests/integration/test_repair_page.py
```

Expected: all selected tests pass with no new warning.

- [ ] **Step 2: Run static checks**

Run:

```powershell
.\.venv\Scripts\python.exe -m ruff check src tests
.\.venv\Scripts\python.exe -m compileall -q src tests
git diff --check
```

Expected: Ruff passes, compileall produces no output, and `git diff --check` produces no output.

- [ ] **Step 3: Run the full offline suite**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp .pytest-contract-evidence-final
```

Expected: the full suite passes; no Ozon service, browser, or live network action is started.

- [ ] **Step 4: Review the exact diff and safety invariants**

Confirm the diff contains no allowlist changes, replay sequence changes, retry changes, raw payload persistence, header persistence, secret values, or unrelated cleanup. Confirm pre-existing untracked files remain unstaged.

- [ ] **Step 5: Commit the verified implementation**

Stage only the files named in Tasks 1-3 and commit:

```powershell
git commit -m "fix: preserve submission contract failure evidence"
```

Expected: one focused implementation commit following the already committed design and plan documents.

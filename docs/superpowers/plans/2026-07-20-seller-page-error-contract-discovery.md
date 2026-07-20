# Seller Page Error Contract Discovery Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a fail-closed, read-only Ozon-839 discovery path that passively observes Seller page JSON responses, extracts full title-error text containing “名称” or “标题”, and validates 30/30 samples against the visible Seller page without modifying Ozon or feeding production repair data.

**Architecture:** Reuse the existing account/shop repository, persistent `BrowserSessionManager`, login detector, company observer, CSRF protection, and target selectors. Add an isolated `error_contract` package, v7 SQLite tables/repository, orchestration service, API endpoints, and dashboard region. A page-scoped observer captures same-origin JSON responses; a separate route guard blocks known product-write paths before transmission while allowing Seller read-only POST endpoints. The discovery service never depends on scanner output, candidates, reviews, submissions, or official Seller API shadow data.

**Tech Stack:** Python 3.12, FastAPI, Playwright async API, SQLite, Pydantic, vanilla JavaScript, pytest, Ruff.

---

## Fixed Decisions and Acceptance Boundary

- Target is fixed to existing `ScanTarget(account_id=1, shop_id=1)` / Ozon-839 for this phase.
- Requested and maximum valid samples are both 30. If Ozon-839 is exhausted before 30, finish as `insufficient_samples`; never supplement another shop.
- A title-error candidate exists only when the full response error text, after Unicode NFKC and whitespace normalization, contains `名称` or `标题`.
- `validated` requires exactly 30 valid samples, 30 matches, zero mismatch/missing rows, one stable method/path-template/field-path tuple, and zero safety violations.
- One semantic mismatch may be recorded while collection continues, but final state is `rejected`. Login, origin, language, company, target, or write-request violations stop immediately.
- No Cookie, token, Authorization/CSRF header, full request headers, raw response body, or screenshot may be persisted or returned.
- No row may be written to `product_errors`, `repair_tasks`, translations, candidate-review, submission, or Seller API shadow tables.
- Real Ozon acceptance is a separate, explicitly authorized final task. All earlier tasks use fakes/fixtures only.

## Task 1: Define the Pure Evidence Model, Normalizer, and Contract Evaluator

**Files:**

- Create: `src/ozon_repair/error_contract/__init__.py`
- Create: `src/ozon_repair/error_contract/models.py`
- Create: `src/ozon_repair/error_contract/evaluator.py`
- Test: `tests/unit/test_error_contract_evaluator.py`

- [ ] **Step 1: Write failing normalization and evaluation tests**

```python
from ozon_repair.error_contract.evaluator import evaluate_contract
from ozon_repair.error_contract.models import ComparisonResult, DiscoverySample


def sample(order: int, *, text: str = "名称 — 请修改标题", page: str | None = None,
           path: str = "$.items[0].errors[0].text") -> DiscoverySample:
    return DiscoverySample(
        sample_order=order,
        item_id=str(order),
        offer_id=f"offer-{order}",
        response_method="POST",
        response_path="/api/v1/products/list-by-filter",
        response_field_path=path,
        interface_error_text=text,
        page_error_text=text if page is None else page,
        comparison_result=ComparisonResult.MATCHED,
    )


def test_evaluator_validates_only_exactly_thirty_uniform_matches() -> None:
    result = evaluate_contract(tuple(sample(index) for index in range(1, 31)), 30)
    assert result.state == "validated"
    assert result.matched_count == 30
    assert len(result.fingerprint_sha256) == 64


def test_evaluator_rejects_changed_field_path() -> None:
    samples = [sample(index) for index in range(1, 31)]
    samples[-1] = sample(30, path="$.items[0].issues[0].text")
    assert evaluate_contract(tuple(samples), 30).state == "rejected"


def test_normalization_handles_unicode_and_whitespace_but_not_semantics() -> None:
    from ozon_repair.error_contract.models import normalize_error_text
    assert normalize_error_text("  名称\u3000—\n标题  ") == "名称 — 标题"
    assert normalize_error_text("名称错误") != normalize_error_text("标题错误")
```

- [ ] **Step 2: Run the test and confirm the expected import failure**

Run: `.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_error_contract_evaluator.py`

Expected: FAIL with `ModuleNotFoundError: No module named 'ozon_repair.error_contract'`.

- [ ] **Step 3: Implement typed immutable models and deterministic evaluation**

Implement these public types exactly:

```python
class ComparisonResult(StrEnum):
    MATCHED = "matched"
    MISMATCH = "mismatch"
    PAGE_MISSING = "page_missing"
    RESPONSE_MISSING = "response_missing"

@dataclass(frozen=True)
class ResponseCandidate:
    item_id: str
    offer_id: str
    error_text: str
    response_method: str
    response_path: str
    response_field_path: str
    error_code: str | None = None
    attribute_id: str | None = None
    error_field: str | None = None

@dataclass(frozen=True)
class PageErrorEvidence:
    item_id: str
    offer_id: str
    visible_error_texts: tuple[str, ...]

@dataclass(frozen=True)
class DiscoverySample:
    sample_order: int
    item_id: str
    offer_id: str
    response_method: str
    response_path: str
    response_field_path: str
    interface_error_text: str
    page_error_text: str | None
    comparison_result: ComparisonResult
    error_code: str | None = None
    attribute_id: str | None = None
    error_field: str | None = None

@dataclass(frozen=True)
class ContractEvaluation:
    state: Literal["validated", "rejected", "insufficient_samples"]
    valid_sample_count: int
    matched_count: int
    mismatch_count: int
    missing_count: int
    method: str | None
    path: str | None
    field_path: str | None
    fingerprint_sha256: str | None
```

`normalize_error_text()` must use `unicodedata.normalize("NFKC", value)`, `strip()`, and `re.sub(r"\s+", " ", ...)`. `contains_title_keyword()` must inspect only the normalized full text. Add `template_response_path()` to replace only all-numeric URL path segments with `{id}`, and `template_json_path()` to replace array indexes such as `[17]` with `[*]`. Samples retain exact paths for evidence, while contract consistency and fingerprinting use these templates. `evaluate_contract()` must recompute comparison truth from normalized interface/page text instead of trusting a supplied enum, sort a canonical JSON projection with `ensure_ascii=False`, hash it with SHA-256, and refuse `validated` unless every fixed acceptance condition is true.

- [ ] **Step 4: Run focused tests**

Run: `.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_error_contract_evaluator.py`

Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/error_contract tests/unit/test_error_contract_evaluator.py
git commit -m "feat: model Seller error contract evidence"
```

## Task 2: Extract Full Error Text From Unknown Seller JSON Without Guessing a Single Endpoint

**Files:**

- Create: `src/ozon_repair/error_contract/extractor.py`
- Test: `tests/unit/test_title_error_evidence_extractor.py`

- [ ] **Step 1: Add failing fixture-driven extraction tests**

Tests must prove:

1. recursive dict/list walking returns an exact JSON path;
2. item/product id and offer id may be inherited from the nearest enclosing product object;
3. code/attribute/field without full text does not produce a candidate;
4. non-title full text is ignored;
5. duplicate `(item_id, normalized_text)` values collapse deterministically;
6. keys or values resembling secrets are never copied into candidates.

Use synthetic payloads, for example:

```python
payload = {
    "items": [{
        "item_id": "5481494754",
        "offer_id": "CJB2731A3@#839",
        "errors": [{
            "code": "NAME_REQUIRED",
            "field": "name",
            "description": "名称 — 长标题中必须包含标点符号。",
        }],
    }],
    "access_token": "must-not-appear",
}
```

Expected field path: `$.items[0].errors[0].description`.

- [ ] **Step 2: Run and confirm the expected import failure**

Run: `.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_title_error_evidence_extractor.py`

Expected: FAIL because `TitleErrorEvidenceExtractor` does not exist.

- [ ] **Step 3: Implement a bounded recursive extractor**

Public API:

```python
class TitleErrorEvidenceExtractor:
    def extract(
        self,
        payload: object,
        *,
        method: str,
        path: str,
    ) -> tuple[ResponseCandidate, ...]: ...
```

Implementation constraints:

- maximum traversal depth 20 and maximum 50,000 visited nodes;
- only scalar strings with normalized text containing the approved keywords are text candidates;
- require non-empty item/product id and offer id from the same or ancestor product scope;
- support a small explicit set of identifier aliases observed in existing code (`item_id`, `itemId`, `product_id`, `productId`; `offer_id`, `offerId`, `offer_id_display`) and do not invent business error mappings;
- record optional metadata only when it exists in the nearest error object;
- output sorted by `(item_id, response_field_path, normalized_text)`;
- never return arbitrary sibling blobs or raw payloads.

- [ ] **Step 4: Run focused tests and Ruff**

Run: `.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_title_error_evidence_extractor.py`

Run: `.\.venv\Scripts\python.exe -m ruff check src/ozon_repair/error_contract tests/unit/test_title_error_evidence_extractor.py`

Expected: both PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/error_contract/extractor.py tests/unit/test_title_error_evidence_extractor.py
git commit -m "feat: extract full Seller title error evidence"
```

## Task 3: Add the Passive Network Observer and Narrow Write-Request Guard

**Files:**

- Create: `src/ozon_repair/error_contract/observer.py`
- Create: `src/ozon_repair/error_contract/guard.py`
- Test: `tests/unit/test_seller_error_network_observer.py`
- Test: `tests/unit/test_read_only_discovery_guard.py`

- [ ] **Step 1: Add failing observer tests using the event fakes from `test_contract_observer.py`**

Cover: Seller same-origin 2xx JSON accepted; non-Seller origins, HTML/static assets, chat/notification/analytics paths, non-2xx, and invalid JSON ignored; listeners detached and pending response tasks drained on exit; no request headers/body stored.

- [ ] **Step 2: Add failing guard tests using route fakes from `test_browser_requests.py`**

At minimum assert:

```python
@pytest.mark.asyncio
@pytest.mark.parametrize("url", [
    "https://seller.ozon.ru/api/v1/item/update",
    "https://seller.ozon.ru/api/draft_storage/update",
    "https://seller.ozon.ru/api/draft_storage/complete",
    "https://seller.ozon.ru/api/import/v1/items",
    "https://seller.ozon.ru/api/v1/item/attribute-update",
])
async def test_guard_aborts_known_product_writes(url: str) -> None: ...

@pytest.mark.asyncio
async def test_guard_allows_known_read_post() -> None:
    # POST is allowed because list-by-filter is a read operation.
    ... "https://seller.ozon.ru/api/v1/products/list-by-filter" ...
```

- [ ] **Step 3: Run tests and confirm missing classes**

Run: `.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_seller_error_network_observer.py tests/unit/test_read_only_discovery_guard.py`

Expected: FAIL on missing modules/classes.

- [ ] **Step 4: Implement passive observation**

Use the attach/detach/task-drain pattern already proven by `RealContractObserver`, but expose no replay method:

```python
@dataclass
class ObservationBuffer:
    observed_response_count: int = 0
    candidates: list[ResponseCandidate] = field(default_factory=list)

class SellerErrorNetworkObserver:
    @asynccontextmanager
    async def capture(self, page: object) -> AsyncIterator[ObservationBuffer]: ...
```

For each accepted response, parse `urlsplit(response.url)`, pass only the path (never query or headers) and decoded JSON to `TitleErrorEvidenceExtractor`, and append candidates. Define explicit ignored path fragments for `/chat`, `/notification`, `/analytics`, `/metrics`, `/poll`, `/advert` and test every entry.

- [ ] **Step 5: Implement the route guard without blocking all POST requests**

```python
class WriteRequestBlocked(RuntimeError):
    pass

class ReadOnlyDiscoveryGuard:
    @asynccontextmanager
    async def protect(self, page: object) -> AsyncIterator[None]: ...
```

The handler must inspect Seller same-origin path plus method. For a mutating method whose normalized path matches an explicit product-write regex, call `route.abort("blockedbyclient")` before raising/storing `WriteRequestBlocked("write_request_blocked: <path>")`. All other requests call `route.continue_()`. On context exit, unroute and re-raise any stored violation even if the page swallowed the failed request. Never include query parameters or body in the exception.

- [ ] **Step 6: Run focused tests**

Run: `.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_seller_error_network_observer.py tests/unit/test_read_only_discovery_guard.py`

Expected: PASS, including proof that read-only POST is permitted and product writes are aborted.

- [ ] **Step 7: Commit**

```powershell
git add src/ozon_repair/error_contract/observer.py src/ozon_repair/error_contract/guard.py tests/unit/test_seller_error_network_observer.py tests/unit/test_read_only_discovery_guard.py
git commit -m "feat: observe Seller errors behind read-only guard"
```

## Task 4: Implement a Read-Only Page Evidence Reader

**Files:**

- Create: `src/ozon_repair/error_contract/page_reader.py`
- Test: `tests/unit/test_seller_page_evidence_reader.py`

- [ ] **Step 1: Write failing tests against a semantic fake page**

Cover exact product/offer verification, reading one or more texts under “商品中的错误”, missing error UI, mismatched product, navigation outside Seller origin, and timeout. Add a negative interaction assertion proving the reader never calls `fill`, `press`, `select_option`, or clicks text matching `保存|下一步|发送|审核|更正`.

- [ ] **Step 2: Run and confirm missing reader**

Run: `.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_seller_page_evidence_reader.py`

Expected: FAIL on missing `SellerPageEvidenceReader`.

- [ ] **Step 3: Implement only observed semantic navigation/read operations**

Public API:

```python
class PageEvidenceError(RuntimeError):
    pass

class SellerPageEvidenceReader:
    async def read(
        self, page: object, candidate: ResponseCandidate
    ) -> PageErrorEvidence: ...
```

Use the verified detail URL shape `/app/products/{item_id}/edit/general-info`, wait for `seller.ozon.ru`, verify offer text is visible, open only the “商品中的错误” disclosure, and return every visible error text as an ordered tuple. The service performs exact normalized membership comparison: an exact member becomes `matched`; an empty tuple becomes `page_missing`; a non-empty tuple without an exact member becomes `mismatch` and persists the newline-joined visible set only as comparison evidence, never as a replacement match. Keep selectors together as named constants. Do not add fallback clicks outside the approved disclosure. If real DOM semantics differ during the separately authorized acceptance run, stop and update this reader/test from observed evidence; do not add broad selectors.

- [ ] **Step 4: Run focused tests**

Run: `.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_seller_page_evidence_reader.py`

Expected: PASS with the negative interaction assertion.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/error_contract/page_reader.py tests/unit/test_seller_page_evidence_reader.py
git commit -m "feat: read visible Seller error evidence safely"
```

## Task 5: Add v7 Isolated Persistence and Repository Transactions

**Files:**

- Modify: `src/ozon_repair/db.py`
- Create: `src/ozon_repair/repositories/error_contracts.py`
- Modify: `tests/unit/test_db.py`
- Create: `tests/unit/test_error_contract_repository.py`

- [ ] **Step 1: Write failing migration tests**

Assert `PRAGMA user_version=7`, exact run/sample columns and CHECK constraints, foreign keys, and this partial unique index:

```sql
CREATE UNIQUE INDEX error_contract_discovery_active_account_idx
ON error_contract_discovery_runs(account_id)
WHERE state='running';
```

- [ ] **Step 2: Write failing repository transaction tests**

Cover enabled target/ownership validation, one active run per account, ordered sample insertion, atomic finalization, terminal states immutable, failure recording, and `get()` boolean/result conversion. Snapshot row counts for every production table before/after repository operations and assert only the two new tables change.

- [ ] **Step 3: Run and confirm expected failures**

Run: `.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_db.py tests/unit/test_error_contract_repository.py`

Expected: FAIL because v7 tables/repository do not exist.

- [ ] **Step 4: Add the v7 migration**

Append a transactional `if version < 7:` migration. Use the exact states and comparison values from the approved design. Required columns include counts, stable contract tuple, fingerprint, timestamps, safe error fields, sample texts/hashes, optional auxiliary fields, and `contains_title_keyword CHECK (... IN (0,1))`. Do not add raw payload/header/request columns.

- [ ] **Step 5: Implement the repository contract**

```python
class ErrorContractConflict(RuntimeError): ...

class ErrorContractRepository:
    def start(self, target: ScanTarget, requested_samples: int) -> int: ...
    def complete(
        self,
        run_id: int,
        samples: tuple[DiscoverySample, ...],
        evaluation: ContractEvaluation,
        *,
        observed_response_count: int,
        candidate_count: int,
    ) -> None: ...
    def fail(self, run_id: int, error_type: str, error_message: str) -> None: ...
    def get(self, run_id: int) -> dict[str, object]: ...
```

Insert all samples and transition the run in one `BEGIN IMMEDIATE` transaction. Hash interface/page normalized text inside the repository rather than trusting API input. `fail()` must only transition `running -> failed`.

- [ ] **Step 6: Run focused tests**

Run: `.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_db.py tests/unit/test_error_contract_repository.py`

Expected: PASS.

- [ ] **Step 7: Commit**

```powershell
git add src/ozon_repair/db.py src/ozon_repair/repositories/error_contracts.py tests/unit/test_db.py tests/unit/test_error_contract_repository.py
git commit -m "feat: persist isolated Seller contract evidence"
```

## Task 6: Orchestrate Preflight, Observation, Comparison, Deduplication, and Final State

**Files:**

- Create: `src/ozon_repair/error_contract/service.py`
- Test: `tests/unit/test_error_contract_discovery_service.py`

- [ ] **Step 1: Write failing service tests with injected fakes**

Cover:

- target other than account 1/shop 1 rejected before repository/network;
- account/shop disabled or ownership mismatch;
- login not authenticated;
- observed company mismatch;
- page language not `zh-Hans`;
- 30/30 -> `validated`;
- 29 exhausted -> `insufficient_samples`;
- mismatch or contract tuple drift -> `rejected`;
- dedupe key is `(shop_id, item_id, normalized_error_text)`;
- write guard violation -> immediate `failed` with `write_request_blocked`;
- repository failure message is redacted and no production dependency is invoked.

- [ ] **Step 2: Run and confirm missing service**

Run: `.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_error_contract_discovery_service.py`

Expected: FAIL on missing service.

- [ ] **Step 3: Implement protocols and fail-closed service**

```python
class ErrorContractDiscoveryRejected(RuntimeError): ...
class ErrorContractDiscoveryFailed(RuntimeError): ...

class ErrorContractDiscoveryService:
    REQUESTED_SAMPLES = 30
    FIXED_TARGET = ScanTarget(account_id=1, shop_id=1)

    async def discover(self, target: ScanTarget) -> dict[str, object]: ...
    def get(self, run_id: int) -> dict[str, object]: ...
```

Constructor dependencies: account reader, repository, optional sessions, login detector, company observer, network observer, read-only guard, page reader. Follow the existing `LocalScanControlService` order: target/account/shop -> browser session -> login -> origin/language -> company observation -> start run -> protected capture and read. Install observer and guard before navigating to `SELLER_ERROR_PRODUCTS_PAGE`.

The observer buffer must expose a bounded `drain_new_candidates()` operation so the service can process responses after each navigation/pagination action without replaying them. The service uses this finite loop: navigate to the error list, drain candidates, process each unseen candidate, return to the error list, perform the next visible pagination/scroll action, and stop when 30 comparison rows exist or the page proves there is no next action. Cap the loop at 100 page actions and reject repeated pagination cursors/page signatures to prevent an infinite scan. Page actions remain inside both observer and guard contexts.

For each unique response candidate, call the page reader and build `DiscoverySample`. Compare against the complete `visible_error_texts` tuple as specified in Task 4. Stop after 30 valid comparison rows. If traversal exhausts 839, evaluate available rows. Contract evaluation compares `template_response_path(response_path)` and `template_json_path(response_field_path)`, not literal item IDs or array indexes. The service must never import or call candidate, review, submission, official API, or `ProductScanner` classes.

- [ ] **Step 4: Run service tests and import-boundary check**

Run: `.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_error_contract_discovery_service.py`

Run: `rg "candidates|reviews|submissions|seller_api|ProductScanner" src/ozon_repair/error_contract`

Expected: tests PASS; `rg` returns no production-chain imports (documentation strings are acceptable only if manually checked).

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/error_contract/service.py tests/unit/test_error_contract_discovery_service.py
git commit -m "feat: orchestrate read-only Seller contract discovery"
```

## Task 7: Wire Production Lifespan and Add Local API Endpoints

**Files:**

- Modify: `src/ozon_repair/main.py`
- Modify: `tests/integration/test_app_lifespan.py`
- Create: `tests/integration/test_error_contract_discovery_api.py`

- [ ] **Step 1: Write failing API tests**

Add request validation for exactly:

```json
{"account_id": 1, "shop_id": 1, "requested_samples": 30, "confirmed": true}
```

Reject non-fixed target, any sample count other than 30, missing confirmation, and missing/invalid CSRF. Verify POST calls the injected service once and GET `/api/error-contract-discoveries/{run_id}` returns isolated detail. Verify safe exception mapping: rejection/conflict -> 409, started discovery failure -> 502, unknown id -> 404.

- [ ] **Step 2: Extend lifespan test before implementation**

Assert the one `FakeSessions` instance is assigned to login, scan control, submissions when enabled, and the production `ErrorContractDiscoveryService`. Assert `close_all()` remains exactly once.

- [ ] **Step 3: Run and confirm expected failures**

Run: `.\.venv\Scripts\python.exe -m pytest -q tests/integration/test_app_lifespan.py tests/integration/test_error_contract_discovery_api.py`

Expected: FAIL because the dependency and routes do not exist.

- [ ] **Step 4: Add request/dependency/wiring**

```python
class ErrorContractDiscoveryRequest(BaseModel):
    account_id: Literal[1]
    shop_id: Literal[1]
    requested_samples: Literal[30]
    confirmed: Literal[True]
```

Add `error_contract_discovery` to `AppDependencies`, build it with the v7 repository and concrete components, merge overrides exactly as other dependencies do, and assign the shared `BrowserSessionManager` in lifespan. Do not create a second Chrome process/session manager.

- [ ] **Step 5: Add POST/GET routes and exception handlers**

```python
@app.post("/api/error-contract-discoveries")
async def discover_error_contract(payload: ErrorContractDiscoveryRequest):
    return await dependencies.error_contract_discovery.discover(
        ScanTarget(payload.account_id, payload.shop_id)
    )

@app.get("/api/error-contract-discoveries/{run_id}")
async def get_error_contract_discovery(run_id: int = ApiPath(ge=1)):
    return dependencies.error_contract_discovery.get(run_id)
```

Use the existing redactor in all exception responses. Never expose raw response projections.

- [ ] **Step 6: Run integration tests**

Run: `.\.venv\Scripts\python.exe -m pytest -q tests/integration/test_app_lifespan.py tests/integration/test_error_contract_discovery_api.py`

Expected: PASS.

- [ ] **Step 7: Commit**

```powershell
git add src/ozon_repair/main.py tests/integration/test_app_lifespan.py tests/integration/test_error_contract_discovery_api.py
git commit -m "feat: expose Seller contract discovery API"
```

## Task 8: Add the Independent Read-Only Dashboard Region

**Files:**

- Modify: `src/ozon_repair/web/templates/index.html`
- Modify: `src/ozon_repair/web/static/app.js`
- Modify: `src/ozon_repair/web/static/styles.css`
- Create: `tests/integration/test_error_contract_discovery_ui.py`

- [ ] **Step 1: Write failing UI tests**

Using the route-mocking style from `test_seller_api_shadow_ui.py`, prove:

- section title is “页面错误契约发现（只读）”;
- confirmation message says no modification/submission and fixed 30 samples;
- POST body contains selected account/shop plus `requested_samples:30` and `confirmed:true`;
- account/shop change clears stale discovery results;
- status, method/path/field/counts, and sample comparison rows render with `textContent`;
- no discovery region button contains candidate/approve/save/submit/retry wording;
- HTML-looking error text renders literally.

- [ ] **Step 2: Run and confirm missing UI**

Run: `.\.venv\Scripts\python.exe -m pytest -q tests/integration/test_error_contract_discovery_ui.py`

Expected: FAIL because the section and handlers do not exist.

- [ ] **Step 3: Add isolated markup and rendering**

Place the section after official API shadow scanning and before candidate preview. Required IDs:

```html
<button type="button" data-error-contract-discovery="start">开始页面契约发现（只读，30 个）</button>
<p id="error-contract-status" aria-live="polite"></p>
<div id="error-contract-summary" aria-live="polite"></div>
<div id="error-contract-samples" aria-live="polite"></div>
```

Add dedicated `clearErrorContractDiscovery()` and `renderErrorContractDiscovery()` functions. Render only repository GET/POST detail fields. Use `cell()` and `textContent`, never `innerHTML`. Disable only the discovery button during its request.

- [ ] **Step 4: Run UI tests**

Run: `.\.venv\Scripts\python.exe -m pytest -q tests/integration/test_error_contract_discovery_ui.py`

Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/web/templates/index.html src/ozon_repair/web/static/app.js src/ozon_repair/web/static/styles.css tests/integration/test_error_contract_discovery_ui.py
git commit -m "feat: show read-only Seller contract evidence"
```

## Task 9: Prove Isolation, Safety, and Local Regression Coverage

**Files:**

- Create: `tests/integration/test_error_contract_discovery_isolation.py`
- Modify: `docs/operations.md`

- [ ] **Step 1: Write the cross-layer isolation test**

Seed account 1/shop 1 plus representative rows in all old business tables. Execute a fake 30-sample discovery through the FastAPI endpoint. Compare before/after counts and active states for `product_errors`, `repair_tasks`, `translations`, candidate review tables, submission tables, runs, and Seller API shadow tables. Assert only discovery tables changed. Inject a fake write attempt and prove it is aborted before its fake network-send marker changes.

- [ ] **Step 2: Run the new isolation test**

Run: `.\.venv\Scripts\python.exe -m pytest -q tests/integration/test_error_contract_discovery_isolation.py`

Expected before final implementation adjustments: FAIL on any leaked state or unblocked write; after minimal fixes: PASS.

- [ ] **Step 3: Document operations and stop conditions**

Add an “Ozon-839 页面错误契约发现” section to `docs/operations.md`: login prerequisite, fixed target, start button, states, 30/30 rule, insufficient-sample behavior, data retained, forbidden data, write-block emergency stop, and explicit statement that this phase does not modify titles or authorize submissions.

- [ ] **Step 4: Run complete local verification**

```powershell
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp .pytest-error-contract-final
.\.venv\Scripts\python.exe -m ruff check src tests
.\.venv\Scripts\python.exe -m compileall -q src tests
git diff --check
```

Expected: all tests PASS with only the already-known Starlette warning; Ruff/compileall/diff-check have no output or report success.

- [ ] **Step 5: Scan for forbidden persistence and placeholders**

```powershell
rg -n "Cookie|Authorization|access.?token|refresh.?token|csrf|raw_response|request_headers" src/ozon_repair/error_contract src/ozon_repair/repositories/error_contracts.py
rg -n "TODO|TBD|FIXME|placeholder|NotImplemented" src/ozon_repair/error_contract tests docs/operations.md
```

Expected: first command shows only explicit rejection/redaction tests or comments, not persisted fields; second command has no results.

- [ ] **Step 6: Commit**

```powershell
git add tests/integration/test_error_contract_discovery_isolation.py docs/operations.md
git commit -m "test: prove Seller discovery isolation and safety"
```

## Task 10: Separately Authorized Real Ozon-839 Read-Only Acceptance

**Files:**

- Create during execution: `docs/evidence/2026-07-20-error-contract-discovery-839.md`
- Do not commit: SQLite backup, database, browser profile, screenshots, raw responses, credentials, cookies, or tokens.

- [ ] **Step 1: Stop before external interaction and obtain explicit authorization**

Ask for authorization for exactly one real, read-only Ozon-839 run capped at 30 valid samples. Do not infer authorization from approval of this plan.

- [ ] **Step 2: Record a safe pre-run baseline**

Stop the local service, use SQLite backup API for a consistent local backup outside Git, and record only counts/active-state summaries for old business tables. Confirm account 1/shop 1 maps to Ozon-839, dedicated Chrome is authenticated, language is `zh-Hans`, and no submission process is active.

- [ ] **Step 3: Start the local service and execute exactly one discovery**

Use the dashboard button. Do not invoke scan, candidate, review, canary, or submission controls. If a write request is blocked, login/company/origin differs, or the DOM reader cannot prove the observed semantic target, stop immediately; do not retry with broader selectors.

- [ ] **Step 4: Verify acceptance evidence**

Recompute normalized text hashes and the contract fingerprint from persisted discovery rows. Confirm:

- final state is `validated` only for 30/30;
- all 30 full response texts contain an approved keyword;
- method/path-template/field-path tuple is uniform;
- no write request was transmitted;
- old business counts and active states match the baseline exactly.

If fewer than 30, report `insufficient_samples`. If any semantic/tuple mismatch, report `rejected`. Never edit the state manually.

- [ ] **Step 5: Write and commit only the sanitized evidence report**

The report may contain counts, normalized path template, field path, fingerprint, per-sample hashes/comparison results, safety result, and before/after business counts. It must not contain full seller text, offer IDs if commercially sensitive, raw JSON, screenshots, database paths, or secrets.

```powershell
git add docs/evidence/2026-07-20-error-contract-discovery-839.md
git commit -m "docs: record Ozon-839 contract discovery evidence"
```

## Final Review Gate

- [ ] Every approved design section maps to at least one implementation task and test.
- [ ] No new module depends on candidate/review/submission/official-API production services.
- [ ] Read-only Seller POSTs remain allowed; known product writes are aborted before send.
- [ ] `validated` is impossible below 30/30 or with contract drift/safety violation.
- [ ] Account/shop/language/login/company/origin gates all fail closed.
- [ ] Only new discovery tables change during fake and real acceptance.
- [ ] No placeholders, unbounded recursive walk, arbitrary URL/JavaScript/replay input, or secret persistence exists.
- [ ] Full local verification is rerun after the final code change and before claiming completion.

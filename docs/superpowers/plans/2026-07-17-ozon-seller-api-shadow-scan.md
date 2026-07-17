# Ozon Seller API Shadow Scan Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a fail-closed, official Ozon Seller API shadow scan that reads at most 100 `VALIDATION_STATE_FAIL` products for account 1/shop 1 (Ozon-839), persists isolated normalized evidence, and never writes to Ozon or existing business tables.

**Architecture:** A new `seller_api` package owns Credential Manager lookup, a fixed-host/fixed-path HTTP client, response normalization, and scan orchestration. A dedicated SQLite repository persists runs/products/errors in v6 shadow tables, while two FastAPI routes and a clearly labeled dashboard section expose the read-only workflow without touching browser scan, candidate, review, or submission services.

**Tech Stack:** Python 3.12, dataclasses, `httpx.AsyncClient`, SQLite, FastAPI/Pydantic, Windows `keyring`, vanilla JavaScript, pytest/pytest-asyncio, Ruff.

---

## File map

**Create**

- `src/ozon_repair/seller_api/__init__.py` — package exports only.
- `src/ozon_repair/seller_api/models.py` — immutable credentials, normalized products/errors, scan batch, and run-detail records.
- `src/ozon_repair/seller_api/credentials.py` — account-scoped Credential Manager name resolution.
- `src/ozon_repair/seller_api/client.py` — official host/path allowlist, authentication headers, timeout, JSON validation, and one-retry policy.
- `src/ozon_repair/seller_api/scanner.py` — pagination, deduplication, detail lookup, and `errors`/`statuses` normalization.
- `src/ozon_repair/seller_api/snapshot.py` — type-preserving recursive snapshot redaction and canonical SHA-256.
- `src/ozon_repair/seller_api/service.py` — target validation and complete/failed run orchestration.
- `src/ozon_repair/repositories/seller_api_shadow.py` — atomic v6 shadow persistence and query boundary.
- `tests/unit/test_seller_api_credentials.py`
- `tests/unit/test_seller_api_client.py`
- `tests/unit/test_official_product_scanner.py`
- `tests/unit/test_seller_api_snapshot.py`
- `tests/unit/test_seller_api_shadow_repository.py`
- `tests/unit/test_seller_api_shadow_service.py`
- `tests/integration/test_seller_api_shadow_routes.py`
- `tests/integration/test_seller_api_shadow_ui.py`
- `tests/fixtures/seller_api_product_list.json`
- `tests/fixtures/seller_api_product_info.json`
- `docs/runbooks/ozon-seller-api-shadow-scan.md`

**Modify**

- `src/ozon_repair/db.py` — add v6 migration for three isolated shadow tables and the active-account unique index.
- `src/ozon_repair/main.py` — add dependency wiring, request model, safe exception mapping, and POST/GET shadow routes.
- `src/ozon_repair/web/templates/index.html` — add a visibly read-only shadow-scan section.
- `src/ozon_repair/web/static/app.js` — invoke the new route and render normalized results with `textContent`.
- `src/ozon_repair/web/static/styles.css` — add only the small status/summary styles used by the new section.
- `tests/unit/test_db.py` — assert v6 schema, idempotency, indexes, and migration without loss.
- `tests/integration/test_app_lifespan.py` — prove dependency construction and shadow scanning do not launch Chrome.
- `tests/integration/test_dashboard_contract.py` — protect existing control paths and the new read-only labels.

## Task 1: Define safe credential and result models

**Files:**

- Create: `src/ozon_repair/seller_api/__init__.py`
- Create: `src/ozon_repair/seller_api/models.py`
- Create: `src/ozon_repair/seller_api/credentials.py`
- Test: `tests/unit/test_seller_api_credentials.py`

- [ ] **Step 1: Write failing credential tests**

```python
from ozon_repair.security.secrets import MemorySecretStore
from ozon_repair.seller_api.credentials import (
    SellerApiCredentialError,
    SellerApiCredentialResolver,
)


def test_resolver_reads_only_account_scoped_names() -> None:
    store = MemorySecretStore()
    store.set("ozon_seller_client_id_account_7", "company-7")
    store.set("ozon_seller_api_key_account_7", "secret-7")

    credentials = SellerApiCredentialResolver(store).resolve(7)

    assert credentials.client_id == "company-7"
    assert credentials.api_key == "secret-7"
    assert "company-7" not in repr(credentials)
    assert "secret-7" not in repr(credentials)


def test_resolver_fails_when_either_value_is_missing() -> None:
    store = MemorySecretStore()
    store.set("ozon_seller_client_id_account_7", "company-7")

    with pytest.raises(SellerApiCredentialError, match="not configured"):
        SellerApiCredentialResolver(store).resolve(7)
```

- [ ] **Step 2: Run the tests and verify the missing-module failure**

Run: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_seller_api_credentials.py -q`

Expected: FAIL because `ozon_repair.seller_api` does not exist.

- [ ] **Step 3: Add immutable models and the resolver**

Use these public records in `models.py` so later tasks share one vocabulary:

```python
from dataclasses import dataclass, field


@dataclass(frozen=True)
class SellerApiCredentials:
    client_id: str = field(repr=False)
    api_key: str = field(repr=False)


@dataclass(frozen=True)
class ShadowError:
    position: int
    source: str
    code: str | None = None
    field: str | None = None
    attribute_id: str | None = None
    message: str | None = None
    short_description: str | None = None
    status: str | None = None
    status_failed: bool | None = None
    moderate_status: str | None = None
    validation_status: str | None = None
    status_name: str | None = None
    status_description: str | None = None
    status_tooltip: str | None = None


@dataclass(frozen=True)
class ShadowProduct:
    product_id: str
    offer_id: str
    name: str
    sku: str | None
    description_category_id: str | None
    type_id: str | None
    error_source: str
    errors: tuple[ShadowError, ...]


@dataclass(frozen=True)
class OfficialScanBatch:
    products: tuple[ShadowProduct, ...]
    list_item_count: int
    info_item_count: int
    explicit_error_item_count: int
    status_fallback_item_count: int
    total_error_count: int
    has_next_page: bool
    raw_responses: dict[str, object] = field(repr=False)
```

Implement `credentials.py` with fixed key names and no fallback to files or environment variables:

```python
from ozon_repair.security.secrets import SecretStore
from ozon_repair.seller_api.models import SellerApiCredentials


class SellerApiCredentialError(RuntimeError):
    pass


class SellerApiCredentialResolver:
    def __init__(self, store: SecretStore) -> None:
        self._store = store

    def resolve(self, account_id: int) -> SellerApiCredentials:
        if account_id < 1:
            raise SellerApiCredentialError("Seller API account is invalid")
        client_id = self._store.get(f"ozon_seller_client_id_account_{account_id}")
        api_key = self._store.get(f"ozon_seller_api_key_account_{account_id}")
        if not client_id or not api_key:
            raise SellerApiCredentialError("Ozon Seller API credentials are not configured")
        return SellerApiCredentials(client_id.strip(), api_key.strip())
```

- [ ] **Step 4: Run focused tests**

Run: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_seller_api_credentials.py -q`

Expected: PASS.

- [ ] **Step 5: Commit the credential boundary**

```powershell
git add src/ozon_repair/seller_api tests/unit/test_seller_api_credentials.py
git commit -m "feat: add Seller API credential boundary"
```

## Task 2: Build a fixed official read-only HTTP client

**Files:**

- Create: `src/ozon_repair/seller_api/client.py`
- Test: `tests/unit/test_seller_api_client.py`

- [ ] **Step 1: Write failing HTTP-boundary tests using `httpx.MockTransport`**

Tests must assert all of the following with captured `httpx.Request` objects:

```python
assert request.url.host == "api-seller.ozon.ru"
assert request.url.path in {"/v3/product/list", "/v3/product/info/list"}
assert request.headers["Client-Id"] == "company-7"
assert request.headers["Api-Key"] == "secret-7"
assert await client.list_products(limit=100, last_id="") == list_payload
assert await client.info_products(("offer-1",)) == info_payload
```

Add parameterized cases proving:

- 401/403 raise `SellerApiResponseError` after one request;
- 429/502/503/504 and `httpx.TimeoutException` retry exactly once;
- numeric `Retry-After` is clamped to five seconds through an injected async sleeper;
- invalid JSON and a JSON array raise `SellerApiProtocolError` without credential text;
- no public method accepts a URL, path, or caller-supplied headers.

- [ ] **Step 2: Run the client tests and verify failure**

Run: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_seller_api_client.py -q`

Expected: FAIL because `client.py` is missing.

- [ ] **Step 3: Implement the allowlisted client**

Define only these public methods:

```python
class SellerApiClient:
    BASE_URL = "https://api-seller.ozon.ru"
    LIST_PATH = "/v3/product/list"
    INFO_PATH = "/v3/product/info/list"

    async def list_products(self, *, limit: int, last_id: str) -> dict[str, object]:
        body: dict[str, object] = {
            "filter": {"visibility": "VALIDATION_STATE_FAIL"},
            "limit": limit,
        }
        if last_id:
            body["last_id"] = last_id
        return await self._post(self.LIST_PATH, body)

    async def info_products(self, offer_ids: tuple[str, ...]) -> dict[str, object]:
        return await self._post(self.INFO_PATH, {"offer_id": list(offer_ids)})
```

Constructor inputs must be `SellerApiCredentials`, optional `httpx.AsyncBaseTransport`, injected sleeper, and fixed timeout. `_post` creates `httpx.AsyncClient(base_url=BASE_URL, headers={"Client-Id": credentials.client_id, "Api-Key": credentials.api_key, "Content-Type": "application/json"})`, performs at most two attempts, calls `response.raise_for_status()` only after applying the explicit retry table, and accepts only a JSON object. Exception messages contain status/path but never headers, request representations, response bodies, Client-Id, or Api-Key.

- [ ] **Step 4: Run client and redaction tests**

Run: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_seller_api_client.py tests/unit/test_redaction.py -q`

Expected: PASS.

- [ ] **Step 5: Commit the HTTP boundary**

```powershell
git add src/ozon_repair/seller_api/client.py tests/unit/test_seller_api_client.py
git commit -m "feat: add read-only Ozon Seller API client"
```

## Task 3: Normalize list/detail responses without title classification

**Files:**

- Create: `src/ozon_repair/seller_api/scanner.py`
- Create: `tests/fixtures/seller_api_product_list.json`
- Create: `tests/fixtures/seller_api_product_info.json`
- Test: `tests/unit/test_official_product_scanner.py`

- [ ] **Step 1: Add small synthetic contract fixtures**

The list fixture must contain two unique items under `result.items`, a non-empty `result.last_id`, and no real seller data. The detail fixture must contain matching `offer_id` values: one item with two `errors`, and one with `errors=[]` plus a populated `statuses` object. Use fixed identifiers such as `product-1`, `offer-1`, and `sku-1`.

- [ ] **Step 2: Write failing scanner tests**

Create a fake client with recorded `list_products` and `info_products` calls. Cover:

```python
batch = await OfficialProductScanner(client).scan(limit=2)
assert [product.offer_id for product in batch.products] == ["offer-1", "offer-2"]
assert batch.list_item_count == 2
assert batch.info_item_count == 2
assert batch.explicit_error_item_count == 1
assert batch.status_fallback_item_count == 1
assert batch.total_error_count == 2
assert batch.products[0].error_source == "errors"
assert batch.products[1].error_source == "statuses"
```

Also test limit 0/101 rejection, stop at exactly 100, repeated cursor, duplicate product/offer, missing identifiers, missing `result.items`, list/detail offer-set mismatch, and details returned in a different order. Assert that status fallback creates exactly one evidence row and is not labeled as a title error.

- [ ] **Step 3: Run scanner tests and verify failure**

Run: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_official_product_scanner.py -q`

Expected: FAIL because `OfficialProductScanner` is missing.

- [ ] **Step 4: Implement strict scanning and normalization**

Expose:

```python
class SellerApiScanProtocolError(RuntimeError):
    pass


class OfficialProductScanner:
    def __init__(self, client: SellerApiClient) -> None:
        self._client = client

    async def scan(self, *, limit: int) -> OfficialScanBatch:
        if not 1 <= limit <= 100:
            raise ValueError("Seller API shadow limit must be between 1 and 100")
        # Fetch pages until limit, reject duplicate cursors and identifiers,
        # then fetch detail batches of at most 100 offers and normalize them.
```

Implementation rules are exact:

1. Read `result.items` as a list and `result.last_id` as the next cursor.
2. Deduplicate and preserve first list order by `(product_id, offer_id)`; any repeated product_id or offer_id is a protocol error rather than silently discarded.
3. Stop immediately at `limit`; `has_next_page` is true when the final response has a non-empty cursor or the final page contained more rows than required.
4. Call `info_products()` in slices of 100 offer IDs.
5. Require exact equality between requested and returned offer sets, then restore list order.
6. Convert identifiers to non-empty strings; retain absent optional fields as `None`.
7. For non-empty `errors`, create one `ShadowError(source="errors")` per object.
8. For empty `errors`, create one `ShadowError(source="statuses")` from `statuses`; do not run the existing title classifier.
9. Set `total_error_count` to the number of explicit Ozon `errors` objects only; status fallback rows are counted separately by `status_fallback_item_count`.
10. Preserve raw list/detail response objects in `raw_responses={"list": list_responses, "info": info_responses}` for later sanitization.

- [ ] **Step 5: Run scanner tests**

Run: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_official_product_scanner.py -q`

Expected: PASS.

- [ ] **Step 6: Commit normalization**

```powershell
git add src/ozon_repair/seller_api/scanner.py tests/unit/test_official_product_scanner.py tests/fixtures/seller_api_product_*.json
git commit -m "feat: normalize official Ozon product errors"
```

## Task 4: Sanitize and hash raw response snapshots

**Files:**

- Create: `src/ozon_repair/seller_api/snapshot.py`
- Test: `tests/unit/test_seller_api_snapshot.py`

- [ ] **Step 1: Write failing type-preserving redaction tests**

```python
source = {
    "count": 2,
    "ok": True,
    "nested": [{"Api-Key": "secret", "name": "safe"}],
    "email": "operator@example.test",
    "message": "Authorization: Bearer token-value",
}
safe, canonical_json, digest = sanitize_snapshot(source, known_secrets=("secret",))
assert safe["count"] == 2
assert safe["ok"] is True
assert "Api-Key" not in safe["nested"][0]
assert "operator" not in canonical_json
assert "token-value" not in canonical_json
assert hashlib.sha256(canonical_json.encode("utf-8")).hexdigest() == digest
```

Test case-insensitive removal of keys containing `api-key`, `authorization`, `cookie`, `token`, `password`, `secret`, and `email`; tuples must become JSON arrays; unknown objects must become redacted strings.

- [ ] **Step 2: Run and verify failure**

Run: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_seller_api_snapshot.py -q`

Expected: FAIL because `snapshot.py` is missing.

- [ ] **Step 3: Implement canonical sanitization**

Implement `sanitize_snapshot(value, known_secrets=()) -> tuple[object, str, str]`. Recursively drop sensitive dictionary keys, preserve `None`/bool/int/float/string values, pass strings through the existing `security.redaction.redact`, serialize with `ensure_ascii=False`, `sort_keys=True`, and compact separators, then hash the exact UTF-8 JSON bytes.

- [ ] **Step 4: Run snapshot and existing redaction tests**

Run: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_seller_api_snapshot.py tests/unit/test_redaction.py -q`

Expected: PASS.

- [ ] **Step 5: Commit snapshot safety**

```powershell
git add src/ozon_repair/seller_api/snapshot.py tests/unit/test_seller_api_snapshot.py
git commit -m "feat: sanitize Seller API response snapshots"
```

## Task 5: Add v6 shadow tables and atomic repository

**Files:**

- Modify: `src/ozon_repair/db.py`
- Modify: `tests/unit/test_db.py`
- Create: `src/ozon_repair/repositories/seller_api_shadow.py`
- Test: `tests/unit/test_seller_api_shadow_repository.py`

- [ ] **Step 1: Write failing v6 migration tests**

Assert `PRAGMA user_version == 6`, the three new table names, foreign keys, the unique `(run_id, product_id)` and `(run_id, offer_id)` constraints, and the partial unique index that permits only one `state='running'` row per `account_id`. Re-run `migrate()` and compare `sqlite_master` rows to prove idempotency. Insert pre-v6 account/shop/business rows, migrate, and assert they are unchanged.

- [ ] **Step 2: Run migration tests and verify failure**

Run: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_db.py -q`

Expected: FAIL because the schema remains v5.

- [ ] **Step 3: Add the v6 migration**

Append one `if version < 6` transaction creating exactly:

```sql
CREATE TABLE seller_api_shadow_runs (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    shop_id INTEGER NOT NULL REFERENCES shops(id),
    state TEXT NOT NULL CHECK(state IN ('running', 'completed', 'failed')),
    requested_limit INTEGER NOT NULL CHECK(requested_limit BETWEEN 1 AND 100),
    list_item_count INTEGER NOT NULL DEFAULT 0,
    info_item_count INTEGER NOT NULL DEFAULT 0,
    explicit_error_item_count INTEGER NOT NULL DEFAULT 0,
    status_fallback_item_count INTEGER NOT NULL DEFAULT 0,
    total_error_count INTEGER NOT NULL DEFAULT 0,
    has_next_page INTEGER NOT NULL DEFAULT 0 CHECK(has_next_page IN (0, 1)),
    raw_snapshot_json TEXT,
    raw_snapshot_sha256 TEXT,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    error_type TEXT,
    error_message TEXT
);
CREATE UNIQUE INDEX seller_api_shadow_runs_active_account_idx
    ON seller_api_shadow_runs(account_id) WHERE state='running';
CREATE TABLE seller_api_shadow_products (
    run_id INTEGER NOT NULL REFERENCES seller_api_shadow_runs(id) ON DELETE CASCADE,
    product_id TEXT NOT NULL,
    offer_id TEXT NOT NULL,
    name TEXT NOT NULL,
    sku TEXT,
    description_category_id TEXT,
    type_id TEXT,
    error_source TEXT NOT NULL CHECK(error_source IN ('errors', 'statuses')),
    PRIMARY KEY(run_id, product_id),
    UNIQUE(run_id, offer_id)
);
CREATE TABLE seller_api_shadow_errors (
    run_id INTEGER NOT NULL,
    product_id TEXT NOT NULL,
    position INTEGER NOT NULL CHECK(position > 0),
    source TEXT NOT NULL CHECK(source IN ('errors', 'statuses')),
    code TEXT, field TEXT, attribute_id TEXT, message TEXT,
    short_description TEXT, status TEXT, status_failed INTEGER,
    moderate_status TEXT, validation_status TEXT, status_name TEXT,
    status_description TEXT, status_tooltip TEXT,
    PRIMARY KEY(run_id, product_id, position),
    FOREIGN KEY(run_id, product_id)
        REFERENCES seller_api_shadow_products(run_id, product_id) ON DELETE CASCADE
);
PRAGMA user_version=6;
```

- [ ] **Step 4: Write failing repository tests**

Test `start(target, limit)`, `complete(run_id, batch, snapshot_json, digest)`, `fail(run_id, error)`, and `get(run_id)`. Prove:

- target account/shop must exist, be enabled, and belong together;
- a second running scan for the same account raises `SellerApiShadowConflict`;
- `complete` inserts all products/errors and updates counts in one `BEGIN IMMEDIATE` transaction;
- an injected constraint error rolls back products/errors and leaves the run available to mark failed;
- `fail` stores only a redacted type/message and no snapshot/products/errors;
- `get` never returns `raw_snapshot_json`.

- [ ] **Step 5: Implement the repository**

Create `SellerApiShadowConflict(RuntimeError)` and a repository with these exact methods: `start(target: ScanTarget, limit: int) -> int`, `complete(run_id: int, batch: OfficialScanBatch, snapshot_json: str, snapshot_sha256: str) -> None`, `fail(run_id: int, error_type: str, error_message: str) -> None`, and `get(run_id: int) -> dict[str, object]`.

Every mutating method uses `BEGIN IMMEDIATE`, an expected-state predicate (`state='running'`), explicit rollback on every exception, UTC ISO timestamps, and parameterized SQL. `get` returns an object with `run`, `products`, and `errors` keys, ordered by product insertion order and error position, but excludes raw snapshot content.

- [ ] **Step 6: Run database/repository tests**

Run: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_db.py tests/unit/test_seller_api_shadow_repository.py -q`

Expected: PASS.

- [ ] **Step 7: Commit isolated persistence**

```powershell
git add src/ozon_repair/db.py src/ozon_repair/repositories/seller_api_shadow.py tests/unit/test_db.py tests/unit/test_seller_api_shadow_repository.py
git commit -m "feat: persist Seller API shadow scans"
```

## Task 6: Orchestrate fail-closed target validation and scanning

**Files:**

- Create: `src/ozon_repair/seller_api/service.py`
- Test: `tests/unit/test_seller_api_shadow_service.py`

- [ ] **Step 1: Write failing service tests with fakes**

Cover this order with spies: account lookup → shop lookup → enabled/ownership check → credential lookup → exact `client_id == shop.company_id` check → `repository.start` → network scan → sanitize → `repository.complete`.

Tests must prove that missing/disabled/wrong-owner targets, missing credentials, and Client-Id mismatch make zero client/scanner calls and create no run. After `start`, any client, scanner, sanitizer, or completion failure must call `repository.fail` once with a redacted message and re-raise `SellerApiShadowFailed`. A success returns `repository.get(run_id)`.

- [ ] **Step 2: Run tests and verify failure**

Run: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_seller_api_shadow_service.py -q`

Expected: FAIL because `service.py` is missing.

- [ ] **Step 3: Implement the orchestration service**

Use dependency-injected repositories, resolver, client factory, scanner factory, and redactor. Define `SellerApiShadowRejected(RuntimeError)`, `SellerApiShadowFailed(RuntimeError)`, `SellerApiShadowScanService.scan(target: ScanTarget, *, limit: int) -> dict[str, object]`, and `SellerApiShadowScanService.get(run_id: int) -> dict[str, object]`.

Do not inspect browser login status: official API credentials are the authentication boundary. Do not call existing `ProductScanner`, `ScanRunner`, candidate services, or submission services. Register the Api-Key as a per-call known secret before sanitizing errors and raw responses; never retain credentials on a persisted model.

- [ ] **Step 4: Run focused service tests**

Run: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_seller_api_shadow_service.py tests/unit/test_seller_api_credentials.py -q`

Expected: PASS.

- [ ] **Step 5: Commit orchestration**

```powershell
git add src/ozon_repair/seller_api/service.py tests/unit/test_seller_api_shadow_service.py
git commit -m "feat: orchestrate fail-closed Seller API scans"
```

## Task 7: Wire production dependencies and local API routes

**Files:**

- Modify: `src/ozon_repair/main.py`
- Modify: `tests/integration/test_app_lifespan.py`
- Create: `tests/integration/test_seller_api_shadow_routes.py`

- [ ] **Step 1: Write failing route contract tests**

Inject a spy shadow service through a new optional `AppDependencies.seller_api_shadow` field. Test:

```python
response = client.post(
    "/api/seller-api-shadow-scans",
    headers={"X-CSRF-Token": app.state.csrf_token},
    json={"account_id": 1, "shop_id": 1, "limit": 100, "confirmed": True},
)
assert response.status_code == 200
assert spy.calls == [(ScanTarget(1, 1), 100)]

detail = client.get("/api/seller-api-shadow-scans/9")
assert detail.status_code == 200
assert "raw_snapshot_json" not in detail.text
```

Also assert missing CSRF → 403, `confirmed=false` → 422, limit 0/101 → 422, missing target → 422, repository conflict → 409 JSON, and failed upstream scan → safe 502 JSON. Existing `/api/control/scan` and `/api/submission-runs/*` behavior must remain unchanged.

- [ ] **Step 2: Run route tests and verify failure**

Run: `.\.venv\Scripts\python.exe -m pytest tests/integration/test_seller_api_shadow_routes.py -q`

Expected: FAIL because the dependency and routes do not exist.

- [ ] **Step 3: Add request model, dependency, routes, and exception handlers**

Add:

```python
class SellerApiShadowRequest(BaseModel):
    account_id: int = Field(ge=1)
    shop_id: int = Field(ge=1)
    limit: int = Field(ge=1, le=100)
    confirmed: Literal[True]
```

Add `seller_api_shadow` to `AppDependencies`, merge it exactly like other optional dependencies, and construct production dependencies from `AccountRepository`, `SellerApiShadowRepository`, `SellerApiCredentialResolver(KeyringSecretStore())`, `SellerApiClient`, and `OfficialProductScanner`. Add:

```python
@app.post("/api/seller-api-shadow-scans")
async def seller_api_shadow_scan(payload: SellerApiShadowRequest):
    return await dependencies.seller_api_shadow.scan(
        ScanTarget(payload.account_id, payload.shop_id), limit=payload.limit
    )


@app.get("/api/seller-api-shadow-scans/{run_id}")
async def seller_api_shadow_detail(run_id: int = ApiPath(ge=1)):
    return dependencies.seller_api_shadow.get(run_id)
```

Map target/concurrency rejection to 409 and sanitized upstream failure to 502. Do not add a scheduler entry or any submission setting.

- [ ] **Step 4: Prove lifecycle isolation**

Extend `test_app_lifespan.py` so constructing and calling an injected or production shadow service with fake HTTP transport does not invoke `NativeChromeLauncher`, `BrowserSessionManager.get_or_activate`, or any Playwright browser launch method. Existing application startup behavior may initialize the Playwright library; the shadow route itself must not request a browser context or launch Chrome.

- [ ] **Step 5: Run integration contracts**

Run: `.\.venv\Scripts\python.exe -m pytest tests/integration/test_seller_api_shadow_routes.py tests/integration/test_app_lifespan.py tests/integration/test_web_routes.py -q`

Expected: PASS.

- [ ] **Step 6: Commit API wiring**

```powershell
git add src/ozon_repair/main.py tests/integration/test_seller_api_shadow_routes.py tests/integration/test_app_lifespan.py
git commit -m "feat: expose Seller API shadow scan routes"
```

## Task 8: Add a clearly read-only dashboard workflow

**Files:**

- Modify: `src/ozon_repair/web/templates/index.html`
- Modify: `src/ozon_repair/web/static/app.js`
- Modify: `src/ozon_repair/web/static/styles.css`
- Modify: `tests/integration/test_dashboard_contract.py`
- Create: `tests/integration/test_seller_api_shadow_ui.py`

- [ ] **Step 1: Write failing DOM and request tests**

Assert the page contains:

- `data-seller-api-shadow="scan"` button text “官方 API 影子扫描（只读，最多 100 个）”;
- a warning that it does not modify Ozon and does not generate candidates;
- `#seller-api-shadow-status`, `#seller-api-shadow-summary`, and `#seller-api-shadow-errors` live regions.

In the browser test, select account 1/shop 1, click the shadow button, accept the confirmation, and assert one request with exactly:

```json
{"account_id": 1, "shop_id": 1, "limit": 100, "confirmed": true}
```

Return error text containing HTML and assert it is rendered as text, not inserted as a node. Assert existing browser-scan and candidate buttons still call their original endpoints.

- [ ] **Step 2: Run UI tests and verify failure**

Run: `.\.venv\Scripts\python.exe -m pytest tests/integration/test_seller_api_shadow_ui.py tests/integration/test_dashboard_contract.py -q`

Expected: FAIL because the shadow controls are absent.

- [ ] **Step 3: Add the dashboard section**

Place the new section after “运行控制” and before candidate preview. It must have its own button and result regions; it must not share `data-control="scan"`.

- [ ] **Step 4: Implement safe UI behavior**

Add a dedicated click handler that:

1. calls `selectedTarget()`;
2. shows `window.confirm('该操作只读取官方 Ozon Seller API，最多 100 个商品，不会修改或提交商品。确认继续？')`;
3. disables only the shadow button while pending;
4. POSTs the exact body above;
5. renders counts and normalized error rows only through `textContent`/the existing `cell()` helper;
6. clears stale shadow results whenever account or shop changes;
7. never invokes candidate, review, submission, browser login, or browser scan handlers.

- [ ] **Step 5: Run UI and regression tests**

Run: `.\.venv\Scripts\python.exe -m pytest tests/integration/test_seller_api_shadow_ui.py tests/integration/test_dashboard_contract.py tests/integration/test_candidate_ui.py tests/integration/test_submission_ui.py -q`

Expected: PASS.

- [ ] **Step 6: Commit the read-only UI**

```powershell
git add src/ozon_repair/web tests/integration/test_seller_api_shadow_ui.py tests/integration/test_dashboard_contract.py
git commit -m "feat: add Seller API shadow scan dashboard"
```

## Task 9: Full verification, runbook, and one authorized Ozon-839 read

**Files:**

- Create: `docs/runbooks/ozon-seller-api-shadow-scan.md`

- [ ] **Step 1: Write the operator runbook**

Document these fixed facts and gates:

- target is account 1, internal shop 1, display name Ozon-839;
- credentials remain in Windows Credential Manager under service `ozon-title-repair`;
- button is read-only and capped at 100;
- successful run data lives only in the three `seller_api_shadow_*` tables;
- raw snapshot is not available through the local GET API;
- browser scan, candidate, review, and submission counts must not change;
- any credential, company, shape, count, cursor, timeout, or HTTP ambiguity fails closed.

Include recovery: inspect the failed shadow run, correct credentials/configuration, and start a new run; never edit a failed run into completed.

- [ ] **Step 2: Run focused and full local verification**

```powershell
.\.venv\Scripts\python.exe -m pytest tests/unit/test_seller_api_credentials.py tests/unit/test_seller_api_client.py tests/unit/test_official_product_scanner.py tests/unit/test_seller_api_snapshot.py tests/unit/test_seller_api_shadow_repository.py tests/unit/test_seller_api_shadow_service.py tests/integration/test_seller_api_shadow_routes.py tests/integration/test_seller_api_shadow_ui.py -q
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp .pytest-seller-api-shadow
.\.venv\Scripts\python.exe -m ruff check src tests
.\.venv\Scripts\python.exe -m compileall -q src tests
git diff --check
```

Expected: all pytest tests pass (with only the existing documented skip/warning if still present), Ruff reports “All checks passed!”, compileall has no output, and `git diff --check` has no output.

- [ ] **Step 3: Record pre-run isolation counts**

With the local service stopped, query `repair.sqlite3` and record row counts for `product_errors`, `repair_tasks`, `translations`, `candidate_review_batches`, `candidate_review_samples`, `submission_runs`, and `submission_run_items`, plus the state of run 16. Do not alter any row.

- [ ] **Step 4: Start the local app and execute exactly one real read-only run**

Start the app normally, select account 1 and Ozon-839, click “官方 API 影子扫描（只读，最多 100 个）”, confirm once, and wait for the synchronous response. Network observation must contain only:

```text
POST https://api-seller.ozon.ru/v3/product/list
POST https://api-seller.ozon.ru/v3/product/info/list
```

There must be no `seller.ozon.ru`, `xapi.ozon.ru`, import, update, attribute-update, Playwright page, or Chrome launch caused by this route.

- [ ] **Step 5: Verify the completed run and isolation**

Assert the latest shadow run is `completed`, requested limit is 100, list and info counts match and are at most 100, the product/error child counts match its summary, and recomputing SHA-256 over the stored canonical JSON equals `raw_snapshot_sha256`. Re-run all pre-run count/state queries and require exact equality. Sample five offers and compare their normalized error meaning with the Ozon Seller page; status fallbacks must remain labeled `statuses`, not title errors.

- [ ] **Step 6: Commit runbook and final local-only evidence**

Update only the runbook with the date, shadow run ID, counts, hash-verification result, five sampled offer IDs, and isolation result. Do not commit raw API snapshots, credentials, database files, logs, profiles, or screenshots containing seller data.

```powershell
git add docs/runbooks/ozon-seller-api-shadow-scan.md
git commit -m "docs: verify Ozon Seller API shadow scan"
```

## Completion gate

Implementation is complete only when Tasks 1–9 pass and the one authorized Ozon-839 run remains purely read-only. This plan does not authorize switching the main scanner, generating candidates from shadow data, updating titles, or calling any Ozon write endpoint; each requires a separate approved design.

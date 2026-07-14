# Ozon Title Error Automation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a Windows-local application that reuses one persistent Chrome profile per Ozon account, scans validation failures through the authenticated Ozon API, classifies approved title errors, translates Chinese category names to Russian, and safely submits name-only edits through the Ozon web UI.

**Architecture:** Each employee computer runs an independent localhost application backed by SQLite. Playwright persistent Chrome contexts own all Ozon authentication; API scans execute in the authenticated page context, while product changes use the edit-page UI so Ozon assembles the full update request. Domain services are isolated behind repository, browser, translation, and Ozon transport interfaces so classification, translation, task state, and browser behavior can be tested independently.

**Tech Stack:** Python 3.12, FastAPI, Uvicorn, Jinja2, Playwright, SQLite, Pydantic, APScheduler, httpx, keyring, openpyxl, pytest, pytest-asyncio, Ruff, PyInstaller.

---

## File map

Create the following focused structure. Do not place business logic in route handlers or templates.

```text
pyproject.toml
README.md
src/ozon_repair/
  __init__.py
  main.py                         # application factory and startup/shutdown
  config.py                       # validated non-secret local settings
  db.py                           # SQLite connection and migrations
  domain/
    models.py                     # enums and immutable domain records
    rules.py                      # versioned title-error rule definitions
  repositories/
    accounts.py                   # account/shop persistence
    tasks.py                      # error snapshots, tasks, runs, transitions
    translations.py              # translation cache and approval vocabulary
  security/
    secrets.py                    # Windows Credential Manager adapter
    redaction.py                  # token/cookie/log redaction
  browser/
    sessions.py                   # persistent Chrome profile lifecycle
    login.py                      # login-state detection and recovery gate
    shop_context.py               # company context selection and verification
  ozon/
    transport.py                  # same-origin authenticated fetch abstraction
    scanner.py                    # cursor pagination and response parsing
    classifier.py                 # title whitelist and exclusion rules
  translation/
    providers.py                  # DeepL and Google provider adapters
    service.py                    # vocabulary/cache/provider chain and validation
  repair/
    state_machine.py              # allowed task transitions and idempotency
    worker.py                     # edit-page name replacement and submit monitoring
    verifier.py                   # rescan and moderation outcome reconciliation
  orchestration/
    runner.py                     # per-account scan/repair workflow
    scheduler.py                  # daily schedule and missed-run handling
    safety.py                     # limits, retries, backoff, and circuit breaker
  web/
    routes.py                     # thin FastAPI HTTP endpoints
    schemas.py                    # request/response models
    templates/index.html          # local dashboard shell
    static/app.js                 # dashboard interactions
    static/styles.css             # dashboard styling
  reporting/
    exporter.py                   # CSV/XLSX export
tests/
  conftest.py                     # shared deterministic fakes and fixture loaders
  fixtures/
    list_by_filter_page_1.json
    list_by_filter_page_2.json
    list_by_filter_title_and_image.json
  unit/
  integration/
  e2e/
scripts/
  install_playwright.ps1
  build_windows.ps1
```

## Task 1: Bootstrap the Python project and quality gates

**Files:**
- Create: `pyproject.toml`
- Create: `src/ozon_repair/__init__.py`
- Create: `tests/unit/test_package.py`
- Create: `README.md`

- [ ] **Step 1: Write the failing package import test**

```python
def test_package_exposes_version() -> None:
    import ozon_repair

    assert ozon_repair.__version__ == "0.1.0"
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest tests/unit/test_package.py -v`

Expected: FAIL with `ModuleNotFoundError: No module named 'ozon_repair'`.

- [ ] **Step 3: Create the package metadata and minimal module**

Use a `src` layout. Declare Python `>=3.12`, runtime dependencies `fastapi`, `uvicorn`, `jinja2`, `playwright`, `pydantic`, `apscheduler`, `httpx`, `keyring`, and `openpyxl`; declare development dependencies `pytest`, `pytest-asyncio`, `ruff`, and `pyinstaller`.

```python
# src/ozon_repair/__init__.py
__version__ = "0.1.0"
```

Configure Ruff for Python 3.12 and an editable pytest import path in `pyproject.toml`.

- [ ] **Step 4: Install and run the quality gates**

Run:

```powershell
python -m pip install -e ".[dev]"
python -m pytest tests/unit/test_package.py -v
python -m ruff check src tests
```

Expected: one test passes and Ruff reports no errors.

- [ ] **Step 5: Commit**

```powershell
git add pyproject.toml README.md src/ozon_repair/__init__.py tests/unit/test_package.py
git commit -m "chore: bootstrap local Ozon repair app"
```

## Task 2: Add validated settings and secure secret storage

**Files:**
- Create: `src/ozon_repair/config.py`
- Create: `src/ozon_repair/security/secrets.py`
- Create: `tests/unit/test_config.py`
- Create: `tests/unit/test_secrets.py`

- [ ] **Step 1: Write failing settings and secret-store tests**

```python
from pathlib import Path

import pytest
from pydantic import ValidationError

from ozon_repair.config import AppSettings
from ozon_repair.security.secrets import MemorySecretStore


def test_settings_reject_non_local_bind(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        AppSettings(data_dir=tmp_path, host="0.0.0.0")


def test_secret_store_round_trip_without_plaintext_config() -> None:
    store = MemorySecretStore()
    store.set("deepl_api_key", "secret")
    assert store.get("deepl_api_key") == "secret"
    assert "secret" not in repr(store)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/unit/test_config.py tests/unit/test_secrets.py -v`

Expected: FAIL because the modules do not exist.

- [ ] **Step 3: Implement settings and secret interfaces**

`AppSettings` must include `data_dir`, `host="127.0.0.1"`, `port=8765`, `schedule_time`, `max_parallel_accounts=1`, `max_submissions_per_account=50`, `max_daily_submissions=200`, `new_translation_sample_rate=0.05`, and `log_retention_days=30`. Reject any host other than `127.0.0.1` or `localhost`.

Define a `SecretStore` protocol with `get`, `set`, and `delete`. Implement `KeyringSecretStore(service_name="ozon-title-repair")` with the `keyring` package and retain `MemorySecretStore` for tests. Never add a `.env` secret fallback.

- [ ] **Step 4: Run focused tests and lint**

Run:

```powershell
python -m pytest tests/unit/test_config.py tests/unit/test_secrets.py -v
python -m ruff check src/ozon_repair/config.py src/ozon_repair/security tests/unit/test_config.py tests/unit/test_secrets.py
```

Expected: all tests pass and Ruff reports no errors.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/config.py src/ozon_repair/security/secrets.py tests/unit/test_config.py tests/unit/test_secrets.py
git commit -m "feat: add local settings and secure secret storage"
```

## Task 3: Create the domain model and SQLite migrations

**Files:**
- Create: `src/ozon_repair/domain/models.py`
- Create: `src/ozon_repair/db.py`
- Create: `tests/unit/test_db.py`
- Create: `tests/unit/test_domain_models.py`

- [ ] **Step 1: Write failing schema and enum tests**

```python
import sqlite3

from ozon_repair.db import migrate
from ozon_repair.domain.models import AccountStatus, TaskStatus


def test_migration_creates_required_tables() -> None:
    conn = sqlite3.connect(":memory:")
    migrate(conn)
    tables = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert {"accounts", "shops", "product_errors", "repair_tasks", "translations", "runs"} <= tables


def test_status_values_are_stable() -> None:
    assert AccountStatus.WAITING_VERIFICATION.value == "waiting_verification"
    assert TaskStatus.SUBMITTED.value == "submitted"
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/unit/test_db.py tests/unit/test_domain_models.py -v`

Expected: FAIL because `db` and `domain.models` are missing.

- [ ] **Step 3: Implement the enums, records, and migration**

Define string enums for all approved account and task states. Define frozen dataclasses for `Account`, `Shop`, `ProductError`, `RepairTask`, `TranslationRecord`, and `RunRecord` with explicit UTC timestamps.

Use these exact enum members so later tasks share one vocabulary:

```python
class AccountStatus(StrEnum):
    UNINITIALIZED = "uninitialized"
    AUTHENTICATED = "authenticated"
    WAITING_VERIFICATION = "waiting_verification"
    RUNNING = "running"
    ERROR = "error"
    DISABLED = "disabled"


class TaskStatus(StrEnum):
    DISCOVERED = "discovered"
    AWAITING_TRANSLATION = "awaiting_translation"
    READY = "ready"
    PROCESSING = "processing"
    SUBMITTED = "submitted"
    UNDER_REVIEW = "under_review"
    SUCCEEDED = "succeeded"
    MANUAL = "manual"
    TRANSLATION_ERROR = "translation_error"
    PAGE_CHANGED = "page_changed"
    SUBMISSION_FAILED = "submission_failed"
    REVIEW_FAILED = "review_failed"
    RETRY_EXHAUSTED = "retry_exhausted"
```

Implement a migration using `PRAGMA user_version`. Create the six tables from the design, foreign keys, indexes on account/shop/status fields, and a unique index on `(shop_id, item_id, rule_version)` for `repair_tasks`. Enable `PRAGMA foreign_keys=ON` and WAL mode for file-backed databases.

- [ ] **Step 4: Verify the migration is idempotent**

Add a test that calls `migrate(conn)` twice and asserts the schema version remains `1` without errors. Run:

`python -m pytest tests/unit/test_db.py tests/unit/test_domain_models.py -v`

Expected: all tests pass.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/domain/models.py src/ozon_repair/db.py tests/unit/test_db.py tests/unit/test_domain_models.py
git commit -m "feat: add local domain schema"
```

## Task 4: Implement repositories and allowed task transitions

**Files:**
- Create: `src/ozon_repair/repositories/accounts.py`
- Create: `src/ozon_repair/repositories/tasks.py`
- Create: `src/ozon_repair/repositories/translations.py`
- Create: `src/ozon_repair/repair/state_machine.py`
- Create: `tests/unit/test_repositories.py`
- Create: `tests/unit/test_state_machine.py`

- [ ] **Step 1: Write failing idempotency and transition tests**

```python
import pytest

from ozon_repair.domain.models import TaskStatus
from ozon_repair.repair.state_machine import InvalidTransition, transition


def test_submitted_task_cannot_return_to_processing() -> None:
    with pytest.raises(InvalidTransition):
        transition(TaskStatus.SUBMITTED, TaskStatus.PROCESSING)


def test_discovered_task_can_wait_for_translation() -> None:
    assert transition(TaskStatus.DISCOVERED, TaskStatus.AWAITING_TRANSLATION) is TaskStatus.AWAITING_TRANSLATION
```

Add a repository test that inserts the same `(shop_id, item_id, rule_version)` twice and asserts one task row is returned.

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/unit/test_repositories.py tests/unit/test_state_machine.py -v`

Expected: FAIL because repository and transition modules are missing.

- [ ] **Step 3: Implement transactional repositories and transition map**

Repositories must accept a SQLite connection factory and expose explicit methods rather than raw SQL to callers. `TaskRepository.upsert_discovered` must preserve terminal or submitted states and update only the latest error snapshot. `set_status` must validate transitions inside the same transaction.

Allow only the design state paths, including failure/manual branches. Treat `submitted`, `under_review`, and `succeeded` as non-repeatable submission states.

- [ ] **Step 4: Run tests**

Run: `python -m pytest tests/unit/test_repositories.py tests/unit/test_state_machine.py -v`

Expected: all tests pass.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/repositories src/ozon_repair/repair/state_machine.py tests/unit/test_repositories.py tests/unit/test_state_machine.py
git commit -m "feat: add idempotent task persistence"
```

## Task 5: Add redacted Ozon fixtures and the title-error classifier

**Files:**
- Create: `tests/fixtures/list_by_filter_page_1.json`
- Create: `tests/fixtures/list_by_filter_page_2.json`
- Create: `tests/fixtures/list_by_filter_title_and_image.json`
- Create: `src/ozon_repair/domain/rules.py`
- Create: `src/ozon_repair/ozon/classifier.py`
- Create: `tests/conftest.py`
- Create: `tests/unit/test_classifier.py`

- [ ] **Step 1: Build safe fixtures**

Derive minimal fixtures from the supplied response sample. Replace real `item_id`, `company_id`, offer IDs, names, image URLs, emails, cookies, and tokens with deterministic test values. Include:

- an `attribute_id=4180`, `attribute_name=名称` long-title punctuation error;
- a name grammar error;
- an image error whose description contains the word “名称”;
- a product with both title and non-title errors;
- a response page with a non-empty cursor and a terminal page.

In `tests/conftest.py`, add `load_json_fixture(name)`, plus `title_error` and `image_error` fixtures that return the corresponding error objects from `list_by_filter_title_and_image.json`.

- [ ] **Step 2: Write failing classifier tests**

```python
from ozon_repair.ozon.classifier import TitleErrorClassifier


def test_accepts_name_attribute_error(title_error) -> None:
    decision = TitleErrorClassifier().classify(title_error)
    assert decision.supported is True
    assert decision.rule_version == "title-v1"


def test_rejects_image_error_even_when_description_mentions_name(image_error) -> None:
    decision = TitleErrorClassifier().classify(image_error)
    assert decision.supported is False
    assert decision.reason == "excluded_non_title_attribute"
```

- [ ] **Step 3: Run tests to verify they fail**

Run: `python -m pytest tests/unit/test_classifier.py -v`

Expected: FAIL because the classifier is missing.

- [ ] **Step 4: Implement the versioned rule**

Implement strong acceptance for attribute ID `4180`, exact attribute name `名称`, or an explicit approved title-message pattern. Apply exclusions for `图像`, `图片`, `主图`, and `照片` before keyword acceptance. Conflicting acceptance/exclusion must return unsupported and require manual handling.

- [ ] **Step 5: Run tests and commit**

Run: `python -m pytest tests/unit/test_classifier.py -v`

Expected: all classifier cases pass.

```powershell
git add tests/fixtures src/ozon_repair/domain/rules.py src/ozon_repair/ozon/classifier.py tests/unit/test_classifier.py
git commit -m "feat: classify approved Ozon title errors"
```

## Task 6: Implement persistent Chrome sessions and login detection

**Files:**
- Create: `src/ozon_repair/browser/sessions.py`
- Create: `src/ozon_repair/browser/login.py`
- Modify: `tests/conftest.py`
- Create: `tests/unit/test_login.py`
- Create: `tests/integration/test_sessions.py`

- [ ] **Step 1: Write failing login-state tests using fake pages**

```python
import pytest

from ozon_repair.browser.login import LoginState, detect_login_state


@pytest.mark.asyncio
async def test_verification_url_requires_employee_action(fake_page) -> None:
    fake_page.url = "https://id.ozon.ru/verification"
    assert await detect_login_state(fake_page) is LoginState.VERIFICATION_REQUIRED


@pytest.mark.asyncio
async def test_seller_page_is_authenticated(fake_page) -> None:
    fake_page.url = "https://seller.ozon.ru/app/products"
    fake_page.set_visible_text("商品列表")
    assert await detect_login_state(fake_page) is LoginState.AUTHENTICATED
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/unit/test_login.py -v`

Expected: FAIL because browser login modules are missing.

- [ ] **Step 3: Implement the session manager**

`BrowserSessionManager` must map one account ID to one `user_data_dir` and one active Playwright context. Launch with `channel="chrome"`, visible mode for login and repair, and a conservative timeout. Reject two simultaneous contexts for the same account. Do not export storage state or copy cookies into SQLite.

`detect_login_state` must use URL plus visible page evidence. Return `AUTHENTICATED`, `VERIFICATION_REQUIRED`, `LOGIN_REQUIRED`, or `UNKNOWN`. Unknown is a safe stop, not authenticated.

Add an async `FakePage` fixture with mutable `url`, `set_visible_text`, and `has_visible_text` behavior so unit tests never launch a real browser.

- [ ] **Step 4: Add a local integration test**

Use a temporary profile directory and a local static page; verify the manager reuses the directory across context restarts and refuses duplicate activation. No Ozon credentials are used in this test.

Run: `python -m pytest tests/unit/test_login.py tests/integration/test_sessions.py -v`

Expected: all tests pass.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/browser tests/unit/test_login.py tests/integration/test_sessions.py
git commit -m "feat: manage isolated persistent Chrome sessions"
```

## Task 7: Implement same-origin transport and cursor scanning

**Files:**
- Create: `src/ozon_repair/ozon/transport.py`
- Create: `src/ozon_repair/ozon/scanner.py`
- Modify: `tests/conftest.py`
- Create: `tests/unit/test_scanner.py`

- [ ] **Step 1: Write failing pagination tests**

```python
import pytest

from ozon_repair.ozon.scanner import CursorLoopError, ProductScanner


@pytest.mark.asyncio
async def test_scanner_follows_cursor_until_empty(fake_transport) -> None:
    fake_transport.queue_fixture("list_by_filter_page_1.json")
    fake_transport.queue_fixture("list_by_filter_page_2.json")
    products = [item async for item in ProductScanner(fake_transport).scan(company_id="shop-1")]
    assert [item.item_id for item in products] == ["item-1", "item-2"]
    assert fake_transport.requests[1]["cursor"] == "next-page"


@pytest.mark.asyncio
async def test_scanner_rejects_repeated_cursor(fake_transport) -> None:
    fake_transport.repeat_cursor("same")
    with pytest.raises(CursorLoopError):
        _ = [item async for item in ProductScanner(fake_transport).scan(company_id="shop-1")]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/unit/test_scanner.py -v`

Expected: FAIL because scanner modules are missing.

- [ ] **Step 3: Implement the transport and scanner**

Define an `OzonTransport` protocol. Implement `PageFetchTransport` by calling `page.evaluate` with `fetch("/api/v1/products/list-by-filter", ...)` from an authenticated `seller.ozon.ru` page. Set `x-o3-company-id` and the body `company_id` from the target shop. Return status and decoded JSON; classify 401/403, 429, and 5xx without logging response headers or cookies.

`ProductScanner` must send the approved aggregate parts, `visibility="VALIDATION_STATE_FAIL"`, `limit=100`, and the current cursor. Parse `item_id`, offer ID, current name, Chinese category, all errors, total, and next cursor into domain records.

Add `FakeTransport` to `tests/conftest.py`. It must queue named JSON fixtures, record every request body, and support a deterministic repeated-cursor response.

- [ ] **Step 4: Run focused tests**

Run: `python -m pytest tests/unit/test_scanner.py -v`

Expected: pagination, terminal-page, and repeated-cursor tests pass.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/ozon/transport.py src/ozon_repair/ozon/scanner.py tests/unit/test_scanner.py
git commit -m "feat: scan Ozon validation failures with cursors"
```

## Task 8: Verify and isolate multi-shop company context

**Files:**
- Create: `src/ozon_repair/browser/shop_context.py`
- Create: `tests/unit/test_shop_context.py`
- Create: `tests/integration/test_shop_context_contract.py`

- [ ] **Step 1: Write failing company mismatch tests**

```python
import pytest

from ozon_repair.browser.shop_context import CompanyMismatch, verify_company


def test_company_mismatch_stops_repair() -> None:
    with pytest.raises(CompanyMismatch):
        verify_company(expected="company-b", observed="company-a")
```

- [ ] **Step 2: Run the unit test to verify it fails**

Run: `python -m pytest tests/unit/test_shop_context.py -v`

Expected: FAIL because `shop_context` is missing.

- [ ] **Step 3: Implement safe company selection and verification**

Use the browser context to set the known Ozon company-selection cookie `sc_company_id` for the target `company_id`, reload the Seller page, and verify the resulting page bootstrap state reports the same `companyId`. Do not proceed when the bootstrap state is absent or mismatched. For every scan request, also assert every returned product `company_id` equals the target shop.

Keep cookie manipulation inside Playwright; never expose the cookie value to logs or persistence outside the Chrome profile.

- [ ] **Step 4: Add a credential-gated contract test**

The integration test reads `OZON_TEST_ACCOUNT_ID` and `OZON_TEST_COMPANY_ID` from the test runner environment, opens the pre-initialized test profile, selects the shop, and asserts the observed bootstrap `companyId` matches. If variables are absent, mark the test skipped with the exact reason `Ozon contract profile not configured`.

Run: `python -m pytest tests/unit/test_shop_context.py tests/integration/test_shop_context_contract.py -v`

Expected before a real profile is configured: unit test passes and the contract test is explicitly skipped; before pilot deployment, the contract test must pass on one single-store and one multi-store account.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/browser/shop_context.py tests/unit/test_shop_context.py tests/integration/test_shop_context_contract.py
git commit -m "feat: verify Ozon company context before work"
```

## Task 9: Build scan-to-task orchestration

**Files:**
- Create: `src/ozon_repair/orchestration/runner.py`
- Modify: `tests/conftest.py`
- Create: `tests/unit/test_scan_runner.py`

- [ ] **Step 1: Write the failing orchestration test**

```python
import pytest

from ozon_repair.orchestration.runner import ScanRunner


@pytest.mark.asyncio
async def test_scan_runner_creates_only_supported_repair_tasks(deps) -> None:
    summary = await ScanRunner(**deps).scan_shop(shop_id=1)
    assert summary.errors_seen == 3
    assert summary.tasks_created == 1
    assert deps["task_repository"].manual_count == 2
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/unit/test_scan_runner.py -v`

Expected: FAIL because the runner is missing.

- [ ] **Step 3: Implement the scan runner**

For each product, persist all error snapshots, classify every error, and create at most one title repair task for the current rule version. If Chinese category is empty, create a manual task with reason `missing_chinese_category`. If acceptance and exclusion conflict, use `rule_conflict`. Preserve submitted or terminal task states on rescan.

Add a `deps` fixture that supplies an in-memory migrated database, fake scanner, real classifier, and repository spies with explicit counters used by the test.

- [ ] **Step 4: Run tests**

Run: `python -m pytest tests/unit/test_scan_runner.py tests/unit/test_classifier.py tests/unit/test_repositories.py -v`

Expected: all tests pass.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/orchestration/runner.py tests/unit/test_scan_runner.py
git commit -m "feat: create repair tasks from safe scan results"
```

## Task 10: Implement translation providers, cache, validation, and sampling

**Files:**
- Create: `src/ozon_repair/translation/providers.py`
- Create: `src/ozon_repair/translation/service.py`
- Modify: `tests/conftest.py`
- Create: `tests/unit/test_translation_service.py`
- Create: `tests/unit/test_translation_providers.py`

- [ ] **Step 1: Write failing provider-chain tests**

```python
import pytest

from ozon_repair.translation.service import TranslationRejected, TranslationService


@pytest.mark.asyncio
async def test_approved_vocabulary_wins_without_api_call(translation_deps) -> None:
    translation_deps.repository.approve("粉末喷涂设备", "Оборудование для порошковой окраски")
    result = await TranslationService(**translation_deps).translate("粉末喷涂设备")
    assert result.text == "Оборудование для порошковой окраски"
    assert translation_deps.primary.calls == 0


@pytest.mark.asyncio
async def test_chinese_output_is_rejected(translation_deps) -> None:
    translation_deps.primary.return_value = "粉末喷涂设备"
    with pytest.raises(TranslationRejected, match="contains_chinese"):
        await TranslationService(**translation_deps).translate("粉末喷涂设备")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/unit/test_translation_service.py tests/unit/test_translation_providers.py -v`

Expected: FAIL because translation modules are missing.

- [ ] **Step 3: Implement providers and service**

Define a `TranslationProvider.translate(text, source_lang, target_lang)` protocol. Implement DeepL with `POST https://api.deepl.com/v2/translate`, target `RU`, and authentication from `SecretStore`. Implement Google fallback with Cloud Translation v2 and source `zh-CN`, target `ru`. Use `httpx.AsyncClient`, explicit connect/read timeouts, and no request-body logging.

Normalize Chinese cache keys with Unicode NFKC and collapsed whitespace. Resolve in order: approved vocabulary, valid cache, DeepL, Google. Validate non-empty output and reject CJK characters and control characters. Store provider, timestamp, vocabulary version, and approval state. The browser worker performs the authoritative length and form-validity check against the live Ozon edit field before submission.

Add a `translation_deps` fixture containing an in-memory translation repository and deterministic primary/backup providers that expose `calls` and `return_value`.

Mark the first 30 unique high-frequency terms for review. After the initial gate, sample 5% of new translations with a minimum of five per day; if fewer than five new translations exist, sample all of them.

- [ ] **Step 4: Run tests**

Run: `python -m pytest tests/unit/test_translation_service.py tests/unit/test_translation_providers.py -v`

Expected: vocabulary, cache, fallback, rejection, and sampling tests pass.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/translation tests/unit/test_translation_service.py tests/unit/test_translation_providers.py
git commit -m "feat: add validated Russian translation pipeline"
```

## Task 11: Implement safe browser repair and submission monitoring

**Files:**
- Create: `src/ozon_repair/repair/worker.py`
- Modify: `tests/conftest.py`
- Create: `tests/unit/test_repair_worker.py`
- Create: `tests/integration/test_repair_page.py`

- [ ] **Step 1: Write failing worker tests with a fake page**

```python
import pytest

from ozon_repair.repair.worker import ConcurrentEdit, RepairWorker, SubmissionResult


@pytest.mark.asyncio
async def test_worker_refuses_changed_title(worker_deps) -> None:
    worker_deps.page.current_name = "Employee changed this"
    with pytest.raises(ConcurrentEdit):
        await RepairWorker(**worker_deps).submit(
            item_id="item-1",
            expected_old_name="Original",
            new_name="Новый заголовок",
            company_id="company-1",
        )


@pytest.mark.asyncio
async def test_worker_requires_item_id_in_update_response(worker_deps) -> None:
    worker_deps.page.update_response = [{"item_id": "different-item"}]
    result = await RepairWorker(**worker_deps).submit_validated_fixture()
    assert result is SubmissionResult.FAILED_UPDATE_ACK
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/unit/test_repair_worker.py -v`

Expected: FAIL because `repair.worker` is missing.

- [ ] **Step 3: Implement the repair sequence**

Before navigation, verify company context. Open `/app/products/{item_id}/edit/general-info`, wait for the input labeled `名称`, and read its current value. Stop on a mismatch with `expected_old_name`. Read the live `maxlength` and browser validity state; reject the candidate before submission if it violates either. Fill only the name input.

Set response waiters before clicking the button whose accessible name matches the localized “发送进行审核” action. Require a successful `/api/v1/item/update` response containing the target item ID, then require a successful `/api/draft_storage/complete` response. Treat `{}` as an accepted draft completion, not final repair success. Capture a screenshot and DOM diagnostic if the input or submit action is missing.

Do not use screen coordinates and do not edit any other field.

Add a `worker_deps` fixture with a fake edit page, company verifier, screenshot recorder, and deterministic update/complete responses.

- [ ] **Step 4: Add a local integration page**

Serve a test HTML form from FastAPI with the same semantic labels and mocked update/complete endpoints. Verify Playwright changes only the name input and leaves price, dimensions, images, and attributes untouched.

Run: `python -m pytest tests/unit/test_repair_worker.py tests/integration/test_repair_page.py -v`

Expected: worker unit tests and name-only integration test pass.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/repair/worker.py tests/unit/test_repair_worker.py tests/integration/test_repair_page.py
git commit -m "feat: submit name-only edits through Ozon UI"
```

## Task 12: Reconcile submitted tasks with review outcomes

**Files:**
- Create: `src/ozon_repair/repair/verifier.py`
- Create: `tests/unit/test_verifier.py`

- [ ] **Step 1: Write failing reconciliation tests**

```python
from ozon_repair.domain.models import TaskStatus
from ozon_repair.repair.verifier import classify_review_outcome


def test_target_error_disappeared_is_success() -> None:
    assert classify_review_outcome(target_error_present=False, moderation="approved") is TaskStatus.SUCCEEDED


def test_submitted_is_not_success_while_under_review() -> None:
    assert classify_review_outcome(target_error_present=False, moderation="pending") is TaskStatus.UNDER_REVIEW


def test_new_title_error_is_review_failure() -> None:
    assert classify_review_outcome(target_error_present=True, moderation="declined") is TaskStatus.REVIEW_FAILED
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/unit/test_verifier.py -v`

Expected: FAIL because verifier is missing.

- [ ] **Step 3: Implement verification**

Rescan submitted items after a configurable delay. Mark success only when moderation is approved and the target title rule no longer matches. Preserve the new Ozon error description on failure. Never resubmit automatically from `REVIEW_FAILED`; route it to employee review.

- [ ] **Step 4: Run tests and commit**

Run: `python -m pytest tests/unit/test_verifier.py -v`

Expected: all tests pass.

```powershell
git add src/ozon_repair/repair/verifier.py tests/unit/test_verifier.py
git commit -m "feat: verify Ozon review outcomes"
```

## Task 13: Add limits, retries, circuit breaking, and account orchestration

**Files:**
- Create: `src/ozon_repair/orchestration/safety.py`
- Modify: `src/ozon_repair/orchestration/runner.py`
- Create: `tests/unit/test_safety.py`
- Create: `tests/unit/test_account_runner.py`

- [ ] **Step 1: Write failing safety-policy tests**

```python
from ozon_repair.orchestration.safety import Action, SafetyPolicy


def test_unauthorized_waits_for_employee_without_retry() -> None:
    assert SafetyPolicy().for_http_status(401) is Action.WAIT_FOR_LOGIN


def test_repeated_selector_failures_open_circuit() -> None:
    policy = SafetyPolicy(max_consecutive_same_failures=3)
    policy.record_failure("selector_missing")
    policy.record_failure("selector_missing")
    policy.record_failure("selector_missing")
    assert policy.circuit_open is True
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/unit/test_safety.py tests/unit/test_account_runner.py -v`

Expected: FAIL because safety policy is missing.

- [ ] **Step 3: Implement the policy and full account runner**

Map 401/403 to wait-for-login, 429 to exponential backoff with jitter, 5xx/timeouts to bounded retry, and selector/rule/translation failures to no blind retry. Enforce per-account and daily submission limits before browser submission. Open the circuit on repeated same-class failures and persist the reason in the run record.

Extend the runner to execute: login check, shop context verification, scan, classify, translate, limit check, repair, and verification scheduling. Other accounts continue when one account waits for login.

- [ ] **Step 4: Run tests**

Run: `python -m pytest tests/unit/test_safety.py tests/unit/test_account_runner.py -v`

Expected: all safety and account-isolation tests pass.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/orchestration/safety.py src/ozon_repair/orchestration/runner.py tests/unit/test_safety.py tests/unit/test_account_runner.py
git commit -m "feat: orchestrate accounts with batch safety"
```

## Task 14: Add daily scheduling and missed-run recovery

**Files:**
- Create: `src/ozon_repair/orchestration/scheduler.py`
- Create: `tests/unit/test_scheduler.py`

- [ ] **Step 1: Write failing scheduler tests with a fixed clock**

```python
from datetime import datetime
from zoneinfo import ZoneInfo

from ozon_repair.orchestration.scheduler import should_offer_makeup_run


def test_offers_makeup_when_today_schedule_was_missed() -> None:
    now = datetime(2026, 7, 14, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    assert should_offer_makeup_run(now=now, schedule_time="08:00", last_success_date="2026-07-13")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/unit/test_scheduler.py -v`

Expected: FAIL because scheduler module is missing.

- [ ] **Step 3: Implement scheduling**

Use APScheduler with the configured local timezone. Register one daily job, prevent overlapping runs, persist run start/end, and expose a makeup-run flag when the computer was off at schedule time. Manual run uses the same runner and lock.

- [ ] **Step 4: Run tests and commit**

Run: `python -m pytest tests/unit/test_scheduler.py -v`

Expected: all tests pass.

```powershell
git add src/ozon_repair/orchestration/scheduler.py tests/unit/test_scheduler.py
git commit -m "feat: schedule daily and makeup runs"
```

## Task 15: Build the localhost dashboard and account initialization flow

**Files:**
- Create: `src/ozon_repair/web/schemas.py`
- Create: `src/ozon_repair/web/routes.py`
- Create: `src/ozon_repair/web/templates/index.html`
- Create: `src/ozon_repair/web/static/app.js`
- Create: `src/ozon_repair/web/static/styles.css`
- Create: `src/ozon_repair/main.py`
- Modify: `tests/conftest.py`
- Create: `tests/integration/test_web_routes.py`

- [ ] **Step 1: Write failing route tests**

```python
from fastapi.testclient import TestClient


def test_dashboard_is_local_and_lists_account_states(app) -> None:
    response = TestClient(app).get("/")
    assert response.status_code == 200
    assert "等待验证码" in response.text


def test_start_rejects_when_global_stop_is_active(app) -> None:
    client = TestClient(app)
    client.post("/api/control/stop")
    response = client.post("/api/control/start")
    assert response.status_code == 409
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/integration/test_web_routes.py -v`

Expected: FAIL because the application and routes are missing.

- [ ] **Step 3: Implement the application and dashboard**

Create `create_app(settings, dependencies)` and bind only to localhost. Add thin JSON endpoints for account creation, shop assignment, initialize login, reverify login, scan-only, simulation, start, pause, resume, stop, translation approve/edit/reject, versioned vocabulary import/export, settings update, history filtering, and report export.

The dashboard must show account states, today totals, run controls, translation review, task history, settings, and explicit login-recovery actions. All mutations require a local anti-CSRF token generated on startup. The UI must never render secrets or browser cookies.

Add an `app` fixture backed by a temporary data directory, migrated SQLite database, in-memory secret store, and fake orchestration services.

- [ ] **Step 4: Run integration tests and manual smoke test**

Run:

```powershell
python -m pytest tests/integration/test_web_routes.py -v
python -m ozon_repair.main --data-dir .\tmp\manual-smoke
```

Expected: tests pass; the service listens only on `127.0.0.1:8765`; opening the dashboard shows empty account state and working control buttons. Stop the smoke process after verification.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/web src/ozon_repair/main.py tests/integration/test_web_routes.py
git commit -m "feat: add employee localhost dashboard"
```

## Task 16: Add redacted logging and CSV/XLSX reports

**Files:**
- Create: `src/ozon_repair/security/redaction.py`
- Create: `src/ozon_repair/reporting/exporter.py`
- Create: `tests/unit/test_redaction.py`
- Create: `tests/unit/test_exporter.py`

- [ ] **Step 1: Write failing redaction and export tests**

```python
from ozon_repair.security.redaction import redact


def test_redacts_cookie_and_tokens() -> None:
    value = "Cookie: a=b; __Secure-access-token=abc; refresh-token=def"
    cleaned = redact(value)
    assert "abc" not in cleaned
    assert "def" not in cleaned
    assert "[REDACTED]" in cleaned
```

Add an exporter test that creates CSV and XLSX files with the required original/new names, status, error reason, timestamps, and product URL, then reopens them and asserts no cookie/token fields exist.

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/unit/test_redaction.py tests/unit/test_exporter.py -v`

Expected: FAIL because redaction and exporter modules are missing.

- [ ] **Step 3: Implement redaction and reports**

Redact authorization headers, Cookie values, Ozon secure token names, API keys, email local parts, and known secret-store values before logging. Export reports atomically to the configured directory with UTF-8 BOM CSV and a formatted XLSX workbook. Keep failure screenshot paths but do not embed browser profile paths. Implement `purge_expired_artifacts(now, retention_days)` to delete only application-owned logs and screenshots older than the configured retention period; test that database, Chrome profiles, reports, and unrelated files are never selected.

- [ ] **Step 4: Run tests and commit**

Run: `python -m pytest tests/unit/test_redaction.py tests/unit/test_exporter.py -v`

Expected: all tests pass.

```powershell
git add src/ozon_repair/security/redaction.py src/ozon_repair/reporting/exporter.py tests/unit/test_redaction.py tests/unit/test_exporter.py
git commit -m "feat: add safe logs and local reports"
```

## Task 17: Package the Windows launcher and browser dependency setup

**Files:**
- Create: `scripts/install_playwright.ps1`
- Create: `scripts/build_windows.ps1`
- Modify: `pyproject.toml`
- Modify: `README.md`
- Create: `tests/integration/test_packaging_config.py`

- [ ] **Step 1: Write the failing packaging configuration test**

The test must load `pyproject.toml` and assert the application entry point `ozon-title-repair = ozon_repair.main:run`, required template/static package data, and PyInstaller hidden imports are declared.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/integration/test_packaging_config.py -v`

Expected: FAIL until entry point and package data are configured.

- [ ] **Step 3: Implement setup and build scripts**

`install_playwright.ps1` must install the Playwright Chromium runtime only when required and print a clear success/failure result. `build_windows.ps1` must run tests and Ruff first, then build a one-folder PyInstaller distribution containing templates and static assets. The launcher creates the data directory, starts the localhost service, and opens the dashboard.

Document account initialization, login recovery, scan-only, simulation, formal run, stop, report export, and uninstall behavior in `README.md`.

- [ ] **Step 4: Build and smoke-test the distribution**

Run:

```powershell
python -m pytest -q
python -m ruff check src tests
powershell -ExecutionPolicy Bypass -File .\scripts\build_windows.ps1
```

Expected: tests and Ruff pass; `dist\ozon-title-repair\ozon-title-repair.exe` starts the localhost dashboard on a clean test data directory.

- [ ] **Step 5: Commit**

```powershell
git add scripts pyproject.toml README.md tests/integration/test_packaging_config.py
git commit -m "build: package Windows employee client"
```

## Task 18: Run dry-run, pilot, and release gates

**Files:**
- Create: `tests/e2e/test_dry_run.py`
- Create: `docs/operations/pilot-checklist.md`
- Create: `docs/operations/incident-stop-procedure.md`
- Create: `docs/operations/translation-vocabulary-template.xlsx`

- [ ] **Step 1: Write the failing dry-run end-to-end test**

Use fixture transport, a temporary SQLite database, a fake translation provider, and a fake browser worker. Assert scan-only creates snapshots but no tasks are submitted; simulation creates proposed translations and tasks but makes zero browser submit calls; formal mode calls the browser only for supported and approved title tasks.

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest tests/e2e/test_dry_run.py -v`

Expected: FAIL until all orchestration modes are wired through the application factory.

- [ ] **Step 3: Wire the modes and write operations documents**

Connect scan-only, simulation, and formal mode to the same stateful runner. The pilot checklist must require:

- one single-store and one multi-store company-context contract pass;
- 30 approved unique Chinese categories;
- at least 100 submitted title repairs on a small account set;
- zero non-title submissions;
- zero cross-shop modifications;
- zero non-name product-field changes;
- at least 95% successful submission acknowledgment;
- review failures retained with full reason;
- global stop and login-recovery drills completed.

The incident procedure must instruct employees to press global stop, close managed browser contexts, preserve the local database and failure screenshots, and avoid deleting profiles until investigation finishes.

- [ ] **Step 4: Run the complete verification suite**

Run:

```powershell
python -m pytest -q
python -m ruff check src tests
git status --short
```

Expected: all tests pass, Ruff reports no errors, and only the intended pilot documentation/template changes are uncommitted before the final commit.

- [ ] **Step 5: Commit the pilot gate**

```powershell
git add tests/e2e/test_dry_run.py docs/operations
git commit -m "test: add Ozon pilot and release gates"
```

## Final execution rule

Do not enable formal automatic submission on all employee computers immediately after the build passes. Complete scan-only mode, simulation mode, the credential-gated Ozon contract checks, and the documented pilot gate in order. Any selector mismatch, company mismatch, unexpected product-field change, or non-title submission blocks expansion until the cause is fixed and the relevant regression test passes.

## Self-review coverage

- Local configuration, SQLite, repositories, and idempotency: Tasks 2–4.
- Redacted real-response fixtures and safe title classification: Task 5.
- Isolated Chrome profiles, login expiry, and employee verification: Tasks 6 and 15.
- Authenticated API scanning, cursor pagination, and multi-shop identity: Tasks 7–9.
- Approved vocabulary, DeepL, Google fallback, sampling, and live-field validation: Tasks 10–11 and 15.
- Name-only UI repair, update acknowledgment, draft completion, and review reconciliation: Tasks 11–12.
- Retry classification, rate limits, circuit breaker, account isolation, daily schedule, and makeup runs: Tasks 13–14.
- Employee dashboard, controls, history, settings, vocabulary exchange, and reports: Tasks 15–16.
- Windows packaging, scan-only, simulation, pilot thresholds, and release stop gates: Tasks 17–18.

No approved design requirement is intentionally deferred outside this plan.

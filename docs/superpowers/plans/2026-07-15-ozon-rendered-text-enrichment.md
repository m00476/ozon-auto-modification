# Ozon Rendered Text Enrichment Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Enrich one-page Ozon API errors with the correct rendered title and category for every expected offer, finish successful run history correctly, reset the invalid 839 pilot data from a backup, and rerun one supervised read-only scan.

**Architecture:** A browser-only collector scrolls the existing Ozon virtual list in bounded 200-pixel steps and returns an exact offer-to-text mapping. `ProductScanner` buffers each API page, validates company and offer uniqueness, requires complete rendered coverage before yielding any error, and overlays only title/category. The existing scan runner, repositories, title classifier, request transport, and write-operation gates remain unchanged.

**Tech Stack:** Python 3.12, Playwright async API/CDP, pytest/pytest-asyncio, SQLite, FastAPI.

---

## File structure

- Create `src/ozon_repair/browser/rendered_products.py`: rendered text value object, bounded virtual-list collector, and collection errors.
- Create `tests/unit/test_rendered_products.py`: complete coverage, scrolling, conflict, missing, invalid input, and scroll restoration tests.
- Modify `src/ozon_repair/ozon/scanner.py`: buffer a page and apply exact rendered-text coverage before yielding.
- Modify `tests/unit/test_scanner.py`: rendered overlay and fail-before-yield tests.
- Modify `src/ozon_repair/web/services.py`: inject the real DOM collector into production one-page scans.
- Modify `tests/unit/test_live_scan_service.py`: inject a collector spy and verify the production service uses enriched text.
- Modify `src/ozon_repair/main.py`: finish successful runs before returning the scan result.
- Modify `tests/integration/test_web_routes.py`: prove successful scan response and `runs.result='succeeded'`.
- Modify `docs/model-collaboration/conversations/2026-07-14-live-scan-verification-runbook.md`: require exact DOM coverage and correct-text sampling.

### Task 1: Bounded rendered product collector

**Files:**
- Create: `src/ozon_repair/browser/rendered_products.py`
- Create: `tests/unit/test_rendered_products.py`

- [ ] **Step 1: Write failing collector tests**

Create a `FakePage` whose `evaluate()` returns successive DOM snapshots and scroll metrics, records
`window.scrollTo(0, 0)` and `window.scrollBy(0, 200)`, and whose `wait_for_timeout()` records 100 ms.

The primary test supplies expected offers `offer-1`, `offer-2`, and `offer-3`; the first DOM snapshot
contains offers 1 and 2, and the second contains offers 2 and 3. Assert:

```python
collector = RenderedProductTextCollector(page)
result = await collector.collect(["offer-1", "offer-2", "offer-3"])

assert result == {
    "offer-1": RenderedProductText("Название 1", "类目一"),
    "offer-2": RenderedProductText("Название 2", "类目二"),
    "offer-3": RenderedProductText("Название 3", "类目三"),
}
assert page.scroll_steps == [200]
assert page.waits == [100]
assert page.scroll_to_top_calls == 2
```

Add tests that reject an empty expected list, more than 100 offers, duplicate offers, missing coverage at
the bottom, empty title/category, and conflicting values for the same offer. Every failure test must assert
the page was restored to the top.

- [ ] **Step 2: Run the collector test and verify RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_rendered_products.py -q -p no:cacheprovider
```

Expected: collection fails because `ozon_repair.browser.rendered_products` does not exist.

- [ ] **Step 3: Implement the value object and collector**

Implement these public types:

```python
@dataclass(frozen=True)
class RenderedProductText:
    current_name: str
    chinese_category: str


class RenderedProductCollectionError(RuntimeError):
    pass


class RenderedProductTextCollector:
    def __init__(
        self,
        page: Any,
        *,
        scroll_step: int = 200,
        wait_ms: int = 100,
        max_rounds: int = 200,
        max_stagnant_rounds: int = 5,
    ) -> None:
        self._page = page
        self._scroll_step = scroll_step
        self._wait_ms = wait_ms
        self._max_rounds = max_rounds
        self._max_stagnant_rounds = max_stagnant_rounds

    async def collect(
        self, expected_offer_ids: Sequence[str]
    ) -> dict[str, RenderedProductText]:
        return await self._collect_validated(expected_offer_ids)
```

`collect()` must validate input length `1..100`, non-empty values, and uniqueness. It scrolls to the top,
passes only the expected offer list to one fixed JavaScript collector, merges snapshots, rejects unexpected
offers and conflicts, and returns only when the collected key set equals the expected set. In a `finally`
block it always executes `window.scrollTo(0, 0)`.

The JavaScript collector must:

1. build a `Set` from the expected offers;
2. inspect `span` elements whose trimmed text exactly belongs to that set;
3. climb ancestors until the row lines contain the exact offer, the confirmed Chinese marker
   `SKU未创建`, and two following non-empty fields;
4. return `{offer: {current_name, chinese_category}}` for the current virtualized viewport only.

After an incomplete snapshot, read `{y, height, viewport}`. If at the bottom for five stagnant rounds,
raise `RenderedProductCollectionError("rendered Ozon products did not cover the API page")`. Otherwise
execute `window.scrollBy(0, 200)` and wait 100 ms. Exceeding 200 rounds raises the same safe error.

- [ ] **Step 4: Run focused tests and static checks**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_rendered_products.py -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m ruff check src\ozon_repair\browser\rendered_products.py tests\unit\test_rendered_products.py
```

Expected: all collector tests pass and Ruff reports no findings.

- [ ] **Step 5: Commit Task 1**

```powershell
git add src/ozon_repair/browser/rendered_products.py tests/unit/test_rendered_products.py
git commit -m "feat: collect rendered Ozon product text"
```

### Task 2: Fail-closed scanner enrichment

**Files:**
- Modify: `src/ozon_repair/ozon/scanner.py`
- Modify: `tests/unit/test_scanner.py`

- [ ] **Step 1: Write failing scanner enrichment tests**

Create a collector spy with `collect(offer_ids)` that returns:

```python
{
    "offer-1": RenderedProductText(
        current_name="Правильное русское название",
        chinese_category="正确中文类目",
    )
}
```

Queue `list_by_filter_page_1.json`, construct
`ProductScanner(fake_transport, max_pages=1, rendered_text_collector=collector)`, and assert the yielded
error uses the rendered title/category while preserving item ID, offer ID, error code, and attribute ID.

Add a scanner test where the collector returns an empty mapping. Iterate the async generator and assert
`RenderedProductCollectionError` is raised before the first item is yielded. Add a duplicate-offer API
fixture inline and assert the collector is never called.

- [ ] **Step 2: Run focused scanner tests and verify RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_scanner.py -q -p no:cacheprovider
```

Expected: failure because `ProductScanner` does not accept `rendered_text_collector`.

- [ ] **Step 3: Implement page buffering and enrichment**

Add a protocol:

```python
class RenderedTextCollector(Protocol):
    async def collect(
        self, expected_offer_ids: Sequence[str]
    ) -> Mapping[str, RenderedProductText]:
        """Return exact rendered text for every expected offer."""
```

Add optional constructor argument `rendered_text_collector`. For every non-empty API page:

1. convert `products` to a list;
2. validate every product company before any yield;
3. extract non-empty offer IDs and reject duplicates with
   `RenderedProductCollectionError("Ozon API page contained invalid offer IDs")`;
4. when a collector exists, await it and require exact key-set equality;
5. only after validation, parse each product and overlay `part_item.name` and category with the mapped
   `RenderedProductText` values;
6. preserve existing no-collector behavior for fixture and contract tests.

- [ ] **Step 4: Run scanner regression tests**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_scanner.py tests\unit\test_scan_runner.py -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m ruff check src\ozon_repair\ozon\scanner.py tests\unit\test_scanner.py
```

Expected: all scanner and runner tests pass.

- [ ] **Step 5: Commit Task 2**

```powershell
git add src/ozon_repair/ozon/scanner.py tests/unit/test_scanner.py
git commit -m "feat: enrich scanned products from rendered text"
```

### Task 3: Production service wiring

**Files:**
- Modify: `src/ozon_repair/web/services.py`
- Modify: `tests/unit/test_live_scan_service.py`

- [ ] **Step 1: Add a failing service test**

Add `CollectorSpy` and `CollectorFactorySpy`. The factory records the page and returns a mapping for the
fixture offer `offer-1` with correct rendered values. Inject the factory into `LocalScanControlService`, run
the existing real read-only pipeline test, then query `product_errors` and assert:

```python
row = connection.execute(
    "SELECT current_name, chinese_category FROM product_errors LIMIT 1"
).fetchone()
assert tuple(row) == ("Правильное название", "正确类目")
assert collector_factory.pages == [service_deps.page]
assert collector.offer_calls == [["offer-1"]]
```

- [ ] **Step 2: Run the service test and verify RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_live_scan_service.py -q -p no:cacheprovider
```

Expected: failure because `LocalScanControlService` does not accept a collector factory.

- [ ] **Step 3: Wire the collector into production scans**

Add a dataclass field:

```python
rendered_collector_factory: Callable[[object], RenderedTextCollector] = (
    RenderedProductTextCollector
)
```

In `_scan_with_retry()`, construct the scanner as:

```python
ProductScanner(
    PageFetchTransport(page),
    max_pages=1,
    rendered_text_collector=self.rendered_collector_factory(page),
)
```

Do not change retries, repositories, classifier, login checks, observer order, or formal-mode guards.

- [ ] **Step 4: Run service and safety tests**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_live_scan_service.py tests\unit\test_safety.py tests\integration\test_live_scan_path.py -q -p no:cacheprovider
```

Expected: all pass; existing zero-call safety assertions remain intact.

- [ ] **Step 5: Commit Task 3**

```powershell
git add src/ozon_repair/web/services.py tests/unit/test_live_scan_service.py
git commit -m "feat: require rendered text in live scans"
```

### Task 4: Successful run finalization

**Files:**
- Modify: `src/ozon_repair/main.py`
- Modify: `tests/integration/test_web_routes.py`

- [ ] **Step 1: Write a failing successful-history test**

Use `FormalActionSpy` as the injected control, post one manual scan with explicit account/shop, and assert:

```python
assert response.status_code == 200
assert response.json() == {"state": "scan"}
assert client.get("/api/history").json()[0]["result"] == "succeeded"
```

- [ ] **Step 2: Run the test and verify RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\integration\test_web_routes.py -q -p no:cacheprovider
```

Expected: the new assertion fails because the run result is null.

- [ ] **Step 3: Fix the control-flow return**

In `scheduled_run()`, assign the callable or service result to `result` inside `try`; do not return there.
After the exception handlers, call `finish_run(run_id, "succeeded")` and then return `result`. Preserve
failure redaction and cancellation behavior exactly.

- [ ] **Step 4: Run full local verification**

```powershell
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m ruff check src tests
.\.venv\Scripts\python.exe -m compileall -q src tests
git diff --check
```

Expected: full suite passes with only the existing opt-in real-profile skip and known FastAPI warning;
Ruff, compileall, and diff check pass.

- [ ] **Step 5: Commit Task 4**

```powershell
git add src/ozon_repair/main.py tests/integration/test_web_routes.py
git commit -m "fix: finalize successful manual scans"
```

### Task 5: Runbook, backup, reset, and final 839 scan

**Files:**
- Modify: `docs/model-collaboration/conversations/2026-07-14-live-scan-verification-runbook.md`
- Runtime database: `data/live-pilot-2026-07-15-03/repair.sqlite3`

- [ ] **Step 1: Update and commit the runbook**

Document exact offer-set coverage, 200-pixel bounded scrolling, fail-before-persistence, correct-text sampling,
and successful history requirements. Commit:

```powershell
git add docs/model-collaboration/conversations/2026-07-14-live-scan-verification-runbook.md
git commit -m "docs: require rendered text scan coverage"
```

- [ ] **Step 2: Stop the pilot cleanly**

Close only the Chrome and Python processes whose command lines contain the exact pilot data/profile path.
Request normal Chrome window closure first, then verify port 8765 is no longer listening.

- [ ] **Step 3: Back up and reset only the pilot scan data**

Resolve all paths inside `data/live-pilot-2026-07-15-03`. Copy `repair.sqlite3` to
`repair.before-rendered-reset-<timestamp>.sqlite3`. Open an explicit SQLite transaction and execute in order:

```sql
DELETE FROM repair_tasks WHERE shop_id = 1;
DELETE FROM product_errors WHERE shop_id = 1;
DELETE FROM runs WHERE id IN (1, 2);
```

Require deleted counts 64, 100, and 2 respectively. Roll back on any mismatch. Preserve accounts, shops,
translations, active Chrome profile, and the Playwright profile backup. Reopen the database read-only and
require runs/errors/tasks counts all equal 0.

- [ ] **Step 4: Start the updated app and pass pre-scan gates**

Start the localhost app against the same pilot data directory, initialize account 1, require login status
`authenticated`, confirm the visible page is still Ozon-839, and verify the Chrome main process has only the
three approved native arguments with no Playwright bulk flags.

- [ ] **Step 5: Execute one final read-only scan**

Call `POST /api/control/scan` exactly once with:

```json
{"mode":"scan","account_id":1,"shop_id":1}
```

Do not retry automatically. Require HTTP 200, `products_seen <= 100`, and the newest run history result
`succeeded`.

- [ ] **Step 6: Verify correct data and zero mutations**

Require product error count 100, task count equal the returned `tasks_created`, translation count 0,
`proposed_name IS NOT NULL` count 0, `submitted_at IS NOT NULL` count 0, and `attempts > 0` count 0. Sample
three records and compare offer ID, Russian title, and Chinese category to the rendered page. Reject any
sample containing the previously observed mixed CJK obfuscation pattern.

- [ ] **Step 7: Shut down and preserve evidence**

Close the managed pilot Chrome and local server, retain the active login profile, old Playwright profile
backup, SQLite pre-reset backup, and final database. Do not push the repository remotely.

## Plan self-review

- Spec coverage: exact DOM coverage, virtual scrolling, fail-before-yield, production injection, successful
  run history, backup/reset, final scan, correct-text sampling, and zero-mutation evidence are all covered.
- Placeholder scan: clean; all implementation, failure, verification, and reset steps are explicit.
- Type consistency: the collector returns `Mapping[str, RenderedProductText]`; the scanner protocol and
  production factory use the same type and field names.
- Scope: only title/category enrichment and run finalization are added; error classification, translation,
  repair, submission, scheduling, and pagination semantics are unchanged.

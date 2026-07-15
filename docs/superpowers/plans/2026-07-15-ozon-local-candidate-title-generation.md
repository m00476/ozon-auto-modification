# Ozon Local Candidate Title Generation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Import the nine approved Chinese-to-Russian vocabulary entries and atomically generate local, review-pending candidate titles for the 64 existing Ozon-839 title tasks without starting Chrome or calling any external translation or Ozon API.

**Architecture:** A versioned in-code manual vocabulary is validated by a candidate-generation service. A repository performs strict vocabulary insertion and task candidate updates in one SQLite transaction, while FastAPI exposes explicit target-scoped generation and preview routes. The UI shows grouped and per-product candidate comparisons, but no approval or submission action.

**Tech Stack:** Python 3.12, SQLite, FastAPI, Pydantic, vanilla JavaScript, pytest, Ruff

---

## File structure

- Create `src/ozon_repair/candidates/__init__.py`: candidate package boundary.
- Create `src/ozon_repair/candidates/manual_vocabulary.py`: immutable versioned nine-entry vocabulary.
- Create `src/ozon_repair/candidates/service.py`: candidate-generation orchestration.
- Create `src/ozon_repair/repositories/candidates.py`: atomic preflight, task updates, and preview reads.
- Modify `src/ozon_repair/repositories/translations.py`: strict batch vocabulary insertion on a caller-owned transaction.
- Modify `src/ozon_repair/main.py` and `src/ozon_repair/web/services.py`: production wiring and candidate routes.
- Modify `src/ozon_repair/web/templates/index.html`, `static/app.js`, and `static/styles.css`: local preview UI.
- Create focused unit and integration tests for vocabulary, repository, service, routes, and UI.
- Create `docs/model-collaboration/conversations/2026-07-15-candidate-generation-runbook.md`.

## Task 1: Define the approved manual vocabulary

**Files:**
- Create: `src/ozon_repair/candidates/__init__.py`
- Create: `src/ozon_repair/candidates/manual_vocabulary.py`
- Create: `tests/unit/test_manual_vocabulary.py`

- [ ] **Step 1: Write the failing exact-vocabulary test**

```python
from ozon_repair.candidates.manual_vocabulary import VERSION, entries


def test_manual_vocabulary_contains_the_nine_approved_entries() -> None:
    assert VERSION == "manual-2026-07-15-v1"
    assert entries() == {
        "圣诞装饰品": "Рождественские украшения",
        "汽车贴纸": "Автомобильные наклейки",
        "袖珍钥匙扣": "Миниатюрные брелоки",
        "汽车专用工具": "Специальные автомобильные инструменты",
        "钱包": "Кошельки",
        "铅笔盒": "Пеналы",
        "宠物玩具": "Игрушки для домашних животных",
        "工具箱": "Ящики для инструментов",
        "按摩配件": "Аксессуары для массажа",
    }
```

- [ ] **Step 2: Run the test and verify RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_manual_vocabulary.py -q -p no:cacheprovider
```

Expected: collection fails because `ozon_repair.candidates.manual_vocabulary` does not exist.

- [ ] **Step 3: Implement the immutable vocabulary**

```python
"""Human-approved Chinese category to Russian title vocabulary."""

from types import MappingProxyType

VERSION = "manual-2026-07-15-v1"
_ENTRIES = MappingProxyType(
    {
        "圣诞装饰品": "Рождественские украшения",
        "汽车贴纸": "Автомобильные наклейки",
        "袖珍钥匙扣": "Миниатюрные брелоки",
        "汽车专用工具": "Специальные автомобильные инструменты",
        "钱包": "Кошельки",
        "铅笔盒": "Пеналы",
        "宠物玩具": "Игрушки для домашних животных",
        "工具箱": "Ящики для инструментов",
        "按摩配件": "Аксессуары для массажа",
    }
)


def entries() -> dict[str, str]:
    return dict(_ENTRIES)
```

Add only a package docstring to `src/ozon_repair/candidates/__init__.py`.

- [ ] **Step 4: Verify GREEN and commit**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_manual_vocabulary.py -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m ruff check src\ozon_repair\candidates tests\unit\test_manual_vocabulary.py
git add src/ozon_repair/candidates tests/unit/test_manual_vocabulary.py
git commit -m "feat: add approved Ozon title vocabulary"
```

Expected: 1 test passes and Ruff is clean before the commit.

## Task 2: Add strict transactional vocabulary persistence

**Files:**
- Modify: `src/ozon_repair/repositories/translations.py`
- Modify: `tests/unit/test_translation_service.py`

- [ ] **Step 1: Write failing strict-batch tests**

```python
def test_strict_batch_approval_is_idempotent_and_returns_ids() -> None:
    connection = sqlite3.connect(":memory:")
    migrate(connection)
    repository = TranslationRepository(lambda: connection)
    with connection:
        first = repository.approve_batch_strict(
            {"钱包": "Кошельки", "铅笔盒": "Пеналы"},
            vocabulary_version="manual-v1",
            connection=connection,
        )
        second = repository.approve_batch_strict(
            {"钱包": "Кошельки", "铅笔盒": "Пеналы"},
            vocabulary_version="manual-v1",
            connection=connection,
        )
    assert first == second
    assert set(first) == {"钱包", "铅笔盒"}
    assert connection.execute("SELECT count(*) FROM translations").fetchone()[0] == 2


def test_strict_batch_approval_rejects_existing_conflict() -> None:
    connection = sqlite3.connect(":memory:")
    migrate(connection)
    repository = TranslationRepository(lambda: connection)
    repository.approve("钱包", "Кошелек", vocabulary_version="old-v1")
    with pytest.raises(VocabularyConflict, match="钱包"):
        with connection:
            repository.approve_batch_strict(
                {"钱包": "Кошельки", "铅笔盒": "Пеналы"},
                vocabulary_version="manual-v1",
                connection=connection,
            )
    assert connection.execute("SELECT count(*) FROM translations").fetchone()[0] == 1
```

- [ ] **Step 2: Run tests and verify RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_translation_service.py -q -p no:cacheprovider -k "strict_batch"
```

Expected: failures because `VocabularyConflict` and `approve_batch_strict` do not exist.

- [ ] **Step 3: Implement strict batch approval**

Add `VocabularyConflict(ValueError)`. Implement `approve_batch_strict(entries, vocabulary_version, connection)` so it sorts keys, pre-reads every existing row, accepts only an exact Russian/source/approval/version match, raises before inserting on any conflict, inserts missing rows with one UTC timestamp, does not commit or close the caller-owned connection, and returns `{normalized_chinese: translation_id}`. Use ordinary `INSERT`, never overwrite-capable upsert.

- [ ] **Step 4: Verify GREEN and commit**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_translation_service.py tests\unit\test_translation_providers.py -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m ruff check src\ozon_repair\repositories\translations.py tests\unit\test_translation_service.py
git add src/ozon_repair/repositories/translations.py tests/unit/test_translation_service.py
git commit -m "feat: add strict vocabulary batch approval"
```

## Task 3: Generate candidates atomically and idempotently

**Files:**
- Create: `src/ozon_repair/repositories/candidates.py`
- Create: `src/ozon_repair/candidates/service.py`
- Create: `tests/unit/test_candidate_repository.py`
- Create: `tests/unit/test_candidate_service.py`

- [ ] **Step 1: Write failing repository happy-path and idempotency tests**

Build a migrated temporary database with one enabled account, one enabled shop, two `discovered` tasks, matching product errors for `钱包` and `铅笔盒`, plus a second-shop sentinel. Assert:

```python
result = repository.generate(
    ScanTarget(account_id=1, shop_id=1),
    {"钱包": "Кошельки", "铅笔盒": "Пеналы"},
    vocabulary_version="manual-v1",
)
assert result == CandidateGenerationResult(categories=2, tasks=2, created=2, reused=0)
assert connection.execute(
    "SELECT count(*) FROM repair_tasks WHERE status='awaiting_translation'"
).fetchone()[0] == 2
assert connection.execute(
    "SELECT count(*) FROM repair_tasks WHERE proposed_name IS NOT NULL "
    "AND translation_id IS NOT NULL"
).fetchone()[0] == 2
assert connection.execute(
    "SELECT count(*) FROM repair_tasks WHERE attempts>0 OR submitted_at IS NOT NULL"
).fetchone()[0] == 0

second = repository.generate(
    ScanTarget(account_id=1, shop_id=1),
    {"钱包": "Кошельки", "铅笔盒": "Пеналы"},
    vocabulary_version="manual-v1",
)
assert second == CandidateGenerationResult(categories=2, tasks=2, created=0, reused=2)
```

- [ ] **Step 2: Run tests and verify RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_candidate_repository.py -q -p no:cacheprovider
```

Expected: collection fails because the candidate repository does not exist.

- [ ] **Step 3: Implement the happy path**

Define immutable `CandidateGenerationResult(categories, tasks, created, reused)` and `CandidateGenerationConflict(ValueError)`. `CandidateRepository.generate()` must open one connection/transaction, verify the enabled account-shop pair, load only `discovered` and `awaiting_translation` tasks for the selected shop, join snapshots by `(shop_id, item_id)`, preflight all rows, call `TranslationRepository.approve_batch_strict` on the same connection, and update only selected task IDs.

For `discovered`, require empty candidate fields, then set `proposed_name`, `translation_id`, `status='awaiting_translation'`, and `updated_at`. For `awaiting_translation`, require an exact stored candidate/translation match and count it as reused without updating. Use `transition(TaskStatus.DISCOVERED, TaskStatus.AWAITING_TRANSLATION)` rather than duplicating transition rules.

- [ ] **Step 4: Write failing rollback and isolation tests**

Add one test per case: disabled account, disabled shop, cross-account shop, no eligible tasks, missing vocabulary, inconsistent snapshots, existing proposed-title conflict, existing translation conflict, Chinese candidate, and candidate without Cyrillic. Capture ordered `translations` and `repair_tasks` rows before each call and assert byte-for-byte-equivalent query results after each exception.

- [ ] **Step 5: Implement complete preflight validation**

Normalize sources with `normalize_chinese`, validate candidates with `validate_russian`, require at least one `\u0400-\u04ff` character, and group snapshots by task ID. Multiple rows are allowed only when current title and normalized category are identical. All validation must finish before vocabulary insertion or task update.

- [ ] **Step 6: Add the service and preview boundary test-first**

Write a failing test for:

```python
service = CandidateGenerationService(repository=repository)
assert service.generate(ScanTarget(1, 1)).tasks == 2
preview = service.preview(ScanTarget(1, 1))
assert preview["notice"] == "尚未批准提交"
assert preview["vocabulary_version"] == "manual-2026-07-15-v1"
assert preview["summary"][0]["task_count"] == 1
assert preview["tasks"][0]["status"] == "awaiting_translation"
```

Implement the service to pass `manual_vocabulary.entries()` and `VERSION` to the repository. Preview rows contain only task ID, item ID, current title, Chinese category, candidate title, status, grouped count, and vocabulary version, constrained by the explicit target.

- [ ] **Step 7: Verify focused tests and commit**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_candidate_repository.py tests\unit\test_candidate_service.py tests\unit\test_translation_service.py tests\unit\test_state_machine.py -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m ruff check src\ozon_repair\candidates src\ozon_repair\repositories tests\unit\test_candidate_repository.py tests\unit\test_candidate_service.py
git add src/ozon_repair/candidates src/ozon_repair/repositories/candidates.py tests/unit/test_candidate_repository.py tests/unit/test_candidate_service.py
git commit -m "feat: generate local Ozon title candidates"
```

## Task 4: Add explicit local routes and run history

**Files:**
- Modify: `src/ozon_repair/web/services.py`
- Modify: `src/ozon_repair/main.py`
- Create: `tests/integration/test_candidate_routes.py`

- [ ] **Step 1: Write failing route tests**

Use `TestClient` with an injected candidate spy and assert:

```python
response = client.post(
    "/api/control/candidates",
    headers={"X-CSRF-Token": app.state.csrf_token},
    json={"mode": "candidate", "account_id": 1, "shop_id": 1},
)
assert response.status_code == 200
assert response.json()["tasks"] == 64
assert spy.targets == [ScanTarget(1, 1)]
history = client.get("/api/history").json()
assert history[0]["mode"] == "candidate_generation"
assert history[0]["result"] == "succeeded"
assert history[0]["ended_at"] is not None
```

Also test: missing IDs return 422, wrong mode returns 422, missing CSRF returns 403, a generation conflict returns safe JSON 409 plus a failed run record, and `GET /api/candidates?account_id=1&shop_id=1` returns the spy preview.

- [ ] **Step 2: Run tests and verify RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\integration\test_candidate_routes.py -q -p no:cacheprovider
```

Expected: candidate routes return 404.

- [ ] **Step 3: Implement dependency wiring and routes**

Add a `CandidateService` protocol with synchronous `generate(target)` and `preview(target)` methods. Add `candidates: CandidateService | None` to `AppDependencies` and wire `CandidateGenerationService(CandidateRepository(factory))` in `build_production_dependencies`.

Define:

```python
class CandidateRequest(BaseModel):
    mode: Literal["candidate"]
    account_id: int = Field(ge=1)
    shop_id: int = Field(ge=1)
```

Implement explicit POST and GET routes before the generic control route. The POST begins a `candidate_generation` run, calls the candidate service, finalizes success before returning `asdict(result)`, and finalizes a redacted failure before re-raising. Map `CandidateGenerationConflict`, `VocabularyConflict`, and invalid enabled account-shop pairs to JSON 409. Do not add candidate generation to `AccountRunner`, `LocalScanControlService`, browser lifespan, or the formal/repair/submit route.

- [ ] **Step 4: Prove zero external capability calls**

Add a route integration test where browser, Ozon transport, DeepL, and Google spies raise if constructed or invoked. Execute candidate generation using only the database-backed candidate dependency and assert all external counters remain zero.

- [ ] **Step 5: Verify and commit**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\integration\test_candidate_routes.py tests\integration\test_web_routes.py tests\integration\test_live_scan_path.py tests\unit\test_safety.py -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m ruff check src\ozon_repair\main.py src\ozon_repair\web\services.py tests\integration\test_candidate_routes.py
git add src/ozon_repair/main.py src/ozon_repair/web/services.py tests/integration/test_candidate_routes.py
git commit -m "feat: expose local candidate generation"
```

## Task 5: Add grouped and per-product preview UI

**Files:**
- Modify: `src/ozon_repair/web/templates/index.html`
- Modify: `src/ozon_repair/web/static/app.js`
- Modify: `src/ozon_repair/web/static/styles.css`
- Modify: `tests/integration/test_dashboard_contract.py`

- [ ] **Step 1: Write the failing dashboard contract**

```python
assert 'data-control="candidates"' in response.text
assert 'id="candidate-summary"' in response.text
assert 'id="candidate-tasks"' in response.text
assert "生成候选标题" in response.text
assert "尚未批准提交" in response.text
assert "批准提交" not in response.text
```

- [ ] **Step 2: Run the test and verify RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\integration\test_dashboard_contract.py -q -p no:cacheprovider
```

Expected: candidate controls and preview containers are absent.

- [ ] **Step 3: Implement safe preview rendering**

Add “生成候选标题” beside the scan button. Reuse the explicit account/shop selectors. After successful POST, fetch the target-scoped preview and render one grouped table (Chinese category, candidate, count, version) and one task table (task ID, item ID, current title, Chinese category, candidate, status). Keep `尚未批准提交` visible.

Create DOM cells with `document.createElement` and set all database/platform content through `textContent`; do not interpolate it into `innerHTML`. Do not add approval, ready, repair, submit, login, or browser behavior.

- [ ] **Step 4: Verify and commit**

```powershell
.\.venv\Scripts\python.exe -m pytest tests\integration\test_dashboard_contract.py tests\integration\test_candidate_routes.py -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m ruff check src tests
git add src/ozon_repair/web/templates/index.html src/ozon_repair/web/static/app.js src/ozon_repair/web/static/styles.css tests/integration/test_dashboard_contract.py
git commit -m "feat: preview local Ozon title candidates"
```

## Task 6: Document, verify, back up, and run on real 839 data

**Files:**
- Create: `docs/model-collaboration/conversations/2026-07-15-candidate-generation-runbook.md`
- Runtime data only: `data/live-pilot-2026-07-15-03/repair.sqlite3`

- [ ] **Step 1: Write the runbook**

Document exact gates: full tests/Ruff/compileall/diff check; zero 8765 and pilot Chrome processes; preflight counts of 64 discovered tasks, 0 translations, 0 proposed names, 0 attempts, 0 submissions; stopped-service timestamped database copy; equal byte count and SHA-256; one explicit candidate POST; expected postflight counts; runtime shutdown; no remote push.

- [ ] **Step 2: Run fresh full verification**

```powershell
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m ruff check src tests
.\.venv\Scripts\python.exe -m compileall -q src tests
git diff --check
git status --short
```

Expected: tests pass, quality commands exit 0, and only the runbook is uncommitted.

- [ ] **Step 3: Commit the runbook**

```powershell
git add docs/model-collaboration/conversations/2026-07-15-candidate-generation-runbook.md
git commit -m "docs: add local candidate generation gate"
```

- [ ] **Step 4: Back up the real database**

Use read-only SQLite queries to require exactly:

```text
discovered_tasks=64
translations=0
proposed_names=0
attempts_gt_zero=0
submitted=0
```

Stop exact processes scoped by port 8765 and command lines containing `live-pilot-2026-07-15-03`. Copy `repair.sqlite3` to `repair.before-candidates-<timestamp>.sqlite3` and require equal bytes and SHA-256. Abort on any mismatch.

- [ ] **Step 5: Execute exactly one real local request**

Start the updated localhost service hidden without calling login initialize/reverify. Extract the CSRF token from `/` and POST:

```json
{"mode":"candidate","account_id":1,"shop_id":1}
```

Expected:

```json
{"categories":9,"tasks":64,"created":64,"reused":0}
```

- [ ] **Step 6: Verify data and zero external effects**

Require:

```text
approved_vocabulary=9
vocabulary_version=manual-2026-07-15-v1
tasks_with_candidate=64
awaiting_translation=64
ready=0
attempts_gt_zero=0
submitted=0
candidate_run_result=succeeded
```

Compare all nine vocabulary pairs exactly to Task 1. Group task candidates and require counts `40, 6, 5, 4, 3, 3, 1, 1, 1`. Confirm no pilot Chrome process was created and logs contain none of `deepl`, `googleapis`, `item/update`, `draft_storage/complete`, `/repair`, or `/submit`.

- [ ] **Step 7: Stop runtime and perform final verification**

Stop the exact localhost server and require zero port-8765 listeners and zero pilot Chrome processes. Run:

```powershell
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
.\.venv\Scripts\python.exe -m ruff check src tests
.\.venv\Scripts\python.exe -m compileall -q src tests
git diff --check
git status --porcelain=v1
```

Expected: full verification passes and the Git worktree is clean. Do not push.

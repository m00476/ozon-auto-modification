# Ozon Candidate Batch Review Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a local, audited 11-sample review gate that atomically promotes one unchanged candidate batch from `awaiting_translation` to `ready` without calling Ozon or any external service.

**Architecture:** A versioned SQLite migration adds review batch and sample tables. A dedicated review repository validates target-scoped candidate snapshots, derives a deterministic sample and SHA-256 digest, and performs idempotent approval in one `BEGIN IMMEDIATE` transaction. FastAPI exposes explicit prepare/get/approve routes, while the existing local dashboard requires all sample checkboxes, a reviewer identity, and a second confirmation before approval.

**Tech Stack:** Python 3.12, SQLite, FastAPI, Pydantic, vanilla JavaScript/CSS, Playwright, pytest, Ruff.

---

## File map

- Create `src/ozon_repair/reviews/__init__.py`: review package marker.
- Create `src/ozon_repair/reviews/service.py`: immutable result types, conflict type, repository protocol, and service facade.
- Create `src/ozon_repair/repositories/reviews.py`: target validation, snapshot audit, digest, sampling, prepare/get, and atomic approval.
- Modify `src/ozon_repair/db.py`: incremental schema version 2 migration.
- Modify `src/ozon_repair/main.py`: request models, production wiring, safe exception mapping, and review routes.
- Modify `src/ozon_repair/web/services.py`: `ReviewService` protocol.
- Modify `src/ozon_repair/web/templates/index.html`: review section and controls.
- Modify `src/ozon_repair/web/static/app.js`: target-bound review state, safe rendering, local reviewer storage, and double confirmation.
- Modify `src/ozon_repair/web/static/styles.css`: review table and confirmation controls.
- Create `tests/unit/test_candidate_review_repository.py`: repository, digest, sample, transaction, idempotency, and isolation tests.
- Create `tests/unit/test_candidate_review_service.py`: facade forwarding tests.
- Modify `tests/unit/test_db.py`: migration 1 → 2 and idempotency tests.
- Create `tests/integration/test_candidate_review_routes.py`: API contract, run history, CSRF, and zero-call tests.
- Create `tests/integration/test_candidate_review_ui.py`: real local Chrome DOM behavior, XSS, and race tests.
- Modify `tests/integration/test_dashboard_contract.py`: static safety contract.
- Create `docs/model-collaboration/conversations/2026-07-15-candidate-review-runbook.md`: stopped-service backup and real 839 prepare-only gate.

## Task 1: Add an incremental review schema migration

**Files:**
- Modify: `src/ozon_repair/db.py`
- Modify: `tests/unit/test_db.py`

- [ ] **Step 1: Write failing migration tests**

Add tests that create a version-1 database with existing account/shop/task rows, run `migrate()`, and assert the original rows remain plus both new tables exist. Also call `migrate()` twice and compare table/index definitions.

```python
def test_migrate_v1_adds_candidate_review_tables_without_data_loss(tmp_path):
    connection = sqlite3.connect(tmp_path / "review.sqlite3")
    migrate(connection)
    connection.execute("DROP TABLE IF EXISTS candidate_review_samples")
    connection.execute("DROP TABLE IF EXISTS candidate_review_batches")
    connection.execute("PRAGMA user_version=1")
    connection.execute(
        """INSERT INTO accounts(
               id, account_code, email_hint, user_data_dir, status, enabled, created_at
           ) VALUES (1, 'account-1', 'masked@example.test', 'profiles/account-1',
                     'authenticated', 1, '2026-07-15T00:00:00+00:00')"""
    )
    connection.execute(
        """INSERT INTO shops(id, account_id, company_id, display_name, enabled)
           VALUES (10, 1, 'company-10', 'shop-10', 1)"""
    )
    connection.commit()

    migrate(connection)

    assert connection.execute("PRAGMA user_version").fetchone()[0] == 2
    names = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    assert {"candidate_review_batches", "candidate_review_samples"} <= names
    assert connection.execute("SELECT count(*) FROM accounts").fetchone()[0] == 1


def test_migrate_v2_is_idempotent(tmp_path):
    connection = sqlite3.connect(tmp_path / "review.sqlite3")
    migrate(connection)
    before = connection.execute(
        "SELECT type, name, sql FROM sqlite_master "
        "WHERE name LIKE 'candidate_review_%' ORDER BY type, name"
    ).fetchall()
    migrate(connection)
    assert connection.execute(
        "SELECT type, name, sql FROM sqlite_master "
        "WHERE name LIKE 'candidate_review_%' ORDER BY type, name"
    ).fetchall() == before
```

- [ ] **Step 2: Run tests and verify RED**

Run:

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest tests\unit\test_db.py -q -p no:cacheprovider
```

Expected: failures because `migrate()` still stops at version 1 and the review tables do not exist.

- [ ] **Step 3: Implement schema version 2**

Change `migrate()` from one early return to ordered migrations. Preserve the existing version-1 script exactly, then add:

```sql
CREATE TABLE candidate_review_batches (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    shop_id INTEGER NOT NULL REFERENCES shops(id),
    vocabulary_version TEXT NOT NULL,
    sample_policy_version TEXT NOT NULL,
    task_count INTEGER NOT NULL CHECK(task_count > 0),
    candidate_digest TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending', 'approved')),
    reviewer_name TEXT,
    created_at TEXT NOT NULL,
    approved_at TEXT,
    UNIQUE(shop_id, candidate_digest, sample_policy_version)
);
CREATE INDEX candidate_review_batches_target_idx
    ON candidate_review_batches(account_id, shop_id, status);
CREATE TABLE candidate_review_samples (
    batch_id INTEGER NOT NULL REFERENCES candidate_review_batches(id) ON DELETE CASCADE,
    task_id INTEGER NOT NULL REFERENCES repair_tasks(id),
    sample_order INTEGER NOT NULL,
    chinese_category TEXT NOT NULL,
    current_name TEXT NOT NULL,
    proposed_name TEXT NOT NULL,
    confirmed_at TEXT,
    PRIMARY KEY(batch_id, task_id),
    UNIQUE(batch_id, sample_order)
);
PRAGMA user_version=2;
```

The migration must run in the caller connection and commit only after each complete migration script.

- [ ] **Step 4: Run focused and full database tests**

Run:

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest tests\unit\test_db.py tests\unit\test_repositories.py -q -p no:cacheprovider
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m ruff check src\ozon_repair\db.py tests\unit\test_db.py
```

Expected: all selected tests pass and Ruff exits 0.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/db.py tests/unit/test_db.py
git commit -m "feat: add candidate review schema"
```

## Task 2: Prepare deterministic review batches

**Files:**
- Create: `src/ozon_repair/reviews/__init__.py`
- Create: `src/ozon_repair/reviews/service.py`
- Create: `src/ozon_repair/repositories/reviews.py`
- Create: `tests/unit/test_candidate_review_service.py`
- Create: `tests/unit/test_candidate_review_repository.py`

- [ ] **Step 1: Write failing service and prepare tests**

Create fixtures with an enabled account/shop, approved translations, consistent product snapshots, and `awaiting_translation` tasks. Cover target rejection, incomplete translation chains, mixed vocabulary versions, deterministic order, digest changes, and batch reuse.

```python
def test_prepare_selects_one_per_category_and_spreads_christmas(review_db):
    seed_category(review_db, "钱包", task_ids=[5, 8])
    seed_category(review_db, "铅笔盒", task_ids=[11, 14])
    seed_category(review_db, "圣诞装饰品", task_ids=list(range(100, 140)))

    result = CandidateReviewRepository(review_db).prepare(ScanTarget(1, 10))

    assert result.task_count == 44
    assert [sample.task_id for sample in result.samples] == [100, 119, 139, 5, 11]
    assert result.sample_policy_version == "category-spread-v1"
    assert len(result.candidate_digest) == 64


def test_prepare_reuses_same_batch_and_invalidates_changed_snapshot(review_db):
    seed_reviewable_batch(review_db)
    repository = CandidateReviewRepository(review_db)
    first = repository.prepare(ScanTarget(1, 10))
    second = repository.prepare(ScanTarget(1, 10))
    assert second.batch_id == first.batch_id

    with review_db() as connection, connection:
        connection.execute(
            "UPDATE repair_tasks SET proposed_name='Изменено' WHERE id=1"
        )
    with pytest.raises(CandidateReviewConflict, match="translation"):
        repository.prepare(ScanTarget(1, 10))
```

Service forwarding:

```python
def test_review_service_forwards_explicit_target():
    repository = ReviewStoreSpy()
    target = ScanTarget(3, 7)
    CandidateReviewService(repository).prepare(target)
    assert repository.prepared == target
```

- [ ] **Step 2: Run tests and verify RED**

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest tests\unit\test_candidate_review_service.py tests\unit\test_candidate_review_repository.py -q -p no:cacheprovider
```

Expected: import failures because the review package and repository do not exist.

- [ ] **Step 3: Define focused immutable types**

In `reviews/service.py`, define:

```python
SAMPLE_POLICY_VERSION = "category-spread-v1"

class CandidateReviewConflict(ValueError):
    pass

@dataclass(frozen=True)
class ReviewSample:
    task_id: int
    item_id: str
    current_name: str
    chinese_category: str
    proposed_name: str
    sample_order: int
    confirmed_at: str | None

@dataclass(frozen=True)
class PreparedReview:
    batch_id: int
    status: str
    task_count: int
    vocabulary_version: str
    sample_policy_version: str
    candidate_digest: str
    reviewer_name: str | None
    approved_at: str | None
    samples: tuple[ReviewSample, ...]

class CandidateReviewStore(Protocol):
    def prepare(self, target: ScanTarget) -> PreparedReview: ...
    def get(self, target: ScanTarget, batch_id: int) -> PreparedReview: ...
```

`CandidateReviewService` only forwards these calls and later the approval call; it contains no SQL.

- [ ] **Step 4: Implement snapshot audit, digest, sampling, and prepare**

In `repositories/reviews.py`:

1. Validate the enabled account/shop pair with the same semantics as `CandidateRepository`.
2. In one connection and transaction, load every target task with status `awaiting_translation` ordered by task ID.
3. For every task, verify `proposed_name`, `translation_id`, approved vocabulary source, one non-empty vocabulary version, and exactly one normalized `(current_name, chinese_category)` snapshot.
4. Build a private frozen `_ReviewCandidate` record.
5. Encode the ordered list with canonical JSON (`ensure_ascii=False`, compact separators, stable key order) and hash its UTF-8 bytes with SHA-256. Never concatenate unescaped delimiters.
6. Select the first task per category; for `圣诞装饰品`, also select index `(len(group)-1)//2` and the last index, then deduplicate.
7. Reuse the unique matching batch or insert `pending` plus its sample rows.
8. Return samples by `sample_order`.

Use a caller clock (`Callable[[], datetime]`) defaulting to `datetime.now(UTC)` so timestamps are testable.

- [ ] **Step 5: Run focused tests and verify GREEN**

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest tests\unit\test_candidate_review_service.py tests\unit\test_candidate_review_repository.py -q -p no:cacheprovider
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m ruff check src\ozon_repair\reviews src\ozon_repair\repositories\reviews.py tests\unit\test_candidate_review_service.py tests\unit\test_candidate_review_repository.py
```

Expected: all tests pass.

- [ ] **Step 6: Commit**

```powershell
git add src/ozon_repair/reviews src/ozon_repair/repositories/reviews.py tests/unit/test_candidate_review_service.py tests/unit/test_candidate_review_repository.py
git commit -m "feat: prepare candidate review batches"
```

## Task 3: Approve one unchanged batch atomically

**Files:**
- Modify: `src/ozon_repair/reviews/service.py`
- Modify: `src/ozon_repair/repositories/reviews.py`
- Modify: `tests/unit/test_candidate_review_service.py`
- Modify: `tests/unit/test_candidate_review_repository.py`

- [ ] **Step 1: Write failing approval tests**

Cover successful transition, exact samples, reviewer normalization, no confirmation, candidate drift, incomplete samples, cross-target batch, rollback, concurrent writers, and idempotent retry.

```python
def test_approve_promotes_whole_unchanged_batch_and_records_audit(review_db):
    prepared = CandidateReviewRepository(review_db).prepare(ScanTarget(1, 10))
    sample_ids = tuple(sample.task_id for sample in prepared.samples)

    result = CandidateReviewRepository(review_db).approve(
        ScanTarget(1, 10),
        prepared.batch_id,
        reviewer_name="  员工-17  ",
        confirmed_sample_ids=sample_ids,
        confirmed=True,
    )

    assert result.status == "approved"
    assert result.approved_tasks == prepared.task_count
    assert result.reviewer_name == "员工-17"
    assert task_counts(review_db) == {
        "awaiting_translation": 0,
        "ready": prepared.task_count,
        "attempts_gt_zero": 0,
        "submitted": 0,
    }
    assert all(sample.confirmed_at == result.approved_at for sample in result.samples)


def test_approve_requires_exact_sample_set_without_writes(review_db):
    prepared = CandidateReviewRepository(review_db).prepare(ScanTarget(1, 10))
    valid = tuple(sample.task_id for sample in prepared.samples)
    invalid_sets = ((), valid[:-1], valid + (valid[0],), valid + (999_999,))
    for confirmed_ids in invalid_sets:
        before = snapshot_all_review_state(review_db)
        with pytest.raises(CandidateReviewConflict, match="samples"):
            CandidateReviewRepository(review_db).approve(
                ScanTarget(1, 10),
                prepared.batch_id,
                "员工-17",
                confirmed_ids,
                True,
            )
        assert snapshot_all_review_state(review_db) == before
```

Add a trigger that rejects one task update and assert batch/sample/task writes all roll back. Add two repositories with short SQLite timeouts and use a barrier to prove `BEGIN IMMEDIATE` serializes competing approvals. Verify only one timestamp is persisted.

- [ ] **Step 2: Run tests and verify RED**

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest tests\unit\test_candidate_review_repository.py tests\unit\test_candidate_review_service.py -q -p no:cacheprovider -k "approve or idempotent or rollback or concurrent"
```

Expected: failures because approval types and methods do not exist.

- [ ] **Step 3: Implement approval types and transaction**

Add:

```python
@dataclass(frozen=True)
class ApprovedReview:
    batch_id: int
    status: str
    approved_tasks: int
    reviewer_name: str
    approved_at: str
    samples: tuple[ReviewSample, ...]
```

Repository approval must:

```python
with closing(self._connection_factory()) as connection, connection:
    connection.execute("BEGIN IMMEDIATE")
    self._validate_target(connection, target)
    batch = self._load_batch_for_target(connection, target, batch_id)
    reviewer = " ".join(reviewer_name.split())
    if not reviewer or len(reviewer) > 128 or not confirmed:
        raise CandidateReviewConflict("Review confirmation is incomplete")
```

For `pending`, compare the submitted sample sequence after detecting duplicates against the exact stored sample IDs; reload and audit all candidates; compare count/version/digest; call `transition(TaskStatus.AWAITING_TRANSLATION, TaskStatus.READY)`; update only stored task IDs with `WHERE status='awaiting_translation'`; require the row count; write identical `reviewed_at`, `updated_at`, batch `approved_at`, and sample `confirmed_at` values.

For `approved`, require the same target, normalized reviewer, `confirmed=True`, and exact sample IDs, then return stored audit data without writing. Any mismatch is a conflict.

- [ ] **Step 4: Run focused and repository regression tests**

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest tests\unit\test_candidate_review_repository.py tests\unit\test_candidate_review_service.py tests\unit\test_candidate_repository.py tests\unit\test_state_machine.py -q -p no:cacheprovider
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m ruff check src tests
```

Expected: all selected tests and Ruff pass.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/reviews/service.py src/ozon_repair/repositories/reviews.py tests/unit/test_candidate_review_service.py tests/unit/test_candidate_review_repository.py
git commit -m "feat: approve candidate review batches"
```

## Task 4: Expose explicit local review APIs

**Files:**
- Modify: `src/ozon_repair/main.py`
- Modify: `src/ozon_repair/web/services.py`
- Create: `tests/integration/test_candidate_review_routes.py`

- [ ] **Step 1: Write failing route tests**

Create a fake review service and production-path SQLite test. Cover prepare/get/approve, missing CSRF, validation errors, conflict JSON, failed/succeeded run history, target ownership, and zero external calls.

```python
def test_review_routes_use_explicit_target_and_record_approval_run(tmp_path):
    reviews = ReviewServiceSpy()
    client, csrf = review_client(tmp_path, reviews=reviews)
    prepared = client.post(
        "/api/candidate-reviews/prepare",
        headers={"X-CSRF-Token": csrf},
        json={"account_id": 4, "shop_id": 9},
    )
    assert prepared.status_code == 200
    assert reviews.prepared == ScanTarget(4, 9)

    approved = client.post(
        "/api/candidate-reviews/17/approve",
        headers={"X-CSRF-Token": csrf},
        json={
            "account_id": 4,
            "shop_id": 9,
            "reviewer_name": "员工-17",
            "confirmed_sample_ids": [11, 20],
            "confirmed": True,
        },
    )
    assert approved.status_code == 200
    assert latest_run(tmp_path) == ("candidate_review_approval", "succeeded")
```

The production-path test must build the real FastAPI app with real review service/repository and touch-fail spies for `BrowserSessionManager`, Chrome launcher, Ozon transport, translator providers, repair worker, and submit endpoints. All spy counts must remain zero.

- [ ] **Step 2: Run tests and verify RED**

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest tests\integration\test_candidate_review_routes.py -q -p no:cacheprovider
```

Expected: route and dependency failures.

- [ ] **Step 3: Add protocols, request models, wiring, and routes**

Add to `web/services.py`:

```python
class ReviewService(Protocol):
    def prepare(self, target: ScanTarget) -> PreparedReview: ...
    def get(self, target: ScanTarget, batch_id: int) -> PreparedReview: ...
    def approve(
        self,
        target: ScanTarget,
        batch_id: int,
        reviewer_name: str,
        confirmed_sample_ids: tuple[int, ...],
        confirmed: bool,
    ) -> ApprovedReview: ...
```

Add Pydantic models with positive IDs, reviewer length 1–128, and `confirmed_sample_ids: list[int]`. Wire the production repository from the existing connection factory.

Routes:

```python
POST /api/candidate-reviews/prepare
GET  /api/candidate-reviews/{batch_id}
POST /api/candidate-reviews/{batch_id}/approve
```

Only approval begins `candidate_review_approval`, finalizes success before returning, and stores a redacted failure before re-raising. Map `CandidateReviewConflict` to the existing safe 409 handler. Keep all routes before generic `/api/control/{action}`.

- [ ] **Step 4: Run focused and full route tests**

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest tests\integration\test_candidate_review_routes.py tests\integration\test_candidate_routes.py tests\integration\test_web_routes.py -q -p no:cacheprovider
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m ruff check src tests
```

Expected: all selected tests and Ruff pass.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/main.py src/ozon_repair/web/services.py tests/integration/test_candidate_review_routes.py
git commit -m "feat: expose candidate review APIs"
```

## Task 5: Build the local sample review UI

**Files:**
- Modify: `src/ozon_repair/web/templates/index.html`
- Modify: `src/ozon_repair/web/static/app.js`
- Modify: `src/ozon_repair/web/static/styles.css`
- Modify: `tests/integration/test_dashboard_contract.py`
- Create: `tests/integration/test_candidate_review_ui.py`

- [ ] **Step 1: Write failing static and real Chrome tests**

The production template must contain `data-review="prepare"`, `#review-samples`, `#reviewer-name`, `data-review="approve"`, and the warning “不会提交 Ozon”. It must not contain repair or submit controls.

Real Chrome tests must load production HTML/JS/CSS from `local.test`, intercept every request, abort non-local origins, and verify:

- prepare requires explicit target;
- 11 samples render safely using text nodes;
- approve remains disabled until all 11 boxes and reviewer are present;
- reviewer persists in local storage and is editable;
- canceling `window.confirm` sends zero approval requests;
- accepting sends exact target, batch, 11 IDs, reviewer, and `confirmed=true` once;
- successful approval displays `ready=64` and no Ozon action;
- switching target immediately clears review state;
- delayed prepare/get/approve responses from target A never render under target B;
- failures clear stale data and restore buttons.

```python
def test_review_requires_all_samples_and_second_confirmation(open_review_ui):
    page, api = open_review_ui(sample_count=11)
    select_target(page)
    page.locator('[data-review="prepare"]').click()
    expect(page.locator('#review-samples input[type="checkbox"]')).to_have_count(11)
    page.locator('#reviewer-name').fill('员工-17')
    expect(page.locator('[data-review="approve"]')).to_be_disabled()
    page.locator('#review-samples input[type="checkbox"]').check()
    expect(page.locator('[data-review="approve"]')).to_be_enabled()

    page.on("dialog", lambda dialog: dialog.dismiss())
    page.locator('[data-review="approve"]').click()
    assert api.approve_requests == []
```

- [ ] **Step 2: Run tests and verify RED**

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest tests\integration\test_dashboard_contract.py tests\integration\test_candidate_review_ui.py -q -p no:cacheprovider
```

Expected: absent controls and behavior.

- [ ] **Step 3: Implement safe target-bound UI**

Add a dedicated review section after candidate preview. Render every untrusted value through `textContent`. Store only reviewer text under a versioned local-storage key such as `ozon-reviewer-name-v1`; never store batch IDs, candidates, or CSRF tokens.

Maintain independent state:

```javascript
let reviewGeneration=0;
let reviewRequestsInFlight=0;
let currentReview=null;
```

On account/shop change, increment the generation, clear all samples and checks, and disable approval. Each async handler captures generation plus account/shop; recheck after every await. Prepare and approve POSTs are never automatically retried.

Approval payload uses the checked task IDs in displayed order. Use `window.confirm('将本批 '+taskCount+' 个任务改为 ready，但不会提交 Ozon。')`; return without a request on cancellation.

- [ ] **Step 4: Verify UI repeatedly and run safety checks**

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest tests\integration\test_candidate_review_ui.py -q -p no:cacheprovider
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest tests\integration\test_candidate_review_ui.py -q -p no:cacheprovider
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest tests\integration\test_dashboard_contract.py tests\integration\test_candidate_review_routes.py -q -p no:cacheprovider
node --check src\ozon_repair\web\static\app.js
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m ruff check src tests
```

Expected: both Chrome runs and all safety checks pass.

- [ ] **Step 5: Commit**

```powershell
git add src/ozon_repair/web/templates/index.html src/ozon_repair/web/static/app.js src/ozon_repair/web/static/styles.css tests/integration/test_dashboard_contract.py tests/integration/test_candidate_review_ui.py
git commit -m "feat: add candidate sample review UI"
```

## Task 6: Add a fail-closed real-review runbook

**Files:**
- Create: `docs/model-collaboration/conversations/2026-07-15-candidate-review-runbook.md`
- Test: `tests/unit/test_candidate_review_runbook.py`

- [ ] **Step 1: Write a failing runbook contract test**

Require the runbook to contain exact real paths, `Assert-NoOzonTestEnvironment`, WAL checks, SHA-256 backup, prepare-only first execution, 11 samples, no approval before user confirmation, unconditional service cleanup, one-request log counts, and forbidden external markers.

```python
def test_candidate_review_runbook_is_prepare_only_before_user_confirmation():
    text = RUNBOOK.read_text(encoding="utf-8")
    assert "repair.before-review-" in text
    assert "Assert-NoOzonTestEnvironment" in text
    assert 'POST /api/candidate-reviews/prepare' in text
    assert "11" in text
    assert "用户明确批准" in text
    assert "禁止调用批准接口" in text
    assert "item/update" in text
    assert "draft_storage/complete" in text
```

- [ ] **Step 2: Run test and verify RED**

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest tests\unit\test_candidate_review_runbook.py -q -p no:cacheprovider
```

Expected: missing runbook failure.

- [ ] **Step 3: Write the operational gate**

Document one continuous PowerShell `try/catch/finally` flow:

1. Full pytest/Ruff/compileall/JS/diff and clean Git gates.
2. Reject all `OZON_TEST_*` variables.
3. Require zero 8765 listener and zero pilot Chrome/Python.
4. Read-only preflight: approved vocabulary 9, awaiting 64, ready 0, attempts 0, submitted 0, one candidate version.
5. Require no non-empty WAL, then copy to `repair.before-review-<timestamp>.sqlite3` and compare bytes/SHA-256.
6. Start updated worktree code with root venv and root real data; do not call login or scan.
7. Send exactly one prepare POST and one target-scoped GET; require pending batch, 64 tasks, 11 exact deterministic samples, and no task status change.
8. Count access logs and forbidden strings.
9. Stop exact server PID in `finally`; preserve primary error over cleanup errors.
10. Do not call approval until the 11 samples are shown to the user and the user explicitly approves in a later turn.

- [ ] **Step 4: Verify and commit**

```powershell
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest tests\unit\test_candidate_review_runbook.py -q -p no:cacheprovider
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m ruff check src tests
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m compileall -q src tests
git diff --check
git add docs/model-collaboration/conversations/2026-07-15-candidate-review-runbook.md tests/unit/test_candidate_review_runbook.py
git commit -m "docs: add candidate review gate"
```

## Task 7: Full verification and real 839 prepare-only execution

**Runtime data only:**
- `data/live-pilot-2026-07-15-03/repair.sqlite3`

- [ ] **Step 1: Run fresh full verification in the feature worktree**

```powershell
if($env:OZON_TEST_ACCOUNT_ID -or $env:OZON_TEST_COMPANY_ID -or $env:OZON_TEST_DATA_DIR){throw 'live Ozon test env is set'}
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m ruff check src tests
D:\ozon_zidongxiugai\.venv\Scripts\python.exe -m compileall -q src tests
node --check src\ozon_repair\web\static\app.js
git diff --check
```

Expected: all tests pass and the worktree is clean.

- [ ] **Step 2: Review the whole implementation diff**

Review from the design commit to feature HEAD for schema safety, exact target isolation, canonical digest, sample determinism, transaction rollback, idempotency, CSRF, XSS, request races, zero external calls, and missing tests. Fix every critical or important finding and rerun Step 1.

- [ ] **Step 3: Execute the stopped-service backup and prepare-only runbook**

Require exact preflight counts, create and hash `repair.before-review-<timestamp>.sqlite3`, start only the local service, send exactly one prepare request, retrieve the same batch, and stop the service in all cases.

Expected real result:

```text
batch_status=pending
task_count=64
sample_count=11
awaiting_translation=64
ready=0
attempts_gt_zero=0
submitted=0
prepare_post_count=1
approval_post_count=0
forbidden_log_hits=0
port_8765_after=0
pilot_chrome_after=0
```

- [ ] **Step 4: Present the 11 stored samples to the user**

Show task ID, item ID, current name, Chinese category, and Russian candidate. Do not expose cookies, tokens, CSRF, email addresses, or browser debug details. Stop and wait for the user's explicit batch approval.

- [ ] **Step 5: Do not approve in this plan turn**

The real approval POST, postflight `ready=64` check, and any later small Ozon submission belong to the next explicitly authorized turn. Do not push remote.

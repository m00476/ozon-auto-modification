# Formal Batch Conditional Readback Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (\`- [ ]\`) syntax for tracking.

**Goal:** Make formal Ozon title-repair batches use the proven \`RealTitleSubmitter\` path with UI submission plus remote conditional readback, while retaining fail-closed handling and accurate partial-completion state.

**Architecture:** Keep selection, authorization, digest, and repository boundaries intact. Route both formal and diagnostic runs through \`RealTitleSubmitter\`; persist a terminal partial-success state; make submission-started an unconditional stop boundary; permit only bounded click-before business failures to continue.

**Tech Stack:** Python 3, FastAPI, Playwright, SQLite migrations, pytest, Ruff, JavaScript static UI.

---

## File map

- Modify: \`src/ozon_repair/submissions/models.py\`
- Modify: \`src/ozon_repair/db.py\`
- Modify: \`src/ozon_repair/repositories/submissions.py\`
- Modify: \`src/ozon_repair/submissions/service.py\`
- Modify: \`src/ozon_repair/web/services.py\`
- Modify: \`src/ozon_repair/web/static/app.js\`
- Modify: \`docs/runbooks/ozon-839-ten-item-live-submission.md\`
- Test: \`tests/unit/test_submission_schema.py\`
- Test: \`tests/unit/test_submission_repository.py\`
- Test: \`tests/unit/test_submission_service.py\`
- Test: \`tests/unit/test_local_submission_service.py\`
- Test: \`tests/integration/test_submission_fail_closed.py\`
- Test: \`tests/integration/test_submission_ui.py\`

## Task 1: add an auditable partial-completion state and migration

**Files:**
- Modify: \`src/ozon_repair/submissions/models.py\`
- Modify: \`src/ozon_repair/db.py\`
- Test: \`tests/unit/test_submission_schema.py\`

- [ ] Write a failing schema test that opens a current database and verifies \`PRAGMA user_version = 10\`, and that a v9 database migrates without losing a valid submission run.
- [ ] Add \`SubmissionState.COMPLETED_WITH_FAILURES = "completed_with_failures"\`.
- [ ] Add idempotent migration v10. Rebuild only \`submission_runs\` so its state \`CHECK\` accepts the new state; preserve every existing column, data, foreign keys, and indexes. Keep the active-run unique index restricted to active states only.
- [ ] Run the focused schema tests:

\`\`\`powershell
& '.\\.venv\\Scripts\\python.exe' -m pytest tests/unit/test_submission_schema.py -q --basetemp .codex-pytest-tmp/schema-v10 -o cache_dir=.codex-pytest-cache
\`\`\`

- [ ] Commit with \`feat: add partial submission completion state\`.

## Task 2: make repository completion state correct and phase-safe

**Files:**
- Modify: \`src/ozon_repair/repositories/submissions.py\`
- Test: \`tests/unit/test_submission_repository.py\`

- [ ] Write failing tests for:
  - the last submitted item producing \`completed_with_failures\` when any earlier item is failed;
  - the last continuable failure producing \`completed_with_failures\`;
  - a failure reported after \`SubmissionPhase.SUBMITTING\` always ending \`stopped_uncertain\`, even when \`continue_run=True\`.
- [ ] Add one private repository helper that queries whether the run has failed items and returns either \`COMPLETED\` or \`COMPLETED_WITH_FAILURES\`.
- [ ] Use that helper in every no-pending terminal transition: item claiming, \`record_submitted\`, and continuable \`record_failure\`.
- [ ] Tighten \`record_failure\` so continuation requires all of: caller requests continuation, run is \`RUNNING\`, no stop request, no prior completion, and phase is not \`SUBMITTING\`.
- [ ] Run focused repository tests, then commit with \`fix: preserve partial submission completion state\`.

## Task 3: remove retry/replacement semantics and implement the two-error fuse

**Files:**
- Modify: \`src/ozon_repair/submissions/service.py\`
- Test: \`tests/unit/test_submission_service.py\`
- Test: \`tests/integration/test_submission_fail_closed.py\`

- [ ] Write failing service tests proving:
  - each item receives exactly one submit attempt;
  - a click-before safe failure may continue;
  - two adjacent safe failures with the same exception type stop the run;
  - a success or different safe type resets the adjacent-error fuse;
  - \`RealSubmissionOutcomeUnknown\`, \`SubmissionRejected\`, contract failures, company/login failures, and unknown errors do not continue;
  - a batch with traversed failures ends \`completed_with_failures\`.
- [ ] Remove \`AttemptKind\` and the two-attempt \`SafePreflightTemporaryError\` loop.
- [ ] Track the immediately preceding continuable safe error type and its consecutive count in \`run_batch\`.
- [ ] Restrict continuable errors to proven click-before business/preflight cases: \`InputStabilityFailed\`, \`ConcurrentEdit\`, \`InvalidTitle\`, and \`PageChanged\`. The second adjacent equal type passes \`continue_run=False\`.
- [ ] Treat \`RealSubmissionOutcomeUnknown\` and every post-click/ambiguous acknowledgement as \`uncertain=True\`, and do not continue.
- [ ] Run focused unit and fail-closed integration tests, then commit with \`fix: bound formal submission failure handling\`.

## Task 4: route formal batches through direct UI submission and conditional readback

**Files:**
- Modify: \`src/ozon_repair/web/services.py\`
- Test: \`tests/unit/test_local_submission_service.py\`

- [ ] Write a failing formal-mode service test that makes \`RepairWorker\` and \`BrowserRequestTransport\` fail if instantiated, then asserts formal submission instead builds \`RealTitleSubmitter\` with the existing browser-session manager and callbacks.
- [ ] Refactor only \`_ManagedSubmissionWorker\` construction so formal and diagnostic modes share the direct submitter factory. Preserve diagnostic authorization/reservation restrictions; do not broaden \`reserve_batch\`.
- [ ] Leave \`BrowserRequestTransport\` and \`RepairWorker\` in place as historical code; do not import or instantiate them in the formal execution path.
- [ ] Run the focused local-submission-service tests, then commit with \`fix: use direct submitter for formal batches\`.

## Task 5: present partial completion plainly in the local UI

**Files:**
- Modify: \`src/ozon_repair/web/static/app.js\`
- Test: \`tests/integration/test_submission_ui.py\`

- [ ] Write a failing static UI test for a stable Chinese label for \`completed_with_failures\`.
- [ ] Add a small \`submissionStateText\` mapper with the label \`处理完成，部分失败\`; use it in \`renderSubmission\` while preserving raw API state values and polling behavior.
- [ ] Run the UI integration test and \`node --check src/ozon_repair/web/static/app.js\`.
- [ ] Commit with \`feat: show partial submission completion in UI\`.

## Task 6: document the operator contract and complete the offline gate

**Files:**
- Modify: \`docs/runbooks/ozon-839-ten-item-live-submission.md\`

- [ ] Document the exact formal-batch policy: fixed digest, one attempt per item, no replacement, only click-before safe failures may continue, two adjacent equal safe errors stop, and any post-click uncertainty is \`stopped_uncertain\`.
- [ ] Document that \`completed_with_failures\` is terminal and means all selected items were traversed with at least one known non-submission failure.
- [ ] Document mandatory future live-run controls: fresh preview, backup, login validation, explicit bounded authorization, and after-run evidence; this plan performs no real Ozon action.
- [ ] Run the complete offline quality gate:

\`\`\`powershell
& '.\\.venv\\Scripts\\python.exe' -m pytest -q --basetemp .codex-pytest-tmp/formal-batch-final -o cache_dir=.codex-pytest-cache
& '.\\.venv\\Scripts\\python.exe' -m ruff check src tests
& '.\\.venv\\Scripts\\python.exe' -m compileall -q src tests
node --check src/ozon_repair/web/static/app.js
git diff --check
\`\`\`

- [ ] Self-review spec coverage, scan the plan and changed code for \`TODO|TBD|FIXME\`, verify enum/string/state signatures are consistent, and confirm no credentials, request bodies, or live operations entered the diff.
- [ ] Commit with \`docs: define formal batch operational policy\`.

## Acceptance criteria

- Formal batch execution never instantiates the legacy request-capture/replay transport.
- All formal submissions use the existing direct UI click plus remote condition-readback path.
- A run with known item failures and no uncertain outcome finishes as \`completed_with_failures\`.
- No error recorded after \`SUBMITTING\` can continue the run.
- No item is retried or replaced; the same safe error twice consecutively stops the batch.
- The full offline gate passes before a future, separately authorized live batch.

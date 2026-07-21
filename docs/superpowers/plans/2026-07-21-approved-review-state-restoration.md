# Approved Review State Restoration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Restore the selected shop's latest local review batch after a dashboard reload without creating a batch or contacting Ozon.

**Architecture:** Add one target-scoped read method through the existing repository/service/API layers, then hydrate the existing frontend `reviewBatch` state when a shop is selected. Reuse `PreparedReview` and `renderReview`; preserve all submission fail-closed checks.

**Tech Stack:** Python 3, SQLite, FastAPI, vanilla JavaScript, pytest, Playwright

---

### Task 1: Add the read-only current-batch contract

**Files:**
- Modify: `tests/unit/test_candidate_review_repository.py`
- Modify: `src/ozon_repair/reviews/service.py`
- Modify: `src/ozon_repair/repositories/reviews.py`

- [ ] Add repository tests that create batches for multiple targets and assert `current(target)` returns the highest-ID batch for only that target, plus `None` for a target with no batch.
- [ ] Run the focused repository tests and confirm they fail because `current` is missing.
- [ ] Add `current(target) -> PreparedReview | None` to the store protocol, service, and repository. Query `candidate_review_batches` by exact account/shop ordered by `id DESC LIMIT 1`, then reuse `_load_prepared`.
- [ ] Re-run the focused repository tests and confirm they pass.

### Task 2: Expose the current batch through a local read route

**Files:**
- Modify: `tests/integration/test_candidate_review_routes.py`
- Modify: `src/ozon_repair/main.py`

- [ ] Extend the route spy and test `GET /api/candidate-reviews/current` for explicit target delegation and JSON `null`.
- [ ] Run the focused route tests and confirm they fail because the route is missing.
- [ ] Register the static `current` route before `/{batch_id}` and serialize the optional result with `asdict` only when present.
- [ ] Re-run the focused route tests and confirm they pass.

### Task 3: Restore review state when a shop is selected

**Files:**
- Modify: `tests/integration/test_candidate_ui.py`
- Modify: `tests/integration/test_candidate_review_ui.py`
- Modify: `src/ozon_repair/web/static/app.js`

- [ ] Add Playwright coverage for restoring an approved batch, enabling the fixed three-item preview in diagnostic mode, leaving an empty target unprepared, and discarding delayed old-target responses.
- [ ] Run the focused UI tests and confirm they fail because no current-batch request is made.
- [ ] Add `loadCurrentReview()` using the existing generation/target guards, call it after shop selection, and render only a non-null response. On failure, clear review state and keep submission disabled.
- [ ] Re-run the focused UI tests and confirm they pass.

### Task 4: Verify the complete local fix

**Files:**
- Modify: `docs/superpowers/plans/2026-07-21-approved-review-state-restoration.md`

- [ ] Run all focused review repository, route, and UI tests.
- [ ] Run the full pytest suite.
- [ ] Run Ruff, `compileall`, and `node --check src/ozon_repair/web/static/app.js`.
- [ ] Confirm `git diff --check` passes and inspect the final diff for unrelated changes.
- [ ] Mark this plan's checkboxes complete only after the corresponding evidence is observed.

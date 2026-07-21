# Approved Review State Restoration Design

## Goal

Allow the local dashboard to restore the latest review batch for the selected
account and shop after a page reload. An already approved batch must render as
approved so existing submission preview controls can become available without
preparing a new batch.

## Root cause

The dashboard keeps `reviewBatch` only in JavaScript memory. After approval,
the reviewed tasks move from `awaiting_translation` to `ready`. Reloading the
page loses the batch ID, and the only available UI action calls the prepare
endpoint, which correctly rejects the target because no reviewable tasks remain.

## Design

Add a target-scoped, read-only query for the latest review batch:

- `CandidateReviewRepository.current(target)` returns the highest-ID batch for
  the exact account/shop pair, or `None` when no batch exists.
- `CandidateReviewService.current(target)` exposes the same contract.
- `GET /api/candidate-reviews/current?account_id=...&shop_id=...` returns the
  serialized batch or JSON `null`. It requires no CSRF token because it is local
  and read-only.
- When a shop is selected, the dashboard calls this endpoint. It renders a
  returned pending or approved batch through the existing `renderReview`
  function. A stale response is discarded when the user switches targets.
- No batch exists: the dashboard keeps the empty review state and leaves the
  existing prepare action available.

The endpoint does not create, approve, or mutate a batch. Submission preview
and start retain their existing server-side digest, task-state, target, mode,
and authorization checks.

## Error and race handling

Repository queries remain account/shop scoped. The UI increments the existing
review generation counter before loading, so a delayed response for an old
target cannot render into the current target. A failed local read shows a
recovery error and keeps all submission controls disabled.

## Verification

Tests must prove:

1. the repository returns only the latest batch for the requested target and
   returns `None` for a target with no batch;
2. the route delegates using the explicit target and returns JSON `null` when
   there is no batch;
3. selecting a shop restores an approved batch and enables the three-item
   preview control only when submission and real-contract diagnostic modes are
   enabled;
4. a delayed response from a previously selected shop is discarded;
5. the focused tests, full pytest suite, Ruff, Python compilation, and JavaScript
   syntax check pass.

No live Ozon request is part of this fix verification.

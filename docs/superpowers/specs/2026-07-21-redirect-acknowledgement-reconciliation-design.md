# Redirect Acknowledgement and Three-Item Reconciliation Design

## Goal

Correct the false-negative classification of live submission run 19 and
reconcile its three items from `uncertain` to submitted without sending any
additional Ozon request.

## Confirmed root cause

Each item in run 19 has the same sanitized evidence:

- the pre-click input was stable and the submit button was clicked once;
- a fresh edit-page readback matched the approved candidate title;
- only the title changed; all protected product fields stayed unchanged;
- `/api/v1/item/update` followed a browser-managed redirect chain: two
  qualifying requests, a `307` response, then a `200` response containing the
  target item ID;
- `/api/draft_storage/complete` returned `200` with the expected empty object.

The current acknowledgement parser only accepts exactly one update request and
one update response. It therefore rejects the valid redirect chain even though
the remote readback and both final responses prove the operation completed.

## Considered approaches

### 1. Strict redirect-chain recognition and atomic reconciliation (recommended)

Teach the existing acknowledgement parser about one narrowly defined redirect
shape, then add a repository operation that validates all stored evidence and
atomically reconciles the three-item pilot.

This preserves fail-closed behavior, creates a reusable regression guard, and
keeps the audit trail inside the existing repository boundary.

### 2. Accept any successful update response

This is smaller but unsafe. An unrelated or duplicated `200` response could be
mistaken for the target update, so this approach is rejected.

### 3. Update run 19 directly with SQL

This is fast but bypasses domain invariants and produces no reusable recovery
path. It is rejected.

## Acknowledgement rule

Keep the existing single-request success rule unchanged. Add one alternative
accepted shape for `/api/v1/item/update`:

1. exactly two update requests and exactly two update responses exist;
2. neither request failed;
3. both requests contain the target item ID and a `name` title path;
4. the response statuses are exactly one `307` or `308` and one `2xx`;
5. the successful response contains the target item ID;
6. event sequence order is consistent with the observed redirect chain:
   first request, second request, redirect response, successful response.

Two ordinary duplicate requests, two successful responses, missing item proof,
missing title proof, a failed request, or any additional update event remain a
failure. The draft-complete acknowledgement rule remains unchanged.

## Atomic run-19 reconciliation

Add a repository method for a fully stopped uncertain pilot. In one immediate
transaction it must validate:

- the run is `stopped_uncertain`, has no active sibling run for the shop, and
  contains exactly the expected three items;
- every item is `uncertain` / `manual_review_required`, was started once, and
  has no existing acknowledgement or submitted timestamp;
- every task is `submission_failed`, has one attempt, and is not submitted;
- each evidence record proves one click, stable candidate input, a fresh remote
  snapshot equal to the approved candidate, and `changed_fields == ["title"]`;
- all protected fields are identical before and after;
- the corrected parser validates both update and complete acknowledgements.

Only after every item passes does the transaction:

- mark all three run items `submitted`, set both acknowledgements, clear their
  errors, and append sanitized manual reconciliation metadata;
- mark all three repair tasks `submitted` without increasing attempts;
- mark the run `completed`, clear the stop/error fields, and record completion.

Any mismatch rolls back the whole transaction. The operation does not open a
browser, call Ozon, retry a submission, or select a fourth task.

Before applying it to run 19, stop the local service and create a verified
SQLite backup. Use reviewer `马允杰` and a sanitized status note that states the
redirect-chain and remote-readback evidence; do not store raw responses,
credentials, cookies, headers, or product titles outside existing protected
fields.

## Verification

Use test-driven development:

1. add a failing unit test reproducing the exact `307 -> 200` redirect shape;
2. prove existing duplicate-request and malformed-chain cases still fail;
3. add repository tests for successful all-item reconciliation and atomic
   rollback on one invalid item;
4. run focused tests, the complete pytest suite, Ruff, and Python compilation;
5. create a database backup, reconcile run 19 once, then read back only
   sanitized run/task states and verify no new submission run or task attempt
   was created.

## Next optimization boundary

After this correction, the next recommended phase is delayed remote
reconciliation: poll the read-only product state for a bounded period after a
successful write acknowledgement instead of relying on a fixed two-second
delay. A later phase can evaluate replacing UI entry with an official Ozon API
write adapter, but only after re-verifying the current official OpenAPI contract
and retaining UI as a controlled fallback.

# Run 19 Three-Item Reconciliation Evidence

## Scope

- Local account/shop target: account `1`, shop `1`
- Submission run: `19`
- Expected repair tasks: `5`, `6`, `7`
- Operation: local SQLite reconciliation only
- No browser navigation, Ozon request, retry, or fourth item was performed

## Root cause evidence

All three stored diagnostic records showed the same verified contract shape:

- stable approved input and exactly one submit click;
- two qualifying `/api/v1/item/update` requests;
- one redirect response (`307`) followed by a successful response (`200`);
- one successful `/api/draft_storage/complete` response (`200`);
- a fresh edit-page snapshot matched the approved candidate;
- `changed_fields` contained only `title`, with all protected fields unchanged.

The previous parser rejected the update acknowledgement solely because it
required exactly one update request and one update response.

## Implementation verification

- Redirect acknowledgement correction: commit `8bf91e2`
- Atomic pilot reconciliation: commit `3c29657`
- Focused parser tests: `15 passed`
- Focused repository reconciliation tests: `11 passed`
- Complete suite: `1027 passed, 1 skipped, 1 warning`
- Ruff: passed
- Python `compileall`: passed
- `git diff --check`: passed

## Database backup

- File: `repair.before-run19-reconcile-20260721-181158.sqlite3`
- Length: `1712128` bytes
- SHA-256: `6A4F870C2FC0FD5721F4985F13DC4D027CB86B8ED6567E78FAEE99E0B2526CAD`
- Source and backup length/hash: exact match
- Source `PRAGMA quick_check`: `ok`
- Backup `PRAGMA quick_check`: `ok`

## Strict preflight

- Run state: `stopped_uncertain`
- Stop requested: true
- Canary task: none
- Item count: 3
- Task IDs: `(5, 6, 7)`
- All items: `uncertain` / `manual_review_required`
- All tasks: `submission_failed`, attempts `1`, not submitted
- Active sibling runs for the shop: 0
- Maximum run ID: 19

## Reconciliation result

The repository reconciliation method was invoked exactly once with run `19`
and task IDs `(5, 6, 7)`.

- Run state: `completed`
- Stop requested: false
- Run error fields: cleared
- All three items: `submitted` / `submitted`
- Update and complete acknowledgements: true for all three
- All three tasks: `submitted`, attempts remain `1`
- Current database `PRAGMA quick_check`: `ok`
- Submission run count and maximum ID remain `(19, 19)`
- Every repair task except `5`, `6`, `7` is identical to the backup
- Every submission item outside run `19` is identical to the backup

No credentials, cookies, headers, raw responses, product titles, or complete
evidence JSON are included in this record.

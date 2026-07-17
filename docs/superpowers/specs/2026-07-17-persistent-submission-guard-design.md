# Persistent Submission Guard Design

**Status:** Approved by the user on 2026-07-17.

**Supersedes:** Decision 2 in `2026-07-16-submission-safety-hardening-design.md`. Account-scoped serialization remains unchanged.

## Problem

The previous design removed the page route after a bounded quiet period and then replayed captured requests with `page.evaluate(fetch(...))`. Independent review proved two fail-closed violations:

1. if `unroute()` removes the handler and then raises, reinstalling the handler is asynchronous, so an unknown page POST can escape before recovery finishes;
2. if route restoration and every Playwright close operation fail, the page remains open without a deny guard.

These are consequences of removing the only guard, not missing retries. The replacement design therefore never removes the guard from a live submission page.

## Considered approaches

### Chosen: dedicated submission page, persistent page guard, context API replay

Each submitted item receives a new page in the already authenticated browser context. A `BrowserRequestTransport` is bound to that page for exactly one item. Its page route is installed once and remains installed until the dedicated page is closed.

Captured and patched requests are replayed through the page's associated `APIRequestContext` (`page.request`), which shares browser-context cookies but is not a page-originated request and therefore does not require removing the page guard.

The employee's existing control page is used for login and company verification and is never given the submission guard. It remains open on the normal path; whole-account fault retirement may close it when a dedicated page cannot be closed safely.

### Rejected: repair the guard after `unroute()`

This always has an asynchronous interval between handler removal and successful restoration. More close fallbacks reduce probability but cannot restore the fail-closed invariant.

### Rejected: permanent context-wide route

A context route would also protect new pages, but it would block unrelated background POST requests on the employee's control page and other tabs. The dedicated page provides the required boundary without changing ordinary Seller behavior.

## Safety invariants

1. A live dedicated submission page always has exactly one mutating-request route after capture begins.
2. `BrowserRequestTransport` never calls `page.unroute()`.
3. Outside an active capture window, every page-originated `POST`, `PUT`, `PATCH`, or `DELETE` is fulfilled locally with HTTP 409 and never continued.
4. During capture, only the three approved paths are captured and locally acknowledged. Every other mutating request is blocked and recorded as `UnexpectedWriteRequest`.
5. The quiet-period drain remains in place so the click burst is observed before templates are validated. Ending capture changes the handler to deny-only mode; it does not remove the handler.
6. Replay validates method, path, company id, safe headers, current Seller origin, payload patch scope, and response acknowledgement before progressing to the next request.
7. Replay uses an absolute `https://seller.ozon.ru/...` URL through the context-associated request client with `max_redirects=0` and `max_retries=0`. It never uses `page.evaluate()`, never follows a response to another path or origin, and never forwards cookies, access tokens, or authorization headers from captured data; cookies come from the browser context.
8. The dedicated page is closed after its single item on success, ordinary failure, or cancellation. It is never reused for another item or for post-replay UI refresh.
9. If dedicated-page close fails, `BrowserSessionManager.close(account_id)` performs account-owned retirement and clears `_contexts`, `_browsers`, and `_launched` in its existing `finally` block.
10. After the guard has been installed, if both page close and manager retirement fail, the page route is still present in deny-only mode, so writes remain locally blocked. Before guard installation no submit click or replay is allowed; a pre-capture failure stops the item and attempts the same page/manager cleanup without claiming that a route already exists.

## Components and data flow

### `BrowserRequestTransport`

The transport owns one persistent route handler and an optional active capture state for one item.

- `_ensure_guard()` installs the route once.
- `capture_templates(item_id=...)` activates capture state, runs the existing activity drain, then returns to deny-only mode in `finally`.
- the handler continues non-mutating requests;
- the handler blocks all mutating requests when no capture is active;
- replay uses an injected or `page.request` API client and disposes each API response after reading it.

The handler is not removed after capture. API replay runs while it remains in deny-only mode, and page cleanup destroys both the page and handler after the item finishes.

### `RepairWorker`

The worker accepts the `BrowserRequestTransport` created for its dedicated page. Existing factory injection remains available for isolated tests.

After valid update and complete acknowledgements, the worker returns `SubmissionResult.ACCEPTED` without navigating the guarded page again. This status means that Ozon accepted the submission requests; it does not mean moderation approved the title. The existing later read-only scan observes the resulting platform state without adding or guessing a new verification API.

### `LocalSubmissionService`

Under the existing per-account lock, the service first activates the managed browser context and uses the existing control page to verify login and company. The production worker factory then returns a managed worker adapter for each item. Its `submit()` method:

1. creates a new dedicated submission page;
2. creates one transport bound to that page;
3. creates an inner `RepairWorker` with the page and transport;
4. awaits that one item submission;
5. closes the dedicated page in a cancellation-resilient cleanup task;
6. calls `BrowserSessionManager.close(account_id)` only when page close fails.

The next batch item receives another adapter, page, and transport. This prevents a deny-only guard from blocking read-type POST requests emitted while loading another product. The human confirmation pause owns no dedicated page, route, transport, or account lock.

## Error and cancellation behavior

- Captured write-contract errors retain priority over body errors.
- Drain timeout returns the handler to deny-only mode and fails the item; it does not remove the route.
- Once final API replay starts, a missing response remains `SubmissionOutcomeUnknown`; there is no automatic retry.
- Any redirect response fails the replay before a redirected request is sent. Redirects cannot carry the POST payload or Seller headers to another path or origin.
- Cleanup uses a strongly referenced task and repeated `asyncio.shield()` waits. Multiple external cancellations are delayed until page or manager cleanup finishes, then the first `CancelledError` is propagated.
- Session-manager retirement is the only whole-account retirement path; transport code must not close a context or browser directly.
- A dedicated-page close failure is surfaced by the managed worker after account retirement. The repository records the current item as uncertain or failed according to its existing phase rules, stops the run, and never claims another item from the captured context.
- External cancellation continues to propagate after cleanup. If it interrupts orchestration before repository failure recording, the existing startup `recover_interrupted()` path owns conversion of the processing run; this design does not create a second recovery state machine.

## Verification

Local tests must prove all of the following without contacting Ozon:

- one item capture installs one route and calls `unroute` zero times;
- a page POST during and after capture reaches the fake/local server zero times;
- after capture, both an unknown mutating path and each normally approved mutating path receive local 409 rather than another capture acknowledgement;
- context API replay succeeds while the page guard remains installed;
- the API request carries the browser-context cookie and validated headers;
- an approved endpoint returning 307/308 produces zero trap-endpoint calls and prevents every later replay step;
- replay calls the API request client and never calls `page.evaluate`;
- every item in a multi-item batch gets a different dedicated page and transport;
- the employee control page is not guarded and remains open on the normal path;
- dedicated-page close failure retires the whole account and may therefore close the control page;
- dedicated-page close occurs after every item on success, failure, timeout, and cancellation;
- replay success performs no guarded-page refresh; `ACCEPTED` is based on the two validated acknowledgements;
- page-close failure calls `BrowserSessionManager.close(account_id)` and leaves no cached context, browser, or launched process;
- account retirement propagates an item failure, stops the run, and produces zero later `claim_next`/worker calls;
- repeated cancellation cannot finish the service call before cleanup;
- the full pytest suite, Ruff, compileall, legacy-path scan, and diff checks pass.

The real Ozon canary remains outside this design's local acceptance and requires a new explicit user approval after implementation and review.

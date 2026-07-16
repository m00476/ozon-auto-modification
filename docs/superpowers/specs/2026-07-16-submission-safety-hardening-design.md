# Submission Safety Hardening Design

**Status:** Approved for implementation by the user's instruction to continue after the final review findings.

## Problem

The click-first submission flow has two remaining fail-closed gaps:

1. Multiple submission runs for shops owned by the same account can reuse the same managed Chrome page concurrently. Navigation and page-wide request routes can then interfere with each other.
2. Receiving the expected update and complete responses does not prove that the page's asynchronous submit handler has stopped issuing mutating requests. Removing the route immediately can expose a late request to the network.

## Decision 1: Account-scoped submission serialization

`LocalSubmissionService` owns a stable `asyncio.Lock` per `account_id`.

- `submit_canary()` acquires the lock before browser/session/page access and releases it after the canary attempt finishes.
- The human confirmation pause does not retain the lock.
- `confirm_and_continue()` reads the account id, acquires the same lock, re-reads and validates the run state, then retains the lock for the complete remainder batch.
- `request_stop()` and `get()` remain unlocked so an employee can stop or inspect a running batch.
- Different accounts use different locks and remain parallel.
- Locks are not removed from the dictionary, preventing waiter/lock replacement races.

This scope deliberately serializes submissions only. Expanding the lease to login and scanning is a separate architecture change.

## Decision 2: Bounded mutating-request drain

`BrowserRequestTransport.capture_templates()` tracks mutating request activity while its deny/capture route is installed:

- in-flight mutating request count;
- activity generation;
- last mutating activity time;
- an event used to wake the drain loop.

After the click body exits, the route remains installed until there are no in-flight mutating requests and no new mutating activity occurs for a configured quiet interval. New activity restarts the interval. An absolute timeout prevents an infinite wait.

- A late unknown write is fulfilled locally with 409, recorded as `UnexpectedWriteRequest`, and prevents replay.
- A drain timeout raises `CaptureDrainTimeout`, prevents replay, and retires the page. If retirement fails, the deny route remains installed.
- Cancellation is propagated as `CancelledError`; the page is retired before the guard is released.
- An ordinary body exception is re-raised only after a successful bounded drain. A captured write-contract error retains precedence.

The production defaults are conservative and constructor-injectable for deterministic tests. This is explicitly a bounded submit-burst guarantee, not a mathematical proof that an arbitrary future timer can never issue a write. The first real canary remains separately gated by user approval.

## Verification

- Same-account submissions never overlap; different-account submissions can overlap; exceptions and cancellation release the account lock.
- A tail unknown write after the expected complete acknowledgement is blocked locally and causes zero replay.
- The capture guard waits for in-flight handlers and a stable quiet generation before unroute.
- Drain timeout and cancellation retire the page or leave the deny guard installed.
- Existing title-only patching, no-draft support, acknowledgement checks, and local Playwright tests remain green.


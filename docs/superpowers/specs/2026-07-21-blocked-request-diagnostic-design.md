# Blocked Seller Request Diagnostic Design

**Date:** 2026-07-21
**Status:** Approved
**Scope:** Offline diagnostic metadata for read-only error-contract discovery

## Context

The Ozon-839 discovery run stopped safely when the read-only guard intercepted a
same-origin Seller request whose route was not on the proven read-only allowlist.
The guard aborted the request before it reached the network, but the service
intentionally replaced the exception detail with the generic message
`seller write request was blocked`. As a result, the persisted run, local API,
and control page cannot identify which normalized route needs later review.

The blocked request has not been proven to be a write endpoint. It must continue
to be treated as a potential write until its contract is separately verified.

## Goals

- Preserve the guard's fail-closed behavior and existing generic error message.
- Persist only the blocked HTTP method and normalized URL path.
- Make those two fields available after restart through the existing local GET
  API and local control page.
- Keep query parameters, fragments, host names, request bodies, request headers,
  cookies, responses, tokens, and credentials out of persistence and display.
- Support a later, separately authorized Ozon run without automatically retrying
  or approving the blocked route.

## Non-goals

- Do not add a route to the read-only allowlist.
- Do not start Chrome, access Ozon, replay requests, or submit product changes.
- Do not capture complete URLs, request or response payloads, or headers.
- Do not change submission behavior or weaken any existing write guard.
- Do not create a general-purpose network event log.

## Chosen approach

Use structured diagnostic fields on the existing discovery run record:

- `blocked_request_method`
- `blocked_request_path`

The fields are populated only for `WriteRequestBlocked` failures with a valid,
explicit diagnostic. They remain `NULL` for all other outcomes, including
ambiguous paths, redirects whose destination cannot be safely represented, guard
internal failures, cancellation, and restart recovery.

This is preferred over encoding metadata in `error_message`, because callers do
not need to parse text and the existing generic, redacted user-facing message can
remain unchanged. A separate event table is unnecessary because discovery stops
at the first blocked request.

## Data flow

1. The guard receives a same-origin Seller request.
2. It derives the method from the request and normalizes the URL using the
   existing path-normalization rules.
3. If the request is not explicitly allowed, the route is aborted before send.
4. The guard raises `WriteRequestBlocked` with structured `method` and `path`
   attributes when both values pass validation.
5. The discovery service keeps the existing error type and generic error message,
   extracts only the structured diagnostic, and passes it to the repository.
6. The repository validates the method and path again before persisting them in
   the failed discovery run.
7. The existing run GET response exposes the two nullable fields, and the local
   control page renders them only when present.

No layer reconstructs diagnostic fields by parsing exception text.

## Validation and normalization

### Method

- Normalize to uppercase.
- Accept only `POST`, `PUT`, `PATCH`, or `DELETE`.
- Any other or missing value produces no persisted diagnostic.

### Path

- Must already be a normalized absolute path beginning with `/`.
- Must not contain `?`, `#`, a scheme, authority, user information, control
  characters, backslashes, or whitespace.
- Must not contain path parameters derived from query data.
- Apply a conservative maximum length before persistence.
- Invalid or missing values produce no persisted diagnostic.

The guard and repository both enforce the boundary. The repository is the final
trust boundary and must reject or null invalid diagnostic input without placing
it into `error_message`.

## Exception model

`WriteRequestBlocked` becomes a structured exception with nullable read-only
diagnostic attributes. Its string form stays generic and must not be treated as a
storage contract. Existing callers that catch the exception continue to work.

The exception documentation will describe the request as an unapproved Seller
request, not a known write, because the route has not yet been classified.

## Persistence and migration

Add a forward-only SQLite migration after schema version 8:

- Add nullable `TEXT` columns `blocked_request_method` and
  `blocked_request_path` to `error_contract_discovery_runs`.
- Existing rows remain unchanged with both fields `NULL`.
- No backfill is attempted from historical error messages.
- Successful, rejected, validated, insufficient-sample, interrupted, and
  non-guard failure records keep both fields `NULL`.

The repository failure transition writes the diagnostic atomically with the
failed state, completion timestamp, error type, and generic error message.

## API and local control page

The existing discovery run GET representation adds two nullable keys with the
same names as the columns. No new mutation endpoint is introduced.

The local control page displays a compact diagnostic only when both values are
present, for example:

`Blocked request: POST /api/example`

It must not create a clickable external link. Missing or invalid diagnostics are
not inferred from `error_message` and are not displayed.

## Failure behavior

- The network request remains aborted before any diagnostic persistence occurs.
- Failure to persist the run retains the existing discovery failure semantics.
- Invalid diagnostic values must never weaken the guard or allow the request.
- A discovered path is evidence for investigation only. It does not change the
  read-only allowlist and does not trigger a retry.
- Restart recovery does not invent blocked-request diagnostics.

## Testing strategy

Implementation will follow test-driven development:

1. Guard unit tests prove that only normalized method/path attributes are
   attached and that unsafe URL components are discarded.
2. Service tests prove the generic error message remains unchanged and structured
   metadata is forwarded without parsing exception text.
3. Repository and migration tests prove nullable columns, atomic failure writes,
   validation, old-database upgrade behavior, and no historical backfill.
4. API tests prove the safe nullable fields are returned and no raw URL or
   request data leaks.
5. UI tests prove conditional plain-text rendering.
6. Existing guard, discovery, submission, and full regression suites must remain
   green.

All implementation tests use fakes or local fixtures. No Ozon access is required.

## Acceptance criteria

- A simulated blocked `POST https://seller.ozon.ru/api/example?token=secret`
  results in persisted `POST` and `/api/example` only.
- The query value, complete URL, headers, body, cookies, and credentials do not
  appear in the database record, API response, UI, or generic error message.
- The route is still aborted before network send.
- The run remains `failed` with `error_type=write_request_blocked` and
  `error_message=seller write request was blocked`.
- No allowlist, submission, Chrome startup, or Ozon behavior changes.
- Focused and full local test suites pass before any future live authorization is
  requested.

## Future operational step

After implementation and offline verification, a new real Ozon discovery remains
a separate operation requiring explicit authorization. If authorized later, it
must retain the same single-shop, read-only, fail-closed safety boundary and must
not automatically approve or replay the newly identified path.

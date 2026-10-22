# PR465 auth and privileged-session review

Reviewed exact source head `bddc7152bed8bed366f8c913bcb69f187ee8b1b2` against base `65b550e8affae2f99d3e55cdf04797b611efa783`. Review scope: `backend/core/privileged_session.py`, authentication changes in `backend/routes/auth.py`, `backend/core/auth.py`, and `backend/auth_security.py`. Compared the accepted D-03 policy and P01-D packet. No source edits or provider calls.

## Blocking finding: P1 — consume recovery codes atomically before granting step-up

Location: `backend/routes/auth.py:899–902` (new `mfa_step_up` handler).

The new handler reads `mfa_recovery_hashes`, computes a replacement list in memory, then unconditionally `$set`s that list before granting step-up. Two concurrent requests can both read the same initial list. They can therefore both use the same supposedly single-use code to grant step-up on two different privileged sessions. If they use different codes, the last whole-list write restores the other code after that other request has already been accepted. That restored code can subsequently be used again.

This contradicts D-03's vault-held single-use recovery path and the new endpoint's explicit consumption guarantee. A consumed recovery credential must not authorize another sensitive action or regain validity as a result of concurrency.

### Reproduction and observations

`auth_recovery_race_probe.py` calls the actual new handler over a disposable real local MongoDB. Both session rows are created by `open_session`; each request's verdict comes from the real `evaluate`. The sole storage wrapper pauses after both independent reads have returned, forcing a valid read/read/write/write interleaving. Audit is a no-op stub to isolate the authentication behavior; no authentication or recovery helpers are replaced.

`auth_recovery_race_result.json` records:

- Same recovery code, two sessions: both handlers report `verified=true`, both say `recovery_code_used=true`, and both session step-up timestamps advance.
- Two distinct codes, two sessions: both report success but seven codes remain, rather than six.
- One of those successfully used codes remains in storage and succeeds again in a third step-up call.

The database was deleted in `finally`; no credentials, secrets, tokens, or hashes are printed in the result.

### Repair boundary and regression evidence

Use an atomic conditional claim/removal of the supplied code's hash and require an acknowledged match before treating the factor as valid. Do not write a stale whole-list snapshot. Centralize the operation for the new step-up path and the existing sign-in recovery consumer (`mfa_verify`, lines 865–868), because the latter's existing whole-list write can otherwise resurrect a code consumed concurrently by the corrected step-up endpoint. Bind the claim to the current enrolled factor generation/state so replacement cannot be overwritten by an old read.

Cover: same code concurrent across two sessions (exactly one factor succeeds); two distinct codes concurrently (both removals persist); sign-in and step-up racing; replacement/disable racing with consumption; database failure/unknown acknowledgement does not grant step-up. Include a sequential reuse denial as a control. This is one concurrency finding; the existing sign-in race alone is not being claimed as introduced by this PR.

## Other review observations

- Platform proof comes from the server-side row scoped to `sid` and current user ID. Token claims alone do not supply proof.
- Enrollment, revocation, absolute clock and idle clock precede factor-proof acceptance. Refresh propagates `sid`, `amr`, and `auth_time`, without refreshing activity or opening a new privileged row.
- Platform-role login ignores remembered-device tokens and platform MFA verification does not create new remembered devices.
- Replacement, confirmation and disabling enforce the new privileged-session/step-up gates for platform-role holders; ordinary non-platform customers retain their former flow.
- Existing refresh-token consumption is not atomic, but that unchanged baseline was not promoted into a new PR finding. This PR preserves the same privileged session identity across rotation, so the old rotation race does not itself reset the new clocks.
- Reset-script/runbook failure modes, endpoint coverage, and frontend interaction/CORS are owned by other reviewers; this report does not certify those surfaces.

## Independent full-app confirmation of the reset finding

At the root reviewer's request, `auth_reset_e2e_probe.py` verifies the partial-reset consequence through the assembled `server.app`, real middleware, real auth and portal routers, actual local Mongo storage and HTTPX ASGI transport. The only injected application fault is `refresh_tokens.update_many` throwing during the real reset script. No authentication, enrollment, refresh, audit or permission helper is mocked. App startup/lifespan is not run; this is local API behavior, not deployed evidence.

Observed sequence (see `auth_reset_e2e_probe.json` and `auth_reset_e2e_run.log`):

1. Real password sign-in, MFA verify and admin portal request all return 200.
2. Reset clears the factor and advances session version to 1, then throws on refresh revocation. One live refresh row and its unrevoked privileged row remain; no reset audit row persists.
3. Retrying the reset returns 4 because MFA is now off.
4. Original access token is correctly refused with 401.
5. Actual password sign-in, new-factor enrollment and confirmation return 200. Confirmation says `sign_in_again: true`.
6. Without authenticating the old session with the replacement factor, the original refresh token gets 200 and the resulting token reaches `/api/admin/portal/me` with 200.

This independently confirms the root reviewer's reset finding using real API paths rather than a reenrollment-state model. The synthetic database is dropped in `finally`; no provider requests occur. The final log contains only synthetic request identifiers/account identifiers and status data; no tokens, MFA secrets, recovery codes or hashes are printed.

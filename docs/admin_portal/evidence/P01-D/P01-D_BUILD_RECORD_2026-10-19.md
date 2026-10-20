# P01-D build record: the privileged session (ADM-003 part 2, decision D-03)

Builder: Claude Code. Reviewer: Codex. Technical review is not Founder acceptance. Built 19 Oct 2026 on branch `claude/admin-portal-p01d` from `main` `65b550e` (the #464 merge) under `PACKET_P01-D_ADM-003.md` and decision D-03 (accepted with amendments 15 Oct 2026; implementation authority only), third in the Founder's accepted build order. First head `bddc715` (CI gate fixes `e944f40`); Codex returned REWORK R-465-01..08 on `bddc715` the same day (pack stored under `reviews/codex_pr465_rework_bddc715_2026-10-19/`); the rework below is on the branch, auto-merge off, awaiting review of the new head.

## The defect (ADM-003; APG-00 S9 / F-06-12 second half)

| Before | After |
|---|---|
| A platform role was sufficient: a password sign-in or a remembered device reached every privileged endpoint | Every privileged gate requires an ok **privileged session**: enrolled, MFA proven on this sign-in, within 30 min idle / 12 h absolute, not revoked, not behind the account's session barrier; refused with `X-Privileged-Session: <code>` (exposed cross-origin) and a best-effort denial row |
| Nothing recorded which factors a sign-in used | The sign-in opens a `privileged_sessions` row (platform roles) with `amr`; the access and refresh tokens carry `sid`, `amr`, `auth_time`; a refresh re-issues the same session; the sign-in response and `/auth/me` report the state |
| A remembered device skipped the code for anyone | Ignored for platform-role accounts at `/auth/login`, never issued at `/auth/mfa/verify`, and a device-established session is refused (`mfa_not_proven`) |
| No step-up | `POST /auth/mfa/step-up`; one named inventory (`core/privileged_session.STEP_UP_ACTIONS`, 38 routes, plus 2 apply-only) needs a code within 10 minutes on this session, enforced in each handler before its first effect and centrally in `enforce` from the request's method and path |
| The factor could be replaced or turned off from any session; a recovery code could be accepted twice under concurrency | Protected like portal access for platform roles; a recovery code is consumed by one atomic acknowledged claim; replacement is a button on the settings card; recovery by vault-held code or the audited, resumable operator reset with a session barrier; runbook tested |

## Change set (cumulative; the rework items are marked R-465)

| File | Change |
|---|---|
| `backend/core/privileged_session.py` (new) | the session row, the verdict (`evaluate`: method + path → `step_up_needed`; the session barrier, R-465-04), `enforce` (with the central step-up check, R-465-01) / `enforce_step_up` / `ok`, activity, step-up, revocation, indexes, refusal codes, `public_state`; the step-up inventory by class, the aliases, the apply-only set, the verdict-only branches (R-465-01/02) |
| `backend/core/mfa.py` | `claim_recovery`: one conditional `$pull`, acknowledged, bound to the factor generation; `RecoveryClaimUnknown` (R-465-03) |
| `backend/core/auth.py`, `backend/routes/auth.py` | token claims; both current-user dependencies attach the verdict (now with the request method); `_issue_session(amr)` adds `user.privileged_session` to the sign-in response (R-465-06); login ignores a device token for a platform role; `mfa_verify`, `mfa_step_up` and `mfa_disable` consume a recovery code through the claim, 503 on an unknown outcome (R-465-03); enrol / confirm / disable protections; refresh carries the claims; logout revokes; sign-up opens a `pwd` session; `/auth/me` reports the state |
| `backend/auth_security.py` | refresh tokens store `session_claims`; `consume_refresh_token` refuses and revokes a token issued at or before `session_barrier_at` (R-465-04) |
| `backend/core/permissions.py` | `require_platform_role` → `enforce` + `touch_activity` |
| `backend/core/helpers.py`, `backend/scripts/apg_p01a_staging_specimens.py` | `_privileged_session` is a secret field, never serialised |
| `backend/core/lifespan.py` | `privileged_sessions` indexes |
| 13 route files + `core/tenancy.py`, `core/account_route_context.py` | step-up on every inventory handler (R-465-01 added: user approve / reject / reactivate, facility re-enable, fee tiers, platform fee, KYC override, generic / subscription / trainer-package resync, payouts backfill, grant-facility-access, review-queue approve / reject, provider-invoices run, seed, rewrap on apply); `enforce` on the custom platform gates; platform branches of product routes need `ok`; the seed route calls the bare current-user dependency (its manual call through the Request-first wrapper 500ed) |
| `backend/notifications.py` | the push-proof self-send's platform branch requires the verdict (R-465-02) |
| `backend/server.py` | `expose_headers` for `X-Privileged-Session` and `X-Request-ID` (R-465-06) |
| `backend/scripts/reset_platform_mfa.py` (new; moved from root `scripts/`, R-465-07) | the recorded, resumable operation: intent row, one acknowledged factor + session_version + barrier write, pre-barrier revocations, one audit row keyed by the operation, read-back before DONE, resume on re-run (R-465-04) |
| `docs/admin_portal/PLATFORM_MFA_RECOVERY_RUNBOOK.md` (new) | path A on the real settings card, path B with the module launcher and the resume semantics (R-465-07/08) |
| `frontend/src/pages/admin/AdminLayout.jsx`, `StepUpDialog.jsx` (new) | enrolment panel, step-up dialog, sign-in-again notice from the header or `/auth/me`; "Sign in again" ends the sign-in through `AuthContext.logout` (R-465-05) |
| `frontend/src/pages/admin/AdminLogin.jsx` | never bounces a refused privileged session; ends it before signing in (R-465-05); historical comment corrected (N-465-01) |
| `frontend/src/components/MfaCard.jsx`, `frontend/src/pages/Account.jsx` | "Replace authenticator", inline step-up, sign-in-again notice, platform-aware copy from a `platformRole` prop (R-465-08, N-465-01) |
| `backend/tests/privileged_session_support.py` (new), 36 in-process suites, 7 live-API suites, the specimens script test | fabricated platform users carry the verdict; real-database suites establish a session |
| `backend/tests/test_privileged_session_p01d.py` (new) | PD-1 … PD-24 (25 cases; PD-13 / PD-14 now on the real database through the moved script; PD-18 broadened; PD-19 … PD-24 new) |
| `backend/tests/test_notification_editor_recovery.py`, `backend/tests/test_private_attachments_custody.py` | the fabricated platform actors carry the verdict (the four new failures CI's gate named on `e944f40`) |
| `frontend/src/pages/admin/AdminReauth.integration.test.jsx` (new), `AdminLayout.privilegedSession.test.jsx`, `AdminLogin.test.jsx`, `MfaCard.test.jsx` | the integrated re-authentication, the button / interceptor / refused-logout cases, the refused-session form, the replacement flow |
| `docs/admin_portal/reviews/codex_pr465_rework_bddc715_2026-10-19/` | the R-465 rework pack, byte for byte from the resident copy (53/53 checksums) |

## Acceptance → tests (local, 19 Oct 2026, rework head)

| Run | Command | Result |
|---|---|---|
| P01-D suite (real app, real local Mongo) | `APP_ENV=test MONGO_URL=mongodb://localhost:27017 DB_NAME=equinesync_test python -m pytest backend/tests/test_privileged_session_p01d.py -q -p anyio` | **25 passed** (PD-1 … PD-24, PD-22b) |
| Suites on the changed routes and auth paths (provider KYC / practices / payouts / fee tiers / recurring invoices, Directive 23, recovery disposition, security patch 2e, review queue, role scoping batch 1, P01-E durability, editor recovery, route-lock, service-register guard, financial Connect authority) | one run, 17 suites | **300 passed** |
| Guards after the review pack was stored | `test_service_register_and_stead.py test_admin_portal_route_lock_guard.py` | **11 passed** |
| Whole non-live backend set with the CI environment (`*_TEST_MONGO_URL` set, `DB_NAME=equinesync_ci_local`) | `python -m pytest backend/tests -m "not live" -q -p anyio` | 5011 passed, 451 failed in 22 min 33 s on this standalone Mongo (no replica set): the failing suites are the transaction-dependent and environment-dependent ones (arena admission, guardian authority, trainer invoices and packages, turnout, participant replies, AI workflow, PC-05 coverage, owner messages and the like), the same population as the run on `e944f40` (450 failed); the CI gate on `e944f40` showed 5451 passed / 4 failed with those environments provided, and the 4 (`test_notification_editor_recovery.py` 2, `test_private_attachments_custody.py` 2: fabricated platform actors without the verdict) are fixed on this head (23 of 25 cases pass locally; the 2 left are arena transaction cases that need a replica set). The authoritative gate is CI's known-failure gate on this head |
| Frontend (CI Jest command): admin pages, auth context, components, account page, customer login MFA | `CI=true npm test -- --watchAll=false --ci src/pages/admin src/context src/components src/pages/Login.mfa.test.jsx src/pages/Account` | **107 suites, 947 passed** (new `AdminReauth.integration.test.jsx` 9; `AdminLayout.privilegedSession` 12; `AdminLogin` +7; `MfaCard` +3) |
| Frontend CI-mode build (lint as errors) | `CI=true npm run build` | compiled; the only warnings are third-party source-map notices from `node_modules` |
| Guards | `python scripts/check_brand_spelling.py --root .` (813 files, 0 violations); `git -c core.whitespace=cr-at-eol diff --cached --check` (review archives excluded) clean; backlog / register structure (CRLF, utf-8-sig) preserved | passed / clean |

Earlier (first head `bddc715` / `e944f40`): P01-D 18 passed; broad in-process regression 750 passed; live-API admin suites 347 passed with 7 environmental failures (F-P01D-5); frontend 154 passed. Not re-run on the rework head: the live-API suites against a local uvicorn (no change to the live-only surfaces beyond the inventory, which PD-19 covers in-process). Not run here: any staging or production action.

Wording (N-465-02): a 403 from the privileged-session gate shows the refusal was made and a denial row was *attempted* (fire-and-forget); PD-1 / PD-9 observe the row on the local database but the refusal never depends on it. The operator reset's audit row is the exception: written, read back and required before DONE.

## Substitute review fixes (20 Oct 2026)

Codex was unavailable on 20 Oct; on the Founder's instruction the harness code review ran at high effort on `3ce5645` and reported ten findings (listed as HR-1 … HR-10 in the packet). Nine are fixed on the branch: server-clock barrier, confirm-time step-up resubmit, fingerprint snapshot in PD-19, terminal refused operation, live-row check and code restore around the step-up claim, 409 before the gate on disable, one frontend helper module, no re-read at sign-in, secret-bound claim. HR-10 (two enforcement layers) is declined with the reason recorded. Runs after the fixes: `test_privileged_session_p01d.py` + identity + custody + notification-editor suites **50 passed, 2 failed** (the two arena transaction cases that need a replica set, as before); frontend MfaCard / admin pages / Account **155 passed**; `CI=true npm run build` compiled; the seventeen route suites re-run (result in the handoff). Local MongoDB had crashed overnight (FTDC fatal assertion in its log) and was restarted before these runs.

## Second substitute round (20 Oct 2026)

Codex still unavailable. Two review agents with fresh context (a correctness reviewer and a silent-failure hunter) read the HR delta `3ce5645..3117bc3` with the design only. Their findings are AR-1 … AR-9 in the packet; eight fixed, one noted. The structural one (AR-1): sessions and refresh tokens are now bound to the account's `session_version` and the factor generation, so the reset and a factor replacement end old sessions without comparing clocks across hosts, and a replaced authenticator ends every other session of the account. Runs after the fixes: `test_privileged_session_p01d.py` (27 cases, PD-25 and PD-26 new) + identity + custody **47 passed**; the route suites plus the seats, role-isolation, auth-token and account-lifecycle suites: **322 passed** (nineteen suites) and the auth-token / account-lifecycle / cache-boundary / admin-console suites **45 passed, 4 failed** (the known replica-set transaction cases); CI's gate on `3117bc3` named one new failure outside P01-D, `test_recurring_revenue_p01f.py` PR-RS, a P01-F test whose coupon end was pinned a day after a calendar-date NOW and expired on 20 Oct; its end and its "later" instant now follow the real clock (67 passed); frontend MfaCard / admin pages **143 passed** (four new MfaCard cases); `CI=true npm run build` compiled; brand spelling and whitespace clean.

## What this is not

Not Founder acceptance of P01-D, not ADM-003 completion, not APG-01 closure, not a permission-policy change (D-02 / D-05), not a staging capture, not a production promotion or any live action. No production account was touched; the operator script was run only against the local test database (through the real application and through its own Motor client, with injected storage failures).

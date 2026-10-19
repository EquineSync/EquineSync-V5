# P01-D build record: the privileged session (ADM-003 part 2, decision D-03)

Builder: Claude Code. Reviewer: Codex. Technical review is not Founder acceptance. Built 19 Oct 2026 on branch `claude/admin-portal-p01d` from `main` `65b550e` (the #464 merge) under `PACKET_P01-D_ADM-003.md` and decision D-03 (accepted with amendments 15 Oct 2026; implementation authority only), third in the Founder's accepted build order.

## The defect (ADM-003; APG-00 S9 / F-06-12 second half)

| Before | After |
|---|---|
| A platform role was sufficient: a password sign-in or a remembered device reached every privileged endpoint | Every privileged gate requires an ok **privileged session**: enrolled, MFA proven on this sign-in, within 30 min idle / 12 h absolute, not revoked; refused with `X-Privileged-Session: <code>` and audited |
| Nothing recorded which factors a sign-in used | The sign-in opens a `privileged_sessions` row (platform roles) with `amr`; the access and refresh tokens carry `sid`, `amr`, `auth_time`; a refresh re-issues the same session |
| A remembered device skipped the code for anyone | Ignored for platform-role accounts at `/auth/login`, never issued at `/auth/mfa/verify`, and a device-established session is refused (`mfa_not_proven`) |
| No step-up | `POST /auth/mfa/step-up`; sensitive / critical actions (the D-08 fail-closed set, the care-reminders run, factor replacement / disable for platform roles) need a code within 10 minutes on this session |
| The factor could be replaced or turned off from any session | Protected like portal access for platform roles; recovery by vault-held code or the audited operator script, runbook tested |

## Change set

| File | Change |
|---|---|
| `backend/core/privileged_session.py` (new) | the session row, the verdict (`evaluate`), `enforce` / `enforce_step_up` / `ok`, activity, step-up, revocation, indexes, refusal codes |
| `backend/core/auth.py`, `backend/routes/auth.py` | token claims; both current-user dependencies attach the verdict; `_issue_session(amr)`; login ignores a device token for a platform role; `mfa_verify` factors and no device token; `/auth/mfa/step-up`; enrol / confirm / disable protections; refresh carries the claims; logout revokes; sign-up opens a `pwd` session; `/auth/me` reports the state |
| `backend/auth_security.py` | refresh tokens store `session_claims` |
| `backend/core/permissions.py` | `require_platform_role` → `enforce` + `touch_activity` |
| `backend/core/helpers.py`, `backend/scripts/apg_p01a_staging_specimens.py` | `_privileged_session` is a secret field, never serialised |
| `backend/core/lifespan.py` | `privileged_sessions` indexes |
| 10 route files + `core/tenancy.py`, `core/account_route_context.py` | step-up on 16 sensitive handlers; `enforce` on the four custom platform gates; platform branches of product routes need `ok` |
| `scripts/reset_platform_mfa.py` (new), `docs/admin_portal/PLATFORM_MFA_RECOVERY_RUNBOOK.md` (new) | sole-operator recovery, both paths |
| `frontend/src/pages/admin/AdminLayout.jsx`, `StepUpDialog.jsx` (new) | enrolment panel, step-up dialog, sign-in-again notice from the header or `/auth/me` |
| `backend/tests/privileged_session_support.py` (new), 36 in-process suites, 7 live-API suites, the specimens script test | fabricated platform users carry the verdict; real-database suites establish a session |
| `backend/tests/test_privileged_session_p01d.py` (new) | PD-1 … PD-18 |

## Acceptance → tests (local, 19 Oct 2026)

| Run | Command | Result |
|---|---|---|
| P01-D suite (real app, real local Mongo) | `APP_ENV=test MONGO_URL=mongodb://localhost:27017 DB_NAME=equinesync_test python -m pytest backend/tests/test_privileged_session_p01d.py -q -p anyio` | **18 passed** |
| Broad in-process regression: P01-D, identity (MFA), P01-E, P01-F, P01-G, the 36 fixture-edited suites, tenancy, minor-contact, route-lock, service-register / mascot guard, brand-spelling | one run | **750 passed**, 3 failed in the specimens script test before its fake operator carried the verdict; **33 passed** after |
| Live-API suites against a local uvicorn (`server:app` :8001, local Mongo, `DISABLE_*` set) | admin2, admin3, admin4, admin4b, admin5, admin6, admin7b, 15b, directive23, the two 15e cases | 347 passed, 7 failed: 2 need `STRIPE_API_KEY` on the server (environmental), 3 need a seeded `primary` barn this database lacks (F-P01D-5, before and after), 2 asserted the pre-D-03 "role alone bypasses" rule and now establish a session; re-run of those two with admin2 and admin6: **71 passed** |
| Frontend (CI Jest command): admin pages, auth context, MFA card, customer login MFA | `CI=true npm test -- --watchAll=false --ci src/pages/admin src/context src/components/MfaCard.test.jsx src/pages/Login.mfa.test.jsx …` | **154 passed** (new: `AdminLayout.privilegedSession.test.jsx` 10) |
| Guards | `check_brand_spelling.py --root .`; whitespace (CRLF allowance, review archives excluded); backlog / register structure | recorded in the handoff |

Not run here: the whole backend non-live set under the known-failure gate (CI), the whole frontend suite (CI), any staging or production action. The eight lesson-completion cases in `test_trainer_billing_packages.py` fail on this standalone Mongo before and after this packet (they need a replica set for transactions).

## What this is not

Not Founder acceptance of P01-D, not ADM-003 completion, not APG-01 closure, not a permission-policy change (D-02 / D-05), not a staging capture, not a production promotion or any live action. No production account was touched; the operator script was run only against a fake database and the local test database.

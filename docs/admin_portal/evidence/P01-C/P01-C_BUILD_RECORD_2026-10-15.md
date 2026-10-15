# P01-C build record: admin sign-in completes the MFA challenge (ADM-003 part 1)

Builder: Claude Code. Reviewer: Codex. Technical review is not Founder acceptance. Built 15 Oct 2026 on a branch from `main` `ba6fc64` under `PACKET_P01-C_ADM-003.md` and the Founder's instruction of 15 Oct.

## The defect (APG-00 findings S9, F-06-12, F-06-13)

`frontend/src/pages/admin/AdminLogin.jsx` called `AuthContext.login()` and treated its reply as a signed-in user. When the account has a second factor, the server answers `{mfa_required, challenge}` with no session; the page did nothing with it, so an MFA-enrolled platform account could not enter the portal through this page. The page also ignored the `?redirect=` that `AdminLayout` appends when an unauthenticated visit is bounced to it, always landing on the dashboard. Its header comment still said "no MFA in this phase".

## The change (frontend only)

| Item | Change |
|---|---|
| MFA step | when `login()` returns `mfa_required`, the form becomes the code step (authenticator or recovery code; "Start over"); the trimmed code goes through the existing `AuthContext.verifyMfa(challenge, code, false)` |
| No trusted-device offer | the admin surface never sends `remember_device: true`; whether a platform role may skip the code is policy (D-03 / P01-D) |
| Failure handling | 401 "That code did not match" keeps the code step; 401 "Sign in again" (expired or spent challenge) and 423 (locked) return to the credentials step; server messages are shown as received |
| Safe internal redirect | `safeRedirectTarget(raw)`: honoured only for `/admin/portal/<segments>` with no scheme, host, dot segment, query, fragment, space or backslash, and not the login page or bare portal root; otherwise `/admin/portal/dashboard`. Applied after a successful sign-in and to the already-signed-in bounce |
| Access rule | unchanged: a signed-in user without a valid `platform_role` sees `AdminForbidden` here, whatever the redirect says; navigation on success is explicit |
| Backend, routes, policy | unchanged |

## Acceptance cases → tests (`frontend/src/pages/admin/AdminLogin.test.jsx`, 31 cases)

| Case | Result |
|---|---|
| AL-1 platform admin without MFA → dashboard; `verifyMfa` not called | PASS |
| AL-2 wrong password → message, no navigation, submit re-enabled | PASS |
| AL-3 challenge → code step (credentials hidden, submit disabled until a code, "Verify code"); trimmed code with `remember_device=false`; navigates to the safe redirect | PASS |
| AL-4 no remember-this-device control | PASS |
| AL-5 wrong code → message, still on the code step | PASS |
| AL-6 401 "Sign in again" and 423 → back to credentials | PASS (2) |
| AL-7 "Start over" | PASS |
| AL-8 customer completes the challenge → `AdminForbidden`, no navigation | PASS |
| AL-9 signed-in customer → `AdminForbidden`, no sign-in call | PASS |
| AL-10 signed-in platform admin → bounced to the safe redirect | PASS |
| AL-11 loading → nothing decided | PASS |
| AL-12 `safeRedirectTarget` table (18 inputs) | PASS (18) |
| AL-13 external redirect ignored after sign-in | PASS |

Run: `CI=true npm test -- --watchAll=false --ci` (the CI command), restricted to the file: 31 passed. Whole frontend component suite: 70 suites, 278 tests passed.

## Build (lint)

`CI=true npx craco build` (CI mode treats lint warnings as errors): compiled; the only warnings are "Failed to parse source map" notices for a third-party package under `node_modules/browser-common`, none for `src/`. Build output discarded (ignored path).

## Mutation check (`AdminLogin.jsx` restored and `cmp`-verified after each)

| Mutation | Tests failing |
|---|---|
| redirect validation removed | 12 |
| MFA step removed (the old behaviour) | 7 |
| forbidden check on success removed | 1 |
| expired/locked challenge reset removed | 2 |

## Limits

- Frontend behaviour against the existing `/auth/login` and `/auth/mfa/verify` contract, verified with a mocked `AuthContext`; no live sign-in was performed and no staging run is part of this packet.
- Whether a platform role must have MFA enrolled, step-up for privileged actions, and recovery/session/expiry policy proofs are P01-D and D-03.
- The frontend-tests CI job is not yet a required check (ci.yml note); the build job is.

## Not implied

Founder acceptance of P01-C, ADM-003 completion (part 2 remains), APG-01 closure, MFA policy (D-03), staging verification, production promotion.

# P01-C build record: admin sign-in completes the MFA challenge (ADM-003 part 1)

Builder: Claude Code. Reviewer: Codex. Technical review is not Founder acceptance. Built 15 Oct 2026 on a branch from `main` `ba6fc64` under `PACKET_P01-C_ADM-003.md` and the Founder's instruction of 15 Oct.

## The defect (APG-00 findings S9, F-06-12, F-06-13)

`frontend/src/pages/admin/AdminLogin.jsx` called `AuthContext.login()` and treated its reply as a signed-in user. When the account has a second factor, the server answers `{mfa_required, challenge}` with no session; the page did nothing with it, so an MFA-enrolled platform account could not enter the portal through this page. The page also ignored the `?redirect=` that `AdminLayout` appends when an unauthenticated visit is bounced to it, always landing on the dashboard. Its header comment still said "no MFA in this phase".

## The change (frontend only)

| Item | Change |
|---|---|
| MFA step | when `login()` returns `mfa_required`, the form becomes the code step (authenticator or recovery code; "Start over"); the trimmed code goes through the existing `AuthContext.verifyMfa(challenge, code, false)` |
| No trusted-device offer | the admin surface has no remember-device control and never sends `remember_device: true`, so it never creates a remembered device. **Integration limit (Codex R-415-02):** the unchanged `AuthContext.login` still forwards a device token saved by the customer sign-in, and the unchanged server may accept it in place of a code (`routes/auth.py`, trusted-device branch); the admin page does not suppress that. Whether a platform role may skip the code at all is policy (D-03 / P01-D) |
| Start over during a pending verification (Codex R-415-01) | the button is disabled and its handler returns while `submitting`; the code step stays until the verification settles, because that request still owns the session it may establish. Before any verification, and after a retryable failure, Start over works |
| Failure handling | 401 "That code did not match" keeps the code step; 401 "Sign in again" (expired or spent challenge) and 423 (locked) return to the credentials step; server messages are shown as received |
| Safe internal redirect | `safeRedirectTarget(raw)`: honoured only for `/admin/portal/<segments>` with no scheme, host, dot segment, query, fragment, space or backslash, and not the login page or bare portal root; otherwise `/admin/portal/dashboard`. Applied after a successful sign-in and to the already-signed-in bounce |
| Access rule | unchanged: a signed-in user without a valid `platform_role` sees `AdminForbidden` here, whatever the redirect says; navigation on success is explicit |
| Backend, routes, policy | unchanged |

## Acceptance cases → tests (`frontend/src/pages/admin/AdminLogin.test.jsx`, 35 page cases, plus 2 integration cases in `frontend/src/context/AuthContext.deviceToken.test.jsx`)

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
| AL-14 pending verification: Start over disabled, click keeps the code step, no navigation | PASS |
| AL-15 delayed success: code step shown until settled, then the safe redirect exactly once | PASS |
| AL-16 retryable failure: controls re-enabled, Start over returns to credentials | PASS |
| AL-17 Start over enabled before any verification | PASS |
| Integration limit, `AuthContext.deviceToken.test.jsx` (real `AuthProvider`, mocked `api`): a saved device token is forwarded and an accepted session asks no code; without a token the challenge is returned | PASS (2) |

Run: `CI=true npm test -- --watchAll=false --ci` (the CI command), restricted to the file: 35 passed (31 at `0fc1595`, four added for R-415-01); `AuthContext.deviceToken.test.jsx`: 2 passed. Whole frontend component suite: 71 suites, 284 tests passed (70 / 278 at `0fc1595`). CI-mode build re-run after the corrections: compiled, rc 0, no `src/` lint findings.

## Build (lint)

`CI=true npx craco build` (CI mode treats lint warnings as errors): compiled; the only warnings are "Failed to parse source map" notices for a third-party package under `node_modules/browser-common`, none for `src/`. Build output discarded (ignored path).

## Mutation check (`AdminLogin.jsx` restored and `cmp`-verified after each)

| Mutation | Tests failing |
|---|---|
| redirect validation removed | 12 |
| MFA step removed (the old behaviour) | 7 |
| forbidden check on success removed | 1 |
| expired/locked challenge reset removed | 2 |
| R-415-01 guard removed (Start over enabled while pending; `0fc1595` behaviour) | 2 (AL-14, AL-15) |

## Limits

- Frontend behaviour against the existing `/auth/login` and `/auth/mfa/verify` contract, verified with a mocked `AuthContext`; no live sign-in was performed and no staging run is part of this packet.
- Whether a platform role must have MFA enrolled, step-up for privileged actions, remembered-device policy for platform roles, and recovery/session/expiry policy proofs are P01-D and D-03.
- The page cannot cancel a verification request already sent; it only refuses to present a restart while one is pending. Session cancellation policy is outside this packet (Codex R-415-01).
- The frontend-tests CI job is not yet a required check (ci.yml note); the build job is.

## Not implied

Founder acceptance of P01-C, ADM-003 completion (part 2 remains), APG-01 closure, MFA policy (D-03), staging verification, production promotion.

## Codex REWORK at `0fc1595` (15 Oct 2026)

| Finding | Correction |
|---|---|
| R-415-01 (P2) Start over enabled during a pending verification left a disabled credentials form while the earlier request could still establish a session and navigate | `startOver()` returns while `submitting`; the button is `disabled={submitting}`; AL-14..AL-17 with deferred responses |
| R-415-02 (P3) "the server is always asked for the code" and "no trusted-device skip" overstated the change | comment, packet, backlog and handoff now say: no remember-device control and `remember_device=false` when challenged; the unchanged `AuthContext.login` still forwards a saved device token the server may accept; policy is P01-D / D-03. `AuthContext.deviceToken.test.jsx` pins the forwarded token |
| Pack | `reviews/codex_pr415_rework_0fc1595_2026-10-15/` |

## Review, merge and acceptance (15 Oct 2026)

| Item | Value |
|---|---|
| Codex | REWORK R-415-01/02 at `0fc1595`; **APPROVED at `8c3d40d`** (#415). Packs: `reviews/codex_pr415_rework_0fc1595_2026-10-15/`, `reviews/codex_pr415_approval_8c3d40d_2026-10-15/` |
| Merge | squash auto-merge pinned to `8c3d40d` after the Founder's GitHub approval; merged as `353c200`, single parent `ba6fc64`, `git diff 8c3d40d 353c200` empty |
| Founder | "Founder accepts P01-C / ADM-003 part 1 at 8c3d40d within the reviewed scope and documented local-test limitations" (15 Oct 2026), recorded as D-19. ADM-003 stays in progress; part 2 is P01-D (D-03) |
| N-415-01 | the acceptance heading above corrected from "31 cases" to 35 page cases plus 2 integration cases |
| Not implied | ADM-003 completion, APG-01 closure, D-03, staging verification, production promotion |

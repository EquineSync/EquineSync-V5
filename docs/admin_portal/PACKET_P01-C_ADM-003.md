# Build packet P01-C: admin sign-in completes the MFA challenge (ADM-003 part 1, findings S9 / F-06-12)

```text
Gate: APG-01 / review checklists RV-02, RV-B, RV-D, RV-H, RV-I, RV-04, RV-05, RV-07, RV-08
Task: ADM-003 Complete Founder admin MFA login and privileged policy (part 1 of 2)
Owner: Claude Code builds; Codex reviews. Accountable: Founder.
Status: BUILT 15 Oct 2026 on the Founder's instruction of 15 Oct ("complete the
  admin MFA challenge, honor safe internal redirects, and add regression tests
  for successful and failed sign-in flows. Preserve existing access
  restrictions. Leave mandatory MFA enrollment and step-up policy to P01-D and
  decision D-03"); Codex REWORK R-415-01 (Start over during a pending
  verification) and R-415-02 (trusted-device wording) at 0fc1595 applied; in
  Codex delta review. Packet row: APG-00_FIXTURES.md §3 (P01-C, small / high).

Problem (APG-00 findings S9 and F-06-12):
  frontend/src/pages/admin/AdminLogin.jsx could not complete an MFA challenge:
  it called login() and, when the server answered {mfa_required, challenge}
  instead of a session, treated the reply as a signed-in user with no platform
  role (nothing happened; the Founder's MFA-enrolled account could not enter
  the portal). It also ignored the ?redirect= that AdminLayout sends when an
  unauthenticated visit is bounced to the login page, always landing on the
  dashboard.

Scope (frontend only; no backend, policy or route change):
  AdminLogin.jsx
    - MFA step: when login() returns mfa_required, the form becomes the code
      step (authenticator code or recovery code, "Start over"); the code is
      sent through the existing AuthContext.verifyMfa(challenge, code, false).
      The page offers no remember-device control and passes
      remember_device=false when challenged, so it never creates a remembered
      device. The existing remembered-device handling in AuthContext.login is
      unchanged: a device token saved by the customer sign-in is still
      forwarded with the credentials and the server may accept it in place of a
      code. Whether a platform role may skip the code at all is policy (D-03 /
      P01-D). "Start over" is unavailable while a verification request is in
      flight: that request still owns the session it may establish, so the
      code step stays until it settles (Codex R-415-01).
    - Failure handling: a wrong code (401 "That code did not match") keeps the
      code step; an expired or spent challenge (401 "Sign in again") or a
      locked challenge (423) returns to the credentials step; every server
      message is shown as received.
    - Safe internal redirect: ?redirect= is honoured only when it is a plain
      path inside the portal (/admin/portal/<segments>, no scheme, host, dot
      segment, query, fragment, space or backslash, and not the login page);
      anything else lands on /admin/portal/dashboard. Applied after a
      successful sign-in and to the already-signed-in bounce.
    - Access rule unchanged: a signed-in user without a valid platform_role sees
      AdminForbidden here, whatever the redirect says. Navigation on success
      is explicit (as the customer login does), not left to a re-render.
    - The stale header comment ("no MFA in this phase", F-06-13) is replaced.
  AdminLogin.test.jsx (new): the cases below.
  Out of scope (P01-D, D-03): requiring MFA enrolment for a platform role,
    step-up for privileged actions, server-side enforcement, recovery-code
    policy, session revocation and expiry proofs beyond what the existing
    backend tests cover.

Acceptance cases (frontend/src/pages/admin/AdminLogin.test.jsx):
  AL-1 platform admin without MFA: login called with the credentials; navigates
       to the dashboard; verifyMfa not called.
  AL-2 wrong password: the server's message is shown; no navigation; still on
       the credentials step; submit re-enabled.
  AL-3 challenge: the form becomes the code step (credentials hidden, submit
       disabled until a code is typed, label "Verify code"); the trimmed code is
       sent with remember_device=false; navigation goes to the safe redirect.
  AL-4 no remember-this-device control on the admin surface.
  AL-5 wrong code: message shown, still on the code step, no navigation.
  AL-6 401 "Sign in again" and 423: message shown, back to the credentials
       step, no navigation.
  AL-7 "Start over" abandons the challenge without calling verifyMfa.
  AL-8 a customer account that completes the challenge sees AdminForbidden; no
       navigation.
  AL-9 a signed-in customer sees AdminForbidden with no sign-in call.
  AL-10 an already-signed-in platform admin is bounced to the safe redirect.
  AL-11 while the session is loading nothing is decided.
  AL-12 safeRedirectTarget table (18 inputs): safe paths honoured (trailing
       slash removed); null / empty / the login page / the bare portal root /
       customer paths / absolute URLs / protocol-relative / dot segments /
       query / fragment / javascript: / backslash / space / leading space all
       land on the dashboard.
  AL-13 an external redirect in the URL is ignored after sign-in.
  AL-14 (R-415-01) while a verification is pending: Start over is disabled and a
       click keeps the code step; submit shows "Signing in…"; no navigation.
  AL-15 a delayed success after that period still lands on the safe redirect,
       exactly once, with the code step shown until it settled.
  AL-16 a retryable failure re-enables submit and Start over, and Start over then
       returns to the credentials step.
  AL-17 Start over is enabled before any verification is sent.
  Integration limit (R-415-02), frontend/src/context/AuthContext.deviceToken.test.jsx:
       the unchanged AuthContext.login forwards a saved device token with the
       credentials and, when the server returns a session, no code is asked;
       without a token the challenge is returned to the caller.
  Regression: the whole frontend component suite (CI job frontend-tests); the
    production build in CI mode (lint warnings are errors).

Data change: none. Rollback: revert the commit.
Authority: build/review under the standing build assignment; merge per the
  Founder's auto-merge instruction after Codex review and GitHub approval.
```

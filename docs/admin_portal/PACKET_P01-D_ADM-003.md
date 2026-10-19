# Build packet P01-D: the privileged session (ADM-003 part 2, decision D-03)

```text
Gate: APG-01 / review checklists RV-02, RV-B, RV-D, RV-H, RV-I, RV-04, RV-05, RV-07, RV-08
Task: ADM-003 Complete Founder admin MFA login and privileged policy (part 2 of 2)
Owner: Claude Code builds; Codex reviews. Accountable: Founder.
Authority: decision D-03, accepted with amendments by the Founder on 15 Oct 2026
  (APG_DECISION_LOG.md), implementation authority only; third in the accepted
  build order (P01-E → P01-F → P01-D → P01-E2 → P01-H). Started 19 Oct 2026 on
  the Founder's instruction of 19 Oct ("P01-D is next, under the accepted
  D-03 policy", six bullets) on a branch from main 65b550e (the #464 merge).
Status: BUILT 19 Oct 2026; awaiting Codex technical review; auto-merge off.
  Not Founder acceptance, not ADM-003 completion, not APG-01 closure, not a
  staging or production action. Packet row: APG-00_FIXTURES.md §3 (P01-D,
  medium / high).

Problem (APG-00 S9 / F-06-12 second half; ADM-003 acceptance):
  Before this packet a platform role was sufficient: a password sign-in
  (or a remembered device) reached every privileged endpoint; nothing
  recorded whether the sign-in had completed a second factor, nothing
  expired a privileged session apart from the 4-hour access token (which a
  refresh renewed indefinitely), no sensitive action asked for a fresh
  factor, and the factor itself could be replaced or turned off from any
  signed-in session. P01-C (part 1) made the admin sign-in page able to
  complete the challenge; the server still accepted a session that had not.

D-03 as accepted (1)–(6) → what this packet does:
  (1) Enrolment and proof that THIS session completed MFA. core/privileged_session.py
      opens a session row at sign-in for every platform-role holder with the
      factors used (amr: pwd / otp / recovery / device); the access and refresh
      tokens carry sid, amr and auth_time. core/auth.get_current_user and the
      auth router's dependency evaluate the row on every request by a
      platform-role holder and attach the verdict (_privileged_session). The
      gate every privileged route passes through, core/permissions.
      require_platform_role, refuses without an ok verdict (fail closed when
      absent). An un-enrolled platform account keeps ordinary access and is
      refused with enrolment_required; enrolling does not upgrade the sign-in
      (the next sign-in with a code holds the privileged session).
  (2) A remembered device never substitutes, server-side, whatever page
      signed in. /auth/login ignores a device token for a platform-role
      account (audited auth.login.mfa_device_ignored) and always challenges;
      /auth/mfa/verify issues no device token for one; a session whose
      factors are not strong (otp / recovery) is refused as mfa_not_proven.
  (3) 30 min idle / 12 h absolute. The verdict checks auth_time + 12 h and
      the row's last privileged activity + 30 min; an expired session is
      marked revoked (expired_idle / expired_absolute) so every later request
      answers the same. A refresh carries the same claims forward (same sid,
      same auth_time) and touches nothing; privileged activity is recorded
      by the gate (fire-and-forget; a lost write only shortens the window);
      the admin shell's health poll (/admin/portal/health) is excluded from
      activity. Ordinary access on the same token is unchanged by expiry.
  (4) 10-minute step-up, bound to user and session. POST /auth/mfa/step-up
      re-verifies a code (or consumes a recovery code) for the current
      session and records step_up_at on its row; a sign-in with a strong
      factor is itself a step-up. enforce_step_up refuses (step_up_required)
      unless step_up_at is within 10 minutes on this session. Applied to the
      sensitive / critical set: every FAIL_CLOSED_ACTION of D-08 (money,
      messaging, critical: 16 handlers incl. the two editor aliases through
      their wrapped handlers), the care-reminders run, plus (5) below.
  (5) MFA replacement and recovery protected like portal access; the
      restricted recovery path kept. For a platform-role account, re-enrolling
      (/auth/mfa/enroll + /confirm while enabled) and turning the factor off
      (/auth/mfa/disable) need an ok privileged session with a fresh step-up;
      turning it off revokes every privileged session. First enrolment stays
      open to the signed-in account. Recovery: a vault-held recovery code
      signs in with a privileged session (amr recovery) and counts as the
      step-up, so the factor can be replaced within 10 minutes; when no code
      is left, scripts/reset_platform_mfa.py (dry run, then --apply; refuses
      customers and un-enrolled accounts; clears the factor, ends every
      session, writes one audit row auth.mfa.reset_by_operator; prints no
      secret) followed by password sign-in → enrolment → sign-in with a code.
      Runbook: docs/admin_portal/PLATFORM_MFA_RECOVERY_RUNBOOK.md (A and B);
      both paths tested end to end (PD-12, PD-13, PD-14).
  (6) Ordinary customer access unchanged; every privileged endpoint covered,
      including outside /admin/portal. Customers never carry a verdict, keep
      their remembered devices and their self-service factor settings
      (PD-3, PD-11, PD-16). Coverage (PD-18 guards it by source scan):
        - every require_platform_role call site (72 in routes/ and core/):
          the 94 platform-gated routes of the APG-00 matrix, under
          /admin/portal and outside it (admin_billing, admin_review,
          retention, admin_billing_actions, subscription_emails, admin,
          provider_care_reminders via its own gate, service_provider_payments,
          trainer_billing_packages);
        - the four custom has_platform_role gates (admin_billing_actions
          _require_platform_billing_authority, trainer_billing_packages
          resync, provider_care_reminders run, service_provider_payments
          run) call enforce (the two runs: enforce_step_up / enforce);
        - the product routes with a platform branch fall back to the member
          branch without a privileged session: pulse (global counts),
          minor-contact restrictions admin branch, the live founder-proof
          checkout branch; core/tenancy's facility-gate bypass and
          core/account_route_context's disabled-facility bypass likewise.
      D-02 / D-05 permission policy is untouched: no role gains or loses a
      route; the session requirement is added in front of the existing
      role checks.

Scope (files):
  backend/core/privileged_session.py (new): open_session, evaluate, enforce,
    enforce_step_up, ok, touch_activity, record_step_up, revoke, revoke_all,
    ensure_indexes; constants IDLE_MINUTES 30, ABSOLUTE_HOURS 12,
    STEP_UP_MINUTES 10, HEADER X-Privileged-Session, REFUSALS (codes →
    403 + message); every refusal is audited as a permission.denied row
    (capability admin:privileged_session / admin:step_up).
  backend/core/auth.py: create_token(session_claims); get_current_user
    attaches the verdict for platform-role holders.
  backend/routes/auth.py: create_token(session_claims); the router's own
    dependency attaches the verdict; _issue_session opens the session
    (amr); login ignores a device token for a platform role; mfa_verify
    (amr otp / recovery; no device token for a platform role);
    POST /auth/mfa/step-up (new); enrol / confirm / disable protections for
    platform roles and revoke_all on disable; refresh carries the claims;
    logout revokes the session, logout-all every session; sign-up opens a
    pwd session; /auth/me reports {ok, code, step_up_at, auth_time}.
  backend/auth_security.py: refresh tokens store session_claims.
  backend/core/permissions.py: require_platform_role → enforce + touch.
  backend/core/helpers.py: _privileged_session in USER_SECRET_FIELDS (never
    serialised); backend/scripts/apg_p01a_staging_specimens.py forbidden set.
  backend/core/lifespan.py: privileged_sessions indexes at startup.
  backend/routes/admin_billing_actions.py (8 handlers + the custom gate),
    subscription_emails.py, admin.py, retention.py (3), admin_portal/users.py
    (suspend), admin_portal/facilities.py (disable), provider_care_reminders.py,
    service_provider_payments.py, trainer_billing_packages.py: step-up / enforce.
  backend/routes/pulse.py, minor_contact_restrictions.py, subscriptions.py,
    core/tenancy.py, core/account_route_context.py: platform branches need ok.
  scripts/reset_platform_mfa.py (new); docs/admin_portal/PLATFORM_MFA_RECOVERY_RUNBOOK.md (new).
  frontend/src/pages/admin/AdminLayout.jsx: reads the X-Privileged-Session
    header off every refused response (interceptor installed while mounted)
    and the sign-in's own state from /auth/me; shows the enrolment panel
    (MfaCard) for enrolment_required, the StepUpDialog for step_up_required
    (code → /auth/mfa/step-up; the action is never retried by the shell), and
    "Sign in again" (with redirect back) for the ended / unproven codes; the
    health poll stops while a code is shown. frontend/src/pages/admin/
    StepUpDialog.jsx (new).
  backend/tests/privileged_session_support.py (new): proven_verdict() for
    fabricated platform users (the verdict the authentication layer attaches;
    sid None so no activity write) and establish_privileged_session(db, uid)
    for real-database suites (enrolled user, ok row, token with claims).
  Existing suites: 36 in-process suites' fabricated platform users carry
    proven_verdict() (82 literals; the fake dependency stands in for the whole
    authentication layer); the live-API admin suites' _admin_session helpers
    and 15e's _mint_user establish a session; admin3 / admin4b cases that
    asserted the pre-D-03 "role alone bypasses" rule establish one; the
    specimens script test's fake operator carries the verdict.

Out of scope (named, not done):
  Restricting first enrolment of a platform-role account (F-P01D-1 below).
  A per-request step-up prompt that retries the refused action (the shell
    tells the person to repeat it).
  Granting platform roles only to enrolled accounts in the bootstrap script.
  The permission matrix (D-02 / D-05), P01-E2 and P01-H.
  Staging capture (no staging action in this packet).

Acceptance cases → tests:
  backend/tests/test_privileged_session_p01d.py (18, through the real
    application over the real database; 18 passed locally):
    PD-1 un-enrolled platform role: ordinary access kept; five privileged
      routes (portal and outside) refuse enrolment_required; /auth/me
      reports it; the denial is audited.
    PD-2 enrolling does not upgrade the password session (mfa_not_proven);
      the next sign-in with a code holds the session (row amr [pwd, otp],
      mfa_proven_at, step_up_at; token claims match).
    PD-3 a customer keeps the remembered device; a platform account gets no
      device token and a listed device token is ignored (challenge issued,
      audited).
    PD-4 a token without a session, with an unknown sid, or a row without
      factor proof is refused (no_session / mfa_not_proven).
    PD-5 31 minutes idle → expired_idle, row revoked, ordinary access intact,
      a fresh sign-in restores privilege.
    PD-6 12 h + 1 s absolute → expired_absolute even with recent activity;
      11 h 59 min is fine.
    PD-7 refresh: same sid / auth_time / amr; last_activity_at untouched;
      one row; the rotated refresh token keeps the claims; after the absolute
      clock a refreshed token is refused.
    PD-8 the health poll leaves last_activity_at alone; a privileged request
      advances it.
    PD-9 step-up: fresh after sign-in; refused after 11 minutes and audited;
      reads unaffected; a wrong code refused; a second session's step-up does
      not satisfy the first; a code confirms it; a recovery code counts and is
      consumed; no step-up on a revoked session.
    PD-10 logout revokes the privileged session (revoked), ordinary access
      continues until the token expires; logout-all ends every token and row.
    PD-11 platform-role enrol / disable refused without a fresh step-up
      (step_up_required, factor untouched); allowed after one; disabling ends
      privileged sessions (enrolment_required next); a customer's enrol /
      disable unchanged.
    PD-12 recovery code sign-in → privileged session (amr recovery) → factor
      replaced within the window → old secret and old codes invalid, new ones
      work.
    PD-13 reset script (fake database): refuses a customer (3), an
      un-enrolled platform account (4), an unknown email (2); dry run writes
      nothing; --apply clears the four factor fields, bumps session_version,
      revokes this user's refresh tokens and privileged sessions only, writes
      one audit row with operator / reason / ticket / before / after; no
      secret in the output or the row.
    PD-14 reset script on the real database → every session ended; password
      sign-in → enrolment_required → enrol → sign-in with a code → privileged.
    PD-15 retention policy, fee tiers and KYC accounts (outside the portal)
      refuse no_session on a bare token and serve the session; the
      care-reminders run (custom gate) refuses step_up_required / no_session;
      pulse serves the platform branch only on a privileged session.
    PD-16 a customer: no verdict on /auth/me, token has sid and amr [pwd], no
      row, pulse and portal-forbidden unchanged, no header on the 403.
    PD-17 the verdict never reaches a client (/auth/me, portal user list);
      _privileged_session is in USER_SECRET_FIELDS.
    PD-18 source guard: the gate enforces + touches; every other platform
      check in routes/ and core/ goes through enforce / ok / evaluate; every
      FAIL_CLOSED_ACTION handler enforces the step-up.
  frontend/src/pages/admin/AdminLayout.privilegedSession.test.jsx (10): ok
    session renders the shell and installs the interceptor; enrolment panel
    from /auth/me (no health poll); five ended / unproven codes → "Sign in
    again" with the redirect back and the ordinary-access sentence; step-up
    dialog over the shell, code → /auth/mfa/step-up once, "repeat the
    action", no retry; wrong code keeps the dialog; a customer still sees
    the forbidden page.

Limitations recorded:
  F-P01D-1 First enrolment of a never-enrolled platform-role account is
    allowed from a password-only sign-in (there is no code to give). Someone
    holding that password could enrol their own authenticator. The bound is
    to grant platform roles only to already-enrolled accounts (the bootstrap
    script and D-02 / D-04 role assignment); not changed here.
  F-P01D-2 Activity is recorded fire-and-forget; a lost write shortens the
    idle window (fail-safe direction), it never extends it.
  F-P01D-3 Expiry closes privileged use; the same access token keeps
    ordinary customer access until its own expiry (D-03 (6)). A sign-in
    that should lose all access uses logout-all or the operator reset.
  F-P01D-4 The admin shell asks for the step-up and then asks the person to
    repeat the action; it does not replay the refused request.
  F-P01D-5 The live-API admin suites (never run in CI) assume a seeded
    database with a `primary` barn; two admin3 / admin4 cases fail locally on
    this database for that reason, before and after this packet.
```

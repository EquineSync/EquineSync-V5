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
Status: BUILT 19 Oct 2026 (bddc715); Codex REWORK R-465-01..08 (review of
  bddc715, pack stored under reviews/codex_pr465_rework_bddc715_2026-10-19/)
  applied the same day on the branch [historical status, 19 Oct 2026].
  CURRENT (22 Oct 2026): #465 merged as 314842e (tree 38127ac identical to
  7b6a422); the Founder accepted P01-D under D-25; ADM-003 is complete within
  the recorded scope. Codex approved c81f918 and d90c924; the merged head
  7b6a422 (those plus main dcac8e0 / cfeae79, no P01-D overlap) had no Codex
  identity check. Not APG-01 closure, not D-02 / D-05 enforcement (P01-H),
  not a staging or production action. Packet row:
  APG-00_FIXTURES.md §3 (P01-D, medium / high). Dispositions: section
  "Codex R-465 rework" at the end of this packet.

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
      re-verifies a code (or consumes a recovery code by one atomic,
      acknowledged removal) for the current session and records step_up_at
      on its row; a sign-in with a strong factor is itself a step-up.
      enforce_step_up refuses (step_up_required) unless step_up_at is within
      10 minutes on this session. The inventory it applies to is ONE named
      set, core/privileged_session.STEP_UP_ACTIONS (41 routes since R-465-M01) plus
      STEP_UP_ON_APPLY_ACTIONS (2 apply-only routes), by class:
        money (7): the five D-08 money actions, the dunning tick, the
          reconcile of an uncertain operation;
        messaging (4): email pass, care-reminders run, KYC reminders run,
          provider-invoices run (materialises invoices and sends reminders);
        critical (6): tenant reset, legal hold place / lift, user suspend,
          facility disable, POST /api/seed (destructive maintenance);
        access change (7): user approve / reject / reactivate, facility
          re-enable, grant-facility-access, review-queue approve / reject;
        financial policy (4): provider and practice fee tier, barn platform
          fee, KYC eligibility override;
        financial repair (4): generic resync, subscription resync,
          trainer-package resync, payouts backfill;
        aliases (6): the editor-command aliases of approve / reject / suspend
          / reactivate / disable / re-enable (the alias calls the wrapped
          handler, and the central check matches the alias path);
        apply-only (2): retention run and recovery rewrap step up on an
          apply run, never on a dry run (their handlers decide from the body).
      Sources of the set: the D-08 fail-closed actions, every D-08a
      fail-closed action whose Founder note names the D-03 step-up, the
      financial-repair routes Codex named (R-465-01), the facility-access
      grant and the review-queue decisions. Not in the set, on purpose:
      administrative mutations D-08a classes without a step-up note (support
      status / assign / notes, facility profile edit, request-info, webhook
      event note, KYC review record) and the push-proof self-send (verdict
      only, below). Two layers enforce it: every inventory handler calls
      enforce_step_up before its first effect, and `enforce` itself (every
      platform gate) refuses a stale step-up on an inventory route, decided
      from the request's method and path when the verdict was evaluated, so
      an alias or shared entry point is covered where a handler was missed.
      PD-18 guards both layers by source; PD-19 proves the whole set
      behaviourally: a stale step-up is refused with zero database effects
      (only the denial row may be written), a bare token is refused, a fresh
      step-up passes the gate, dry runs do not step up, the alias is refused
      like its handler.
  (5) MFA replacement and recovery protected like portal access; the
      restricted recovery path kept. For a platform-role account, re-enrolling
      (/auth/mfa/enroll + /confirm while enabled) and turning the factor off
      (/auth/mfa/disable) need an ok privileged session with a fresh step-up;
      turning it off revokes every privileged session. First enrolment stays
      open to the signed-in account. Recovery: a vault-held recovery code
      signs in with a privileged session (amr recovery) and counts as the
      step-up, so the factor can be replaced within 10 minutes; when no code
      is left, backend/scripts/reset_platform_mfa.py (run as
      `cd backend && python -m scripts.reset_platform_mfa`; dry run, then
      --apply). The reset is one recorded operation (collection
      platform_mfa_resets, intent written first): one acknowledged write
      clears the factor, bumps session_version and stamps session_barrier_at
      on the account; from that stamp the verdict refuses every session that
      began earlier (revoked) and /auth/refresh refuses every refresh token
      issued earlier, whether or not the per-row revocations that follow
      ever land; then the pre-barrier refresh tokens and sessions are revoked,
      one audit row auth.mfa.reset_by_operator (id derived from the operation
      id) is written, and every outcome is read back before DONE. Any failure
      or lost acknowledgement leaves the operation recorded as incomplete
      (exit 6); re-running the same command resumes it, recognises a landed
      write by the operation id it carries (never repeats it, never reads a
      failed acknowledgement as "not written") and finishes the remaining
      steps; nothing is printed or stored but facts. Recovery codes: one
      atomic conditional claim (core/mfa.claim_recovery, bound to the
      factor generation) shared by sign-in, step-up and turn-off, so a code
      is consumed exactly once and never restored by a concurrent request;
      an unknown storage outcome grants nothing (503). The replacement path
      exists on the real settings surface: MfaCard's "Replace authenticator"
      (step-up prompt inline when the server asks; the old factor and codes
      work until confirmation). Runbook:
      docs/admin_portal/PLATFORM_MFA_RECOVERY_RUNBOOK.md (A: vault code →
      replace from Account; B: operator reset); tested end to end (PD-12,
      PD-13, PD-14, PD-21, PD-22, PD-22b, PD-23, MfaCard.test.jsx).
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
        - every mounted module, root-level ones included (R-465-02): the
          notifications router's push-proof self-send has a platform branch
          that now requires the verdict (no step-up: it sends only to the
          caller's own registered device; named in
          privileged_session.VERDICT_ONLY_PLATFORM_BRANCHES); PD-18 scans
          every .py under backend/ except tests and scripts and checks every
          module server.py imports is in the scan.
      D-02 / D-05 permission policy is untouched: no role gains or loses a
      route; the session requirement is added in front of the existing
      role checks.
      The browser contract (R-465-06): the API exposes X-Privileged-Session
      (and X-Request-ID) through Access-Control-Expose-Headers, so the admin
      shell on its own origin reads the refusal code; the sign-in responses
      (/auth/login, /auth/mfa/verify) carry the same privileged_session state
      as /auth/me, so the shell needs no reload to learn it (PD-24).

Scope (files):
  backend/core/privileged_session.py (new): open_session, evaluate (method
    + path → step_up_needed; the session barrier), enforce (central step-up
    check), enforce_step_up, ok, touch_activity, record_step_up, revoke,
    revoke_all, ensure_indexes, public_state, requires_step_up; the
    STEP_UP_ACTIONS / STEP_UP_ON_APPLY_ACTIONS / STEP_UP_ALIASES /
    VERDICT_ONLY_PLATFORM_BRANCHES inventory; constants IDLE_MINUTES 30,
    ABSOLUTE_HOURS 12, STEP_UP_MINUTES 10, HEADER X-Privileged-Session,
    BARRIER_FIELD session_barrier_at, REFUSALS (codes → 403 + message);
    every refusal attempts a permission.denied row (capability
    admin:privileged_session / admin:step_up) fire-and-forget: the refusal
    never depends on the row, and a 403 is not proof the row persisted.
  backend/core/mfa.py: claim_recovery (atomic conditional claim),
    RecoveryClaimUnknown.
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
  backend/auth_security.py: refresh tokens store session_claims;
    consume_refresh_token refuses (and revokes) a token issued at or before
    the user's session_barrier_at.
  backend/core/permissions.py: require_platform_role → enforce + touch.
  backend/core/helpers.py: _privileged_session in USER_SECRET_FIELDS (never
    serialised); backend/scripts/apg_p01a_staging_specimens.py forbidden set.
  backend/core/lifespan.py: privileged_sessions indexes at startup.
  backend/routes/admin_billing_actions.py (15 handlers + the custom gate),
    subscription_emails.py, admin.py (tenant reset; seed, which also calls
    the bare current-user dependency again instead of the Request-first
    wrapper that broke its manual credential check), retention.py (4, rewrap
    and run on apply), admin_portal/users.py (suspend, approve, reject,
    reactivate), admin_portal/facilities.py (disable, re-enable),
    admin_billing.py (grant-facility-access), admin_review.py (approve,
    reject), provider_care_reminders.py, service_provider_payments.py (run:
    step-up), trainer_billing_packages.py (resync: step-up): step-up / enforce.
  backend/notifications.py: the push-proof platform branch requires the verdict.
  backend/server.py: CORS expose_headers for X-Privileged-Session.
  backend/routes/pulse.py, minor_contact_restrictions.py, subscriptions.py,
    core/tenancy.py, core/account_route_context.py: platform branches need ok.
  backend/scripts/reset_platform_mfa.py (new; the durable, resumable
    operation above); docs/admin_portal/PLATFORM_MFA_RECOVERY_RUNBOOK.md (new).
  frontend/src/pages/admin/AdminLayout.jsx: reads the X-Privileged-Session
    header off every refused response (interceptor installed while mounted)
    and the sign-in's own state from /auth/me; shows the enrolment panel
    (MfaCard) for enrolment_required, the StepUpDialog for step_up_required
    (code → /auth/mfa/step-up; the action is never retried by the shell), and
    "Sign in again" for the ended / unproven codes. "Sign in again" is a real
    re-authentication (R-465-05): it ends the refused sign-in through
    AuthContext.logout (server-side revocation; the dirty-work guard still
    applies, a refused sign-out keeps the notice with the reason), after which
    the layout's unauthenticated branch sends the person to the sign-in page
    with the path to return to; the health poll stops while a code is shown.
    frontend/src/pages/admin/StepUpDialog.jsx (new).
  frontend/src/pages/admin/AdminLogin.jsx: a signed-in platform user whose
    privileged session is refused (user.privileged_session.ok === false) is
    not bounced to the portal; the form shows the reason and, on submit,
    ends that sign-in (logout) before signing in with password and code.
  frontend/src/components/MfaCard.jsx: "Replace authenticator" for an
    enrolled account (old factor kept until confirmation, new codes once);
    an inline step-up prompt when the server answers step_up_required (then
    the action is repeated); a sign-in-again notice for the ended codes;
    platform-aware copy (a platform role is never remembered; N-465-01) from
    a `platformRole` prop the Account page and the admin shell pass (the
    /auth/mfa response shape is pinned by test_identity_e5b and unchanged).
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
    PD-18 source guard, every mounted module (root-level included, every
      module server.py imports): the gate enforces + touches; every other
      platform check goes through enforce / ok / evaluate; `enforce` carries
      the central step-up check; every inventory route has exactly one
      handler and it calls enforce_step_up; every alias maps to a covered
      handler and is matched by the central check; the inventory is a
      superset of D-08's fail-closed actions and of every D-08a fail-closed
      action whose note names D-03; the verdict-only branch enforces the
      verdict.
    PD-19 the whole inventory through the real app: for each of the 32
      canonical routes a stale step-up → 403 step_up_required with no
      collection changed but the audit log; a bare token → no_session; a
      fresh step-up passes the gate; retention run and recovery rewrap step
      up on apply only; the reactivate alias is refused like its handler and
      changes nothing, then succeeds after a step-up.
    PD-20 the push-proof platform branch: bare token → no_session and no
      provider call (stubbed transport); a proven session sends once (no
      step-up: verdict-only); an expired session is refused; a barn admin's
      ordinary branch is untouched.
    PD-21 recovery claims: same code twice concurrently → exactly one; two
      distinct codes → both consumed (five left, not six); sequential reuse
      refused; a replaced generation's code refused; a storage error or an
      unacknowledged write raises and grants nothing; through the API six
      parallel step-ups with one code → one 200; sign-in and step-up racing
      for one code → one success; after replacement old codes refused; an
      unknown outcome → 503 with the step-up untouched; turning off with a
      recovery code goes through the claim.
    PD-22 partial reset (refresh revocation fails after the factor write):
      exit 6, operation incomplete, no audit row; the old access token
      refused (session_version), the old refresh token refused and revoked
      at the barrier though its row was never revoked; after password
      sign-in, re-enrolment and a code sign-in the OLD refresh token is
      still refused (Codex's counterexample) and the never-revoked old
      privileged row is refused by the verdict as revoked (session_barrier);
      the dry run reports the incomplete operation; the re-run finishes it
      without repeating the factor write (session_version bumped once), one
      audit row keyed by the operation, pre-barrier rows revoked, the
      post-barrier sign-in untouched; no secret in the output.
    PD-22b each remaining failure: the factor write lands but its
      acknowledgement is lost (recognised by the operation id, DONE, bumped
      once); the audit write fails (incomplete, then exactly one row);
      the session revocation fails (barrier already refuses; cleaned on
      re-run); the operation record cannot be written (nothing changes); a
      sign-in before the barrier refused and one after it fine; the role
      removed under the write (exit 5, nothing written, operation refused).
    PD-23 the documented launcher: `python -m scripts.reset_platform_mfa
      --help` from backend/ (exit 0), the runbook names that command, a
      synthetic dry run in a subprocess (exit 0, DRY RUN, no secret), an
      unknown email (exit 2), no database in the environment → refused.
    PD-24 cross-origin contract: a 403 with an Origin header carries
      Access-Control-Expose-Headers naming X-Privileged-Session (no_session
      and step_up_required cases); the sign-in responses report the state
      without sid; a customer's carry nothing.
  frontend/src/pages/admin/AdminLayout.privilegedSession.test.jsx (12): ok
    session renders the shell and installs the interceptor; enrolment panel
    from /auth/me (no health poll; "Sign in again with a code" calls
    logout); five ended / unproven codes → "Sign in again" is a button that
    calls logout; a refused sign-out keeps the notice with the reason; the
    registered interceptor turns the lower-cased exposed header into the
    shell's signal; step-up dialog over the shell, code → /auth/mfa/step-up
    once, "repeat the action", no retry; wrong code keeps the dialog; a
    customer still sees the forbidden page.
  frontend/src/pages/admin/AdminReauth.integration.test.jsx (9): real
    AuthProvider + AdminLayout + AdminLogin under a real router, API mocked
    with the documented shapes: for each ended / unproven code, "Sign in
    again" posts /auth/logout with the refresh token, clears the tokens, the
    credential form appears, password + code sign in (POST login, verify)
    and the portal renders the page the visit was headed to with the new
    tokens; first enrolment (enrolment_required → mfa_not_proven) the same;
    opening the login page directly with a refused session shows the form
    (no bounce) and ends that session before signing in; an ok session is
    untouched (no POST at all).
  frontend/src/pages/admin/AdminLogin.test.jsx (+7): five refused codes show
    the form with the reason, submit orders logout → login → verify →
    redirect; a refused sign-out keeps the form; an ok session still bounces.
  frontend/src/components/MfaCard.test.jsx (+3): platform account replaces
    the authenticator (step-up prompt, code, new secret, "old app keeps
    working until you confirm", new codes); an ended sign-in gets the
    sign-in-again notice; a customer reads the remembered-device copy and
    replaces without a step-up.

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
  F-P01D-6 Denial rows are best effort (N-465-02). Every refusal of the
    privileged-session gate attempts a permission.denied row through
    core.audit.record_denial, which schedules the write and swallows its
    failure; PD-1 and PD-9 observe a row landed on the local database, which
    proves the attempt, not durable persistence. The refusal itself never
    depends on the row. (The operator reset is the opposite: its audit row
    is written, read back and required before DONE; R-465-04.)
  F-P01D-7 The runbook's screen steps are proved by component and
    integration tests of the real components under Jest, not by a live
    browser capture.

Codex R-465 rework (review of bddc715, 19 Oct 2026; pack stored under
reviews/codex_pr465_rework_bddc715_2026-10-19/), dispositions:
  R-465-01 (P1) FIXED: the inventory above (38 + 2 routes, by class) replaces
    the D-08-only set; reactivate, re-enable, approve / reject, fee tiers,
    platform fee, KYC override, the four financial repairs, the grant, the
    review-queue decisions, the provider-invoices run, seed and rewrap (apply)
    now step up before any effect; the aliases map to covered handlers; the
    central check in `enforce` covers any missed entry point; PD-18 guards
    the named inventory, PD-19 proves zero effects on a stale proof.
  R-465-02 (P2) FIXED: the push-proof platform branch requires the verdict
    (verdict-only, named); PD-18 scans every mounted module and every module
    server.py imports; PD-20 proves bare / expired refusal with no provider
    call.
  R-465-03 (P1) FIXED: core/mfa.claim_recovery (one conditional $pull,
    acknowledged, modified_count == 1, bound to mfa_enrolled_at) shared by
    sign-in, step-up and turn-off; no whole-list write remains; PD-21.
  R-465-04 (P1) FIXED: the reset is a recorded, resumable operation with the
    session barrier (verdict and refresh both honour it); PD-22 / PD-22b
    reproduce Codex's counterexample and every write failure.
  R-465-05 (P1) FIXED: "Sign in again" ends the sign-in through logout; the
    login page never bounces a refused session and ends it before signing in;
    AdminReauth.integration.test.jsx through the real provider and router.
  R-465-06 (P2) FIXED: expose_headers; sign-in responses carry the state;
    PD-24 and the interceptor test.
  R-465-07 (P2) FIXED: the script lives in backend/scripts and runs as the
    runbook says; it refuses without MONGO_URL / DB_NAME; PD-23.
  R-465-08 (P2) FIXED: "Replace authenticator" on the real settings card with
    the inline step-up and the sign-in-again notice; runbook A rewritten to
    the screens; MfaCard.test.jsx.
  N-465-01 FIXED: platform-aware copy on the card; AdminLogin's historical
    comment corrected. N-465-02 FIXED: F-P01D-6 above; build record wording.

Substitute technical review (20 Oct 2026; Codex unavailable). The Founder
asked for an alternative; the Claude Code harness review of head 3ce5645 was
run at high effort (same model as the builder, so weaker on independence; a
Founder note in APG_DECISION_LOG.md records the substitution). Ten findings;
nine fixed on the branch, one declined:
  HR-1 FIXED: the reset barrier is stamped from the database server's clock
    (hello.localTime), never the operator machine's; the operation row records
    clock_source; PD-13.
  HR-2 FIXED: a step-up asked at confirm time resubmits the pending confirm
    (same scanned secret, same code) instead of restarting enrolment; the
    enrol form hides while the step-up form shows; MfaCard.test.jsx.
  HR-3 FIXED: PD-19's zero-effects snapshot is a per-collection content
    fingerprint, not a document count.
  HR-4 FIXED: a refused reset operation (exit 5) is terminal and never resumed;
    PD-22b (g).
  HR-5 FIXED: the step-up checks the session row is still live before a
    recovery code is claimed (require_live_row) and gives the code back when
    the step-up write is refused after the claim (restore_recovery); PD-21.
  HR-6 FIXED: mfa_disable answers 409 "not on" before any session gate; PD-11.
  HR-7 FIXED: one frontend module (lib/privilegedSession.js) holds the header
    name, the refusal codes, their wording and the reader.
  HR-8 FIXED: the sign-in response derives the session state from what was
    just written (state_at_sign_in) instead of re-reading the row.
  HR-9 FIXED: the recovery-code claim and restore bind on mfa_secret as well
    as mfa_enrolled_at, so the generation bind applies to every enrolled row.
  HR-10 DECLINED: the two enforcement layers (per-handler enforce_step_up and
    the central path check in enforce) are kept on purpose: R-465-01 asked for
    the handler gate before any effect and for alias / shared-entry coverage,
    which the central check provides; the source guard holds both in line.

Second substitute round (20 Oct 2026; Codex still unavailable). Two review
agents with fresh context (a correctness reviewer and a silent-failure
hunter) read the HR delta `3ce5645..3117bc3` with the design, not the
builder's conclusions. Their findings and dispositions (AR-):
  AR-1 FIXED (both reviewers; structural): the reset's guarantee rested on
    comparing clocks across hosts (the API host stamps auth_time and refresh
    created_at; the barrier came from the database server; HR-1 had only
    swapped the operator's laptop for the database clock), and a replaced
    authenticator left every other session alive. Now every session row
    records the account's session_version and the factor generation
    (mfa_generation) at sign-in, and every refresh token records the
    session_version; `evaluate` refuses an older-version row (revoked,
    session_version) or a row proven with a superseded factor (revoked,
    factor_replaced); `consume_refresh_token` refuses an older-version
    refresh token (a row issued before the field existed is not judged; its
    next rotation writes the current version). The reset's cleanup and its
    verification are scoped by version, not by time; the time barrier stays
    as a second guard and its docstring now says what it is. `mfa_confirm`
    on a replacement (`privileged_session.factor_replaced`) moves the
    replacing session to the new generation and ends every other session
    and every other refresh token of the account. PD-25, PD-26.
  AR-2 FIXED: the reset's audit row has the shape core/audit.build_entry
    writes (ts, actor_email, barn_id, ip, request_id), so the portal viewer
    sorts and filters it; clock_source and the barrier are in its metadata;
    PD-13.
  AR-3 FIXED: a resume requires the same --operator and --ticket as the
    recorded operation (exit 7 otherwise, printing whose it is), so a new
    loss is never folded into an old operation's audit row; the RESUME and
    DONE lines name the operator, ticket, reason, clock source, and how many
    post-reset sign-ins were deliberately left open; PD-22b (c).
  AR-4 FIXED: an unexpected exception after the factor write is recorded on
    the operation (state incomplete, last_error) and exits 6 like any other
    failure, never a bare traceback; a failed "refused" marker returns 6
    with a warning instead of leaving a resumable row; marker failures are
    printed; a server reply without a clock warns like a failed read.
  AR-5 FIXED: a recovery code claimed for a step-up that then fails for any
    reason (not only an HTTP refusal) is given back, the outcome is audited
    (auth.mfa.step_up_failure with recovery_code_restored), and an
    unrestored code is named in the 403; a failed restore is logged; the
    sign-in path restores and audits likewise when the session cannot be
    issued after the claim; the disable path audits its unknown-claim 503.
  AR-6 FIXED: state_at_sign_in applies the session barrier, so a sign-in
    response never says ok for a session the verdict would revoke.
  AR-7 FIXED: PD-18 strips comments and docstrings (tokenizer) and requires
    the step-up call to precede the handler's first await; /api/seed is the
    named exemption (it resolves credentials and audits the attempt first;
    run_seed is its only effect). PD-22 (f) is labelled as the sequential
    case it is.
  AR-8 FIXED: MfaCard words a failure by what happened (no response: the
    code may already have been spent, check the count; 5xx: try again; only
    401 / 422 say "did not match"), keeps the card and the once-shown codes
    on screen when a status reload fails, and explains a code that expired
    while the step-up ran; MfaCard.test.jsx.
  AR-9 NOTED (first reviewer, cosmetic): the disable flow shows the step-up
    form and then the disable form; unchanged.

Integration with the shared CI test repairs (21 Oct 2026). While this
head waited, Codex (under the Founder's G3 named-writer amendment)
repaired two tests on `main` from `65b550e`: CI-CLOCK-01 (#477,
`045fea2`) pins the resync producer's clock to the P01-F fixture's
NOW_TS through a test-local wrapper, so the PR-RS coupon end stays a
fixed date; CI-ADMIN-AUDIT-01 (#478 `3750511`, closed in favour of the
composed #479 `9cf8c68`) captures the barn-fee router's audit rows through
a router-local proxy instead of a global record patch, with the other
audit writes confined to a memory store. #477 merged as `088c134`, #479
as `91bb1a2`, CI green on `main`. The branch was rebased onto `91bb1a2`
(clean); the real-clock expiry workaround this packet had carried for the
PR-RS test (`_real_future_end`, from the 20 Oct CI failure) is removed and
the fixed expiry expressions restored, so `test_recurring_revenue_p01f.py`
and `test_barn_platform_fee.py` differ from `main` only by the P01-D
`proven_verdict` import and the platform-actor fixture fields. The Codex
pack for the two repairs is stored byte-for-byte under
`reviews/codex_ci_repairs_20261021/` (65/65 checksums; no secret-shaped
value beyond local test fixtures). After the rebase: the two repaired
modules and the P01-D suite 126 passed. The rebased head needs its own
review (Codex if available, else under D-24) and fresh CI before merge.

Merge of `main` `4556228` (21 Oct 2026, Auto-fix: GitHub reported conflicts).
`main` took Codex's family / navigation / inbox / care branch (#462), whose
commit "Fence password resets and session proofs with one atomic epoch"
reworked the same auth code: `core/session_epochs.py` (epoch, user_epoch,
proof_epoch, epoch_query, access_revoked; a `password_reset_session_version`
marker), a required `session_version` on `issue_refresh_token`,
`consume_refresh_token` returning the proof's authenticated epoch, the MFA
challenge and remembered-device proofs carrying `sv`, and one atomic
password-reset transaction (`core/password_reset_sessions.py`). Resolution,
keeping both intents: the refresh issuer takes the required epoch and the
P01-D session claims (the duplicate P01-D `session_version` field dropped);
`consume_refresh_token` keeps the P01-D barrier refusal, then #462's
`proof_epoch` check, which now also revokes the row with reason
`session_version` (PD-22 / PD-26 unchanged; `refresh_version_stale` retired,
#462's equality check is the stricter one); every session issue point uses
#462's `_session_epoch(user)` for the token and the refresh row and the
P01-D `open_session` claims; the login challenge carries `sv` and keeps the
platform-role device refusal; the refresh route re-issues the P01-D claims
under the epoch the consumed proof authenticated; the recovery-code path in
`/auth/mfa/verify` keeps the atomic `claim_recovery` (R-465-03) with a new
`bind=epoch_query(user)` so the removal is also bound to the epoch snapshot
(#462's whole-list CAS retired there); the specimen deny-list carries both
new keys. #462's new route test pinned its `$set` write and its fake
collection knew neither array matching nor `$pull`: the fake learned both
and the hook accepts either write shape; the test's assertions (401, code
unconsumed, no session) are unchanged. Runs after the merge: the P01-D,
identity, custody, lifecycle, specimen, reset-session and auth source-pin
suites 181 passed, 3 failed (two `test_bn13a` baseline known failures and
the CAS test before the fake adaptation); then reset-session suites plus
P01-D 101 passed; the live-only `test_admin_portal_admin3` suite is not
runnable here (CI deselects it).

Codex REWORK R-465-M01 … M03 (review of the merged head 50ceec4, 21 Oct
2026; pack stored under reviews/codex_pr465_rework_50ceec4_2026-10-21/,
19/19 checksums). Dispositions:
  R-465-M01 (P1) FIXED: three notification entry points outside /api/admin
    needed only the verdict, never the ten-minute step-up: POST
    /api/notifications/sms/proof-send (a text to any number through the
    platform's Twilio account), POST /api/notifications/drain (one pass
    dispatches every barn's queue) and the editor alias
    /api/editor-commands/notification_sms_proof/send (its fresh_confirmed
    flag is client input, not a factor). Both direct paths are now messaging
    actions in STEP_UP_ACTIONS (41 routes: money 7, messaging 6, critical 6,
    access_change 7, financial_policy 4, financial_repair 4, aliases 7) and
    the alias maps to the proof-send handler; both handlers call
    enforce_step_up(user) before their first await, so the alias and any other
    caller of the handler are covered; the own-device push proof stays
    verdict-only (R-465-02). PD-18 scans the second alias installer; PD-19
    sends both new requests (the drain stubbed on the fresh pass); PD-27
    proves stale 403 step_up_required with zero provider calls, zero drains
    and zero delivery rows, bare 403 no_session, and one effect per entry
    point when fresh.
  R-465-M02 (P2) FIXED: the step-up gave a claimed recovery code back
    whenever record_step_up raised, although a write can land before its
    acknowledgement is lost. The route now stamps the write itself and, on
    any exception after a code was spent, reads the session row back
    (privileged_session.step_up_landed): the stamp is there and the row open
    → the grant stands, the code stays spent, audited auth.mfa.step_up with
    write_acknowledged false / reconciled read_back, 200. [Corrected by the
    delta review, below: an absent or different stamp is NOT a confirmed
    non-grant.]
  R-465-M02 delta (Codex delta review of 3a6fdd8, 21 Oct; pack under
    reviews/codex_pr465_delta_rework_3a6fdd8_2026-10-21/, 31/31) FIXED: the
    first fix restored the code when the read-back did not see the stamp,
    but one negative read proves nothing: a write whose acknowledgement was
    lost can still land afterwards (PyMongo: a NetworkTimeout leaves the
    outcome unknown), and a later step-up can have replaced the stamp of one
    that did land. Now the code goes back only on an ACKNOWLEDGED non-grant,
    the HTTPException record_step_up raises itself (the gate refused before
    any write, or the acknowledged update matched no open row). Every other
    failure after the claim is an unknown outcome: the row is read back and a
    present stamp honours the grant (200, audited); an absent or different
    stamp, or a failed read-back, keeps the code spent and answers 503 "may
    have been consumed", audited step_up_outcome_unknown with read_back
    stamp_not_seen / failed. PD-28 rewritten: (1) landed then lost
    acknowledgement → 200, spent, refused on a second session; (2) transport
    error with the write pending → 503, not restored, the late write then
    lands and session A holds the grant while the same code on session B is
    refused; (3) landed then superseded stamp → 503, not restored, refused
    on B; (4) read-back failed → 503, not restored; (5) the acknowledged
    refusal (row ended before the write) gives the code back (PD-21 too);
    the next code still works. The runbook wording from N-465-M01 already
    describes this outcome.
  N-465-M01 FIXED: PLATFORM_MFA_RECOVERY_RUNBOOK.md no longer promises that a
    code tried during an error "is still usable": it may have been consumed;
    try it once more, then the next code, and count it as spent.
  R-465-M03 (P2 functional) FIXED: MfaCard's in-flight step-up owned a
    continuation (replace / confirm / disable) that still ran when the
    step-up resolved after "Not now" and the enrolment "Cancel". A run
    counter (useRef) is advanced by both cancel controls and by unmount; a
    step-up that resolves for a superseded run performs nothing and says the
    action was cancelled. Two MfaCard tests: cancel then abandon with the
    server slow → no later /auth/mfa/confirm, no codes shown; unmount with the
    step-up in flight → no later confirm. The legitimate same-secret confirm
    retry is unchanged (its test still passes).
  N-465-M02 FIXED: reset_platform_mfa._server_now_iso's docstring said the
    barrier came from the clock that stamped the rows; the rows are stamped by
    the application host, so the time guard is a cross-clock comparison (the
    residual limitation the runbook already states) and the session_version
    guard is the clock-free fence.
  N-465-M03 RECORDED: the archive reviews/codex_pr465_rework_bddc715_2026-10-19/
    lists evidence/ci_backend_report.zip (sha256 b82b19c6…) that the
    repository does not carry: .gitignore excludes **/*.zip. The file is
    retained unchanged inside the delivered pack
    ~/Documents/Codex/2026-10-13/hel/outputs/EquineSync_PR465_Codex_Review_bddc715_2026-10-19.zip
    on the Founder's machine and as a resident copy in the builder worktree;
    the 53/53 verification was made from that resident copy. The rule is
    kept; the archive is self-contained only together with the delivered zip.
Also on this head: main 894b2b5 (#466 typography foundation) merged, no
conflicts, no overlap with P01-D.

Merge and acceptance (22 Oct 2026). Codex approved c81f918 (delta approval, 21 Oct)
and the final head d90c924 (21 Oct); main then moved twice (dcac8e0: #471,
#473, #472; cfeae79: #481), both merged without conflict and without overlap
with any P01-D file, giving 7b6a422 (tree 38127ac9). The Founder enabled
auto-merge; squash-merged as 314842e, tree verified identical. Founder accepted
P01-D on 22 Oct 2026 (D-25): ADM-003 is complete within the reviewed scope.
Approval packs stored byte-for-byte: reviews/codex_pr465_approval_c81f918_2026-10-21/
(30/30) and reviews/codex_pr465_final_head_approval_d90c924_2026-10-21/ (25/25).
```

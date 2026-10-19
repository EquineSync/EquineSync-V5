# Build packet P01-E: durable audit for privileged operations (ADM-005, findings S12 / F-06-1 / F-06-4 / F-06-5)

```text
Gate: APG-01 / review checklists RV-02, RV-B, RV-D, RV-H, RV-04, RV-05
Task: ADM-005 Define and implement durable audit for privileged operations
Owner: Claude Code builds; Codex reviews. Accountable: Founder.
Authority: decision D-08, accepted with amendments by the Founder on 15 Oct 2026
  (APG_DECISION_LOG.md), implementation authority only; the Founder's accepted
  build order P01-E → P01-F → P01-D.
Status: BUILT 15 Oct 2026; Codex REWORK R-420-01..05 and N-420-01 at cfe76c4
  applied 16 Oct 2026; Codex delta REWORK R-420-D01..D06 at 1a48bc3 applied
  16 Oct 2026 (the operation claim is an acknowledged compare-and-set; evidence
  states instead of a binary not-effected; the provider request pinned and
  replayed unchanged; local completion and the ledger idempotent by operation
  markers; the operation resolved before mutable preconditions; an unknown
  audit verification shown as unknown); further Codex rounds R-420-D07..D11
  applied 16-17 Oct; Codex technically APPROVED 8cb55cd (18 Oct 2026,
  reviews/codex_pr420_approval_8cb55cd_2026-10-18/); squash-merged to main
  19 Oct 2026 03:25:57Z as d77dac9 (parent d93b644; tree 31a89aac identical to
  the approved head). Founder ACCEPTED P01-E on 19 Oct 2026 within the
  reviewed scope and documented limitations (D-22); ADM-005 stays in progress
  (P01-E2, E3 … E6, P01-H). D-08
  classification addendum (D-08a) approved 18 Oct 2026: see "Classification
  addendum" below. Packet row: APG-00_FIXTURES.md §3 (P01-E, medium / high).

Problem (APG-00 findings):
  S12    core/audit.py `record` fails open: an Assist read returned customer
         data even when its audit row was not stored.
  F-06-1 POST /admin/billing/dunning/tick (can charge a reinstatement fee) and
         POST /admin/subscriptions/email-pass (sends customer mail) wrote no
         audit at all.
  F-06-4 most per-surface 403s (`_require_*`, `_check_user_mutation_allowed`,
         `_require_platform_billing_authority`) wrote no permission.denied row.
  F-06-5 unaudited reads outside the portal (named below as unresolved).
  Effect: a sensitive read or a money / message action could happen with no
  durable record of who did it and why.

Decision D-08 as accepted (the rule this packet implements):
  1. Fail closed for Assist customer-data reads and for explicitly identified
     money, messaging and critical actions: confirmed audit persistence before
     disclosure or before the action starts.
  2. Fail open only for an explicit list of routine reads, with a visible
     audit-degraded indication and failure count. "list" or "report" does not
     make a route routine.
  3. Mutations keep their before/after requirements; intent is persisted
     before an external action; the outcome is linked to a stable action
     identifier; uncertain outcomes are handled by reconciliation and safe retry.
  4. A later audit failure is never presented as proof that no charge or
     email occurred.
  5. No permission expansion; no critical-action execution authorised under
     D-02 / D-05. Unresolved route classifications stay explicit.

Acceptance criteria (APG_BACKLOG.csv ADM-005):
  Sensitive read/action has durable audit or transactional outbox evidence;
  injected audit-store failure follows documented policy and becomes visible;
  record contains no secrets.

Scope:
  core/audit.py
    record            unchanged behaviour (fail-open) but every success and
                      failure is counted in the process-local health state.
    record_required   the same row shape; the store must acknowledge the
                      insert or AuditUnavailable (HTTP 503, code
                      audit_unavailable, the action name, the action_id when
                      there is one) is raised. Called before disclosure.
    required_action   async context manager: an `<action>.intent` row with a
                      fresh action_id is required before the block runs; after
                      it, an `<action>` outcome row (success / refused /
                      failed / uncertain) with the same action_id and the
                      external_started_at time. `external_started()` marks the
                      moment before the side effect, so an exception after it
                      is "uncertain" (the side effect may have happened),
                      before it "failed"; an HTTPException before it is
                      "refused". The boundary is any committing effect, a
                      local database write included (R-420-02): suspend,
                      facility disable, provider-invoice void and legal-hold
                      place / lift mark it before their write and read back
                      after it; a lost acknowledgement or a failed read-back is
                      "uncertain" with the target possibly changed; a
                      refusal before the write stays "refused". The outcome row is best-effort: it cannot
                      undo a charge, so its loss is reported on the handle
                      (`audit_outcome_recorded: false` in the response, with
                      the action_id) and counted, never hidden and never read
                      as "nothing happened". No outbox. Safe retry is provided
                      for the five money actions by core/operations.py
                      (below), not by the existing resync routes: those accept
                      subscription, invoice and payment-intent objects and do
                      not reconcile balance credits (R-420-01). The messaging
                      and critical passes (dunning tick, email pass, the two
                      reminder runs, retention apply, tenant reset) carry no
                      operation identity: re-running one is its design, but it
                      is not idempotent and nothing reconciles it; that stays
                      open and is not claimed as D-08 safe retry.
  core/operations.py (new, R-420-01, reworked for R-420-D01..D05 and again
    for the second round D01..D04, D07, D08)  the
    logical money operation:
    operation_id      required in the body of subscription refund / void /
                      credit and provider-invoice void / refund (8-64 chars,
                      chosen by the caller once per intended effect, reused on
                      any retry). One row per id in admin_operations;
                      fingerprint = action + actor + target + the caller's
                      parameters, so two credits of the same amount under two
                      ids are two operations and the same id with other
                      parameters (or another actor) is 409 operation_mismatch.
    claim (D01)       the first attempt is an acknowledged insert; a retry is
                      admitted only by an acknowledged compare-and-set on the
                      row's state and attempt number, and read back; a lost
                      race or a failed claim write admits nothing (409
                      operation_in_progress / 503 operation_not_durable). Every
                      attempt is listed in `attempts` with its audit action id.
                      The recovery context (ids, amounts) and the canonical
                      provider request are written and read back before any
                      effect; if either cannot be stored, nothing is performed
                      (503 operation_not_durable, retryable under the same id).
                      Reconciliation takes ownership the same way (uncertain →
                      reconciling); an active attempt or another reconciler is
                      refused; a stale owner (15 min) is taken over. Every
                      claim — first attempt, retry, takeover — is a
                      compare-and-set on the row's lease_version that mints a
                      new owner_token, so two callers holding the same stale
                      snapshot cannot both win; every ownership-sensitive write
                      afterwards carries the token: before any effect a fenced
                      write is 503 operation_not_durable and nothing runs;
                      after an effect it is dropped, logged and the attempt
                      marked, so an expired owner can never overwrite the new
                      owner's provider reference, ledger id, receipt, state or
                      audit summary (finish_reconcile and the reconciliation's
                      audit write are fenced the same way; the caller whose
                      result was dropped gets 409 operation_ownership_lost).
    states            intent → succeeded | refused | failed | uncertain |
                      reconciling | not_effected | provider_failed. A retry of
                      a succeeded operation replays its stored receipt and
                      calls nothing; of an unresolved one (intent, uncertain,
                      reconciling) is 409 until reconciled; of a refused /
                      failed / not_effected one is a new attempt under the same
                      id; of a provider_failed one is 409: the key is bound to a
                      failed provider object and a new operation id is needed.
    binding (D03)     the target and amounts (payment intent or invoice,
                      amount, currency) are pinned once by the first attempt
                      (durable, read back) and never reselected; the provider
                      request is built from the pinned binding, never from the
                      subscription's current values, and evidence in another
                      currency does not prove the effect: a retry
                      refunds the pinned payment for the pinned amount at the
                      provider, locally and in the ledger, even when a newer
                      payment exists; an omitted amount is resolved once; a
                      pinned amount that no longer fits the target's remaining
                      balance, or a changed payment behind an invoice, is 409
                      operation_binding_changed before any effect (the attempt
                      refused; a new operation id is the path).
    provider (D03)    the provider request of the first attempt is pinned on
                      the row and replayed byte-for-byte under the same
                      options.idempotency_key = equinesync:<action>:<id>, as
                      Stripe requires for a reused key; its metadata carries
                      equinesync_operation_id (the marker) and the first
                      attempt's audit action id as the stable correlation id,
                      while each attempt's own id lives in `attempts`. The
                      provider reference (with status and amount) is persisted
                      the moment it is known; the ledger row carries
                      operation_id.
    uncertain receipt an exception after the effect started is HTTP 502
                      operation_uncertain with the operation id, the audit
                      action id, any provider reference and the reconcile path,
                      never a bare 500.
    local effects (D04)  each local financial update is bound to the operation
                      by a marker written in the same update as the change
                      (payments.refund_operations.<id> with $inc of the refunded
                      total; provider_invoices likewise; void_operations.<id>
                      for voids): applied at most once, so a reconciliation can
                      neither replay it nor rewind a later refund. The status
                      is derived by a checked retry: read the row's current
                      total, derive, write conditioned on that same total, and
                      re-derive when the condition no longer matches, so a
                      stale derivation never lands (two distinct refunds that
                      together exhaust a payment end "refunded" whichever
                      finishes last). The ledger row is keyed: billing_actions
                      and provider_billing_actions rows for an operation have
                      the deterministic _id …_op_<operation_id>, so a
                      concurrent completer gets a duplicate-key error and reads
                      the existing row; an insert that landed but lost its
                      acknowledgement is found, never duplicated.
    reconcile (D02)   POST /admin/billing/operations/{id}/reconcile (billing
                      authority; fail-closed critical: it writes the ledger).
                      Reads the provider, never writes it. The verdict is one
                      of: succeeded (the effect is proven: a matching object
                      whose target, amount and status are right; the local
                      side and ledger completed idempotently); in_flight (a
                      pending / requires_action refund: stays uncertain);
                      provider_failed (a failed / canceled refund under this
                      key: terminal, new operation id required); not_effected
                      (a complete negative inventory — every page walked,
                      has_more false, or a definitive state read for a void;
                      a retry with the same id is allowed); insufficient_
                      evidence (missing context, an unreadable lookup, a page
                      cap of 50 × 100, a target or amount mismatch, an unknown
                      status: stays uncertain, no retry). A stored provider
                      reference is re-read every time (refunds.retrieve;
                      customers.balance_transactions.retrieve) and judged by
                      target, amount and status, never trusted as success. The
                      five routes judge the provider's direct reply by the same
                      verdicts: pending → uncertain, audit outcome pending,
                      202 in_flight; failed → provider_failed, 409; a target or
                      amount mismatch, or a field the provider always returns
                      missing → uncertain, 502; none of these applies anything
                      locally, and a replay is refused until reconciled.
    receipts (D07, D08)  responses are assembled after the audit context has
                      exited, so the audit identity and verification status
                      they carry are final. Audit identity on the row is
                      exact: each attempt declares its audit action id before
                      any effect and each reconciliation declares its own
                      before any evidence is read (if that cannot be stored,
                      nothing is read and ownership is released); every claim
                      moves the previous summary to audit_history /
                      reconcile_audit_history; a summary is saved only over
                      its own declared identity. GET
                      /admin/billing/operations/{id} returns the receipt —
                      identifiers, amounts, states, the attempt history, both
                      current summaries and both histories — re-reading only a
                      declared id whose verification is unknown and repairing
                      only when the row is found and only over the identity
                      and lease version it observed (otherwise the current
                      row, unrepaired); an absent row is not a confirmed loss
                      (the identity is declared before the action finishes,
                      so the row may still arrive) and leaves the verification
                      unknown and re-readable; only the action's own handle
                      asserts a confirmed loss; nothing is recovered by a
                      broader match; a replay carries both current summaries.
                      Stored receipts
                      and views are JSON-safe (BSON ids dropped, datetimes to
                      ISO) and free-text keys (reason, note, description) are
                      stripped recursively.
    F-P01E-1          the credit route called
                      customers.create_balance_transaction, which stripe-python
                      15 does not expose (it is customers.balance_transactions.
                      create); it had only ever run against test fakes. Fixed.
    health            {degraded, failures_in_window, window_seconds (600),
                      failures_total, successes_total, last_failure_at,
                      last_success_at, scope: "process"}.
    record_denial_awaited   an awaited permission.denied row (fail-open).
    job_pass          one `job.<name>` row per automatic loop pass (fail-open).
  core/audit_route.py  AuditedRoute (APIRoute): any 403 a route raises leaves
      an awaited permission.denied row with the route and the actor
      (request.state.user via remember_user); require_platform_role's own
      denials are skipped by their exported message prefixes, not re-recorded.
      Applied to: the admin-portal router, admin_billing_actions,
      subscription_emails, retention, admin (tenant reset, seed),
      provider_care_reminders.
  core/audit_policy.py  the explicit classification (full mounted paths,
      the #406 editor adapters on the portal router included, R-420-04):
      FAIL_CLOSED_READS (4)    Assist search, account, horse, facility.
      FAIL_CLOSED_ACTIONS (18) money: subscription refund / void / credit,
                               provider-invoice void / refund, dunning tick;
                               messaging: subscriptions email-pass,
                               care-reminders run, KYC reminders run;
                               critical: tenant-reset, retention run (apply),
                               legal-hold place / lift, portal user suspend,
                               portal facility disable, their two editor-
                               command aliases (same wrapped handler), and
                               operation reconcile (writes the ledger).
      ROUTINE_READS (13)       me, health, kpis, subscription-health, the three
                               reports, integrations (list, detail), settings,
                               platform-roles, assist features, assist naming.
                               Each checked against its payload: aggregates,
                               configuration, the operator's own identity or
                               the staff list. alerts is not here (R-420-05):
                               it names customers (admin_ref), facilities and
                               actor emails, so its earlier routine label
                               rested on a false premise; it is unresolved.
      UNRESOLVED (77)          named one by one: alerts; the operation receipt
                               GET; portal reads that return
                               customer rows or the audit trail (activity,
                               export.csv, users, user detail, approvals,
                               facilities, facility detail, horses, ledger
                               summary, subscriptions, subscription detail,
                               support, ticket detail, billing-events,
                               payments, dunning, audit-logs, audit-log
                               detail); portal mutations that are not in the
                               critical list (approve, reject, request-info,
                               reactivate, facility PATCH / reenable, support
                               status / assign / notes); outside the portal
                               the F-06-5 reads and the mutations that are
                               neither money, messaging nor critical (payouts
                               backfill, resync, webhook note, subscription
                               resync, fee-tier GET / PUT, KYC accounts and
                               review / override, barn platform-fee GET / PUT,
                               retention policy / runs / holds GET, seed; and,
                               after the rebase onto main 7bbcf8b, the two
                               retention recovery routes #406 added: inventory
                               GET and key rewrap POST, the latter a critical-
                               action candidate; and the 24 remaining #406
                               editor routes on the portal router: the four
                               editor-sources reads (the current record for
                               review, with customer email, support text and
                               internal notes, and no audit row of their own),
                               the eleven receipt GETs, and the nine command
                               POSTs whose portal handlers are themselves
                               unresolved). Behaviour unchanged (fail-open, counted); each
                               needs a Founder classification.
      OUTSIDE_P01E_ROUTERS (5) routes on routers this packet does not wire:
                               provider-invoices run, pulse visibility-policy
                               PUT, trainer-package resync, minor-contact
                               restrictions create / withdraw. Correction (18
                               Oct 2026, decisions/founder_decisions_2026-10-18/
                               outside_p01e_followups.md): the inventory
                               comment calls all five privileged, but pulse
                               visibility-policy is facility-manager scoped and
                               the two minor-contact mutations are active-
                               guardian scoped; the code comment is corrected
                               in P01-E2 and no permission is broadened to
                               match the label.
      A test pins that the sets are disjoint, that every classified path is
      mounted, that every route on the admin-portal router (editor URLs
      included) and every /api/admin route on the other five routers is
      classified, and that the 26 editor routes are in the inventory: a
      privileged route cannot be added, or renamed to an editor URL, without a
      classification.
  routes/admin_portal/assist.py + core/platform_assist.py  record_access gains
      `required`; the four customer-data reads pass it. The view is computed,
      the row is required, then the view is returned; on 503 nothing is
      returned.
  routes/admin_portal/dashboard.py  /admin/portal/health carries
      `audit: health()`; still no audit row of its own.
  routes/admin_portal/users.py  _apply_user_mutation gains `required`; suspend
      passes it: intent before the update, the admin.user.suspend row is the
      linked outcome with the same before/after snapshot; the response carries
      audit_action_id and audit_outcome_recorded. Approve / reject /
      request-info / reactivate are unchanged (unresolved).
  routes/admin_portal/facilities.py  disable: intent before the write;
      admin.facility.disabled is the outcome (same metadata).
  routes/admin_billing_actions.py  refund / void / credit and provider-invoice
      void / refund: authorization and the resource lookup first, then the
      operation is claimed (D05: a replay returns its receipt before any
      mutable balance check, so a retried full refund is a receipt, not a 422;
      a void or provider void of an already-voided target is a no-op that
      keeps its operation identity and replays), then the recovery context,
      the intent row, the live guard, the pinned provider request,
      `effect_started()` on both the action and the operation immediately
      before the Stripe call (or the local write for provider void), the
      provider reference persisted at once, the marker-guarded local update,
      the ledger row looked up then written with audit_action_id and
      operation_id, and the response stored as the receipt. Dunning tick
      (F-06-1): intent, effect_started, the pass, the stats on the outcome (no
      operation identity, see above). KYC reminders run: the same.
  routes/subscription_emails.py  email-pass (F-06-1): intent before any mail;
      the stats on the outcome.
  routes/retention.py  run with apply=true, legal-hold place and lift: intent
      first; LegalHoldError inside the block becomes the same 400 / 404 / 409
      and the outcome row says "refused". Dry runs unchanged (AC-06-10b).
  routes/admin.py  tenant-reset: intent before any delete_many; the
      admin.tenant_reset row is the outcome. Unknown scope is refused before
      the intent row (no row for an invalid request).
  routes/provider_care_reminders.py  run: intent, then the pass.
  core/lifespan.py  the automatic dunning tick and subscription email pass go
      through audit.job_pass: one job.dunning_tick / job.subscription_email_pass
      row per pass with its stats or its failure (fail-open: a loop cannot
      refuse).
  core/admin_editor_commands.py, core/editor_commands.py (#406, R-420-03)
      the editor adapter's atomic proof is stamped with the audit action id of
      the required action running on the task (audit.current_action_id); the
      adapter's acknowledgement carries audit_action_id, audit_outcome and
      audit_outcome_recorded, which the narrow projection now admits, so the
      POST response and the stored receipt show a lost outcome row; a receipt
      recovered from the domain proof reads the outcome row back by its
      exact id (only a found row settles it; an absent row leaves the
      verification unknown and re-readable, and a command whose receipt was
      completed by a concurrent read carries its own verified status onto it
      once; R-420-D11)
      (audit.outcome_status) and never rewrites or replays anything; a
      completed receipt whose verification is unknown (audit_outcome_recorded
      null: the audit store could not be read, or the outcome row was not yet
      visible) is re-read by its exact id on each GET until a row is found
      (D06, D11).
  Frontend  AdminLayout polls /admin/portal/health every 60 s while a
      platform user is signed in. The banner (N-420-01) describes an
      observation: in this API process, N audit writes failed in the window
      (last at, observed at); each fail-closed operation still checks its own
      audit write when it runs and is refused only if that write fails;
      routine reads may have unrecorded rows. A health read that fails before
      any observation shows "audit health unknown" (role=status), and one
      that fails afterwards marks the last observation stale with both times;
      a failed read is never presented as an audit failure. useRegisteredEditor
      (the hook behind the admin user, facility and support actions) shows a
      warning toast and keeps an `auditNotice` when a completed command's
      audit_outcome_recorded is false (confirmed missing), explicitly null
      (verification not yet verified: the audit evidence is pending or the
      audit store could not be read; D06, D11) or its
      audit_outcome is uncertain, each with its own wording; a receipt with no
      audit fields claims nothing; the action is never repeated. The Assist page already shows the server's
      detail message, so a 503 audit_unavailable reads as its own sentence; no
      numeric or empty fallback anywhere.
  Permissions  unchanged everywhere. The gates run before the intent row; a
      denied caller never creates an intent row (AD-15).
  Out of scope (named, not implied): a transactional outbox; a shared (cross-
      process) health store; operation identity for the messaging and
      critical passes (above); a void reconciled by subscription status rather
      than a marker (Stripe cancellations carry none; the receipt says
      attributed_by: status); the unresolved classifications above; reads
      outside the portal (F-06-5) beyond naming them; D-02 / D-05 (critical-
      action execution policy); the Jobs heartbeat (job rows are a by-product
      of F-06-1, not a heartbeat claim); staging verification.

Acceptance cases (backend/tests/test_admin_audit_durability_p01e.py, 47;
  the real routers over the shared fake database with the audit store
  replaced by a fake whose insert_one can be made to fail or to fail on the
  n-th write):
  AD-1  Assist account read, store down → 503 audit_unavailable, no account
        field in the body, no row, health degraded with 1 failure.
  AD-2  store up → 200 with the view; one admin.assist.read.account row with
        the reason, operator and target; health not degraded.
  AD-3  Assist search is fail-closed the same way.
  AD-4  routine assist features still answers with the store down; the loss
        is counted.
  AD-5  /health reports degraded false / 0 before, then true / 1 with
        last_failure_at after a lost routine-read row; the routine read
        (kpis) still returned its data.
  AD-6  the degraded flag clears when the window passes; failures_total stays.
  AD-7  refund, store down → 503 before Stripe is called; no row; no ledger row.
  AD-8  refund, store up → intent then outcome with one action_id, the
        intent stored before Stripe was called, external_started_at set,
        stripe_refund_id on the outcome; the billing_actions ledger row and
        Stripe's metadata carry the action_id; the response says
        audit_outcome_recorded true.
  AD-9  intent stored, outcome row lost after Stripe → 200 with the refund id,
        audit_outcome_recorded false, health degraded; the intent row stands.
  AD-10 Stripe raises after external_started → 500 and an "uncertain" outcome
        row linked to the intent.
  AD-11 the live-readiness guard refuses inside the block → the same 503
        text as before, no Stripe call, a "refused" outcome row with
        external_started_at null.
  AD-12 email-pass and dunning tick: refused before their pass runs with the
        store down (the pass never ran); with it up, one intent and one
        outcome each with the pass stats.
  AD-13 user suspend: refused before the write (account still active); with
        the store up, suspended, intent + outcome with before/after.
  AD-14 retention apply: refused before the job; a dry run is unchanged; an
        apply run records the run id on the outcome.
  AD-15 AC-06-10a / AC-06-09: an auditor's suspend and a support_admin's refund
        are 403 and leave awaited permission.denied rows naming the route and
        the actor; no intent row is created by a denied caller.
  AD-16 require_platform_role denials are not double-recorded by the route class.
  AD-17 job_pass: a success row with the stats and a failed row with the
        error type, actor_role system, platform barn id.
  AD-18 sensitive keys in intent and outcome metadata are redacted.
  AD-19 the classification is disjoint; every classified path is mounted;
        every route on the portal router (26 editor routes included) and every
        /api/admin route on the other five is classified; the suspend / disable
        aliases are fail-closed critical; alerts is unresolved (R-420-04/05).
  AD-20 (R-420-01) credit, lost provider reply after commit → 502
        operation_uncertain naming the operation, the audit action id and the
        reconcile path; Stripe received the idempotency key and the marker;
        the operation row and outcome row say uncertain; a retry under the
        same id → 409, no second provider call, no ledger row; reconcile finds
        the effect by marker (one list call), completes the ledger once, no
        new credit; a further retry replays the receipt: still one call.
  AD-21 ledger write fails after provider success → 502 with the provider
        reference; reconcile completes the ledger from it with no provider
        lookup and no new credit.
  AD-22 operation_id required (422 when absent or malformed); the same id with
        a different amount → 409 operation_mismatch; two ids with equal
        amounts → two credits; the receipt route shows ids and state only.
  AD-23 refund carries the key and the marker; nothing is applied locally for
        a lost attempt; reconcile with no marker at the provider →
        not_effected; a retry under the same id succeeds as attempt 2 with the
        two intent rows sharing the operation id.
  AD-24 (R-420-02) suspend and facility disable whose write commits before
        the acknowledgement is lost → 500, the target changed, outcome
        uncertain with the boundary set; a read-back failure after the write →
        uncertain; an already-disabled facility → 409 before any intent row.
  AD-25 provider-invoice void landed write → 502 operation_uncertain, outcome
        uncertain; reconcile attributes the local-only effect by state and
        completes the ledger; legal-hold place whose core write lands → uncertain.
  AD-26 (R-420-03, real local Mongo through the #406 editor adapter) a suspend
        whose outcome row is lost → the POST acknowledgement and the stored
        receipt carry audit_outcome_recorded false and the audit action id, the
        domain change stands, only the intent row exists; a receipt recovered
        from the domain proof reads the outcome back by its exact id and,
        the row being absent, says unknown (not false: the proof does not
        know); nothing is
        replayed or repaired.
  AD-27 (R-420-05) alerts with the store down returns customer and facility
        references → its classification is unresolved, not routine; the loss
        is counted, not hidden.
  AD-28 (D01, real Mongo) two concurrent retries of a failed operation → one
        enters attempt 2, the other is 409 operation_in_progress, one effect;
        a claim write that fails → 503 operation_not_durable, the body never
        runs, the durable state unchanged; a claim race lost after the read →
        409; a recovery context that cannot be stored → 503 before any effect.
  AD-29 (D02) an effect on page two is found by walking pages; missing
        context → insufficient_evidence with no provider read and no retry; an
        unreadable lookup → insufficient_evidence. A matching refund is judged
        by status: failed → provider_failed, nothing applied, a retry under
        the same id is 409 operation_provider_failed; pending → in_flight,
        uncertainty kept, then succeeded once it settles; a stored reference
        whose amount mismatches → insufficient_evidence.
  AD-30 (D03) a retry after not_effected replays the pinned request under the
        same key byte-for-byte (the strict fake would reject a changed one);
        the attempts carry two audit ids while the request keeps the first.
  AD-31 (D04) refund A applies locally then loses its ledger write; refund B
        succeeds (total 2000); reconciling A completes the ledger without
        touching the total (still 2000), two ledger rows, two markers; a
        provider-ledger insert that landed but lost its acknowledgement is
        found by operation id, not duplicated; two concurrent reconcilers →
        one owner (real Mongo); an active attempt is not taken over, a stale
        one is.
  AD-32 (D05) a completed full provider refund retried under the same id →
        the receipt (200, replayed), one provider call; the same id from
        another actor → 409 operation_mismatch; a void of an already-cancelled
        subscription → no-op with its operation id, and replays.
  AD-33 (D06 / D09, real local Mongo) a completed editor receipt recovered
        from the domain proof while the audit store is unreadable carries
        audit_outcome_recorded null; a further read while it is still
        unreadable leaves it unknown; the next read once the store answers
        verifies it (true, outcome success), stores it, and a known status is
        never re-read; the domain effect stands and nothing is replayed. This
        test did not exist at b7d1026 although the records of that head said
        it did and passed (Codex R-420-D09); it exists now and passed.
  AD-34 (D01 second round, real local Mongo) two reconcilers holding the
        same stale snapshot → exactly one claims (a new lease version and
        owner token); an expired owner resuming while the new owner is still
        reconciling has its result dropped, and again after the new owner
        finished; an attempt taken over mid-flight is fenced on its provider
        reference, ledger id and completion (the row stays reconciling under
        the new owner); a fenced prerequisite write before any effect is 503
        operation_not_durable.
  AD-35 (D02 second round) a cached credit reference whose provider amount is
        wrong stays insufficient_evidence / amount_mismatch on every
        reconcile (one validating read each, no ledger row, retry 409) and
        succeeds through the same read once the provider's record matches; a
        direct refund reply pending → 202 in_flight, audit outcome pending,
        nothing applied, replay 409, reconcile in_flight then succeeded once
        settled (one provider call, one ledger row); a direct failed reply →
        409 provider_failed, audit outcome failed, nothing applied, retry 409
        operation_provider_failed; a reply missing a field the provider
        always returns → 502 missing_fields, nothing applied, reconciled from
        the provider's complete record.
  AD-36 (D03 second round) after not_effected a retry refunds the pinned
        payment at the provider and locally although a newer payment exists
        (context and ledger name it); an omitted amount is resolved once and
        pinned; after another refund moved the balance the retry is 409
        operation_binding_changed with no provider call and the operation
        refused; a provider-invoice refund is bound the same way.
  AD-37 (D04 second round; AD-37b the same on real local Mongo) refund A
        pauses after its own increment, refund B completes (refunded), A
        resumes with a stale derivation that matches nothing and settles from
        the fresh total: final status refunded, total 5000, two markers, two
        ledger rows, both 200; on real Mongo GET of either operation is 200
        with no BSON id in the receipt.
  AD-38 (D07, real local Mongo) a normal credit: POST, GET and replay 200,
        one provider effect, one ledger row with the deterministic id, no _id
        anywhere in the response, the stored receipt or the GET; a lost-reply
        credit: 502, reconcile succeeded, GET and replay 200 carrying the
        reconciliation's audit summary, one ledger row.
  AD-39 (D08) acknowledged: the reconciliation's summary is taken after its
        audit context exits, matches the outcome row, is persisted and carried
        by GET and by a replay; failed: its outcome row lost after the effect
        → audit_outcome_recorded false, persisted, not re-read; its identity
        cannot be declared → 503, nothing read, ownership released; the save
        after the audit context fails → the declared identity stays with an
        unknown verification, shown as unknown while the store cannot be
        read, re-read by that exact id once it can, persisted, not re-read
        again; earlier reconciliations are history.
  AD-40 (D03 third round) the binding pinned in USD, the required intent row
        fails (503, no provider request, no provider call); the subscription
        becomes EUR; the retry under the same id sends and stores USD, equal
        to the pinned context; evidence in another currency is
        insufficient_evidence / currency_mismatch until it matches.
  AD-41 (D08 third round) reconciliation A insufficient (summary kept or
        lost), B succeeds with its outcome row and summary save lost: B's
        response says false; GET and replay carry B's id with the
        verification unknown (an absent row is not a confirmed loss) and
        re-read it on every GET; A's summary is history; a GET that read A's
        verification before B took over cannot write it over B's summary and
        shows the current row; one provider effect per operation.
  AD-43 (D11, real local Mongo) the suspension's outcome insert paused after
        its domain proof is saved; a receipt GET during the pause recovers the
        receipt as completed with the exact audit id and the verification
        unknown (also when the store was unreadable first, then readable while
        the row is still absent); the insert lands; the original POST carries
        its verified status (true) onto that receipt; later GET and replay say
        true without another audit read; one outcome row, one proof, one
        suspension.
  AD-42 (D08 fourth round) the outcome insert paused after the identity was
        declared, for the original attempt and for a reconciliation already
        succeeded: a GET during the pause shows the id with the verification
        unknown and caches nothing; the insert lands, the final summary write
        is lost, the direct response says true; later GETs find the row,
        persist true, a replay carries it; one provider effect each.
Frontend (Jest): AdminLayout.auditDegraded.test.jsx (6): healthy → no banner;
  degraded → role=alert with the count, the window, the process scope and the
  own-write clause, never a blanket refusal; a first health read that fails →
  "unknown" (role=status); a failed refresh → the last observation marked
  stale with both times; healthy-then-failed → a stale status; null → nothing.
  useRegisteredEditor.audit.test.jsx (5): a lost outcome audit → warning toast
  and auditNotice, the action completes once; an uncertain outcome → "do not
  repeat"; a confirmed outcome → no notice; an explicit null → "verification
  unknown" (D06), not coerced to a failure; no audit fields → nothing.
Regression: the suites that exercise the wrapped routes (assist P01-A/P01-B,
  admin console, dunning engine, care reminders, provider refund/void,
  practice payee, refund/void/credit authority, retention, admin portal,
  role-scoping batches, platform-role isolation, audit service, guards); the
  whole frontend suite; the CI-mode build; the full non-live backend suite.
  Test-support change: backend/tests/audit_test_support.py (an acknowledging
  in-memory store; a capture that includes record_required). Nine existing
  suites gained a fixture beside their own (two capture the fail-closed tier
  in the same shape as before; seven install the store). No existing
  assertion was changed.

Classification addendum (D-08a, Founder-approved 18 Oct 2026; APG_DECISION_LOG.md
  row D-08a; table decisions/founder_decisions_2026-10-18/
  audit_route_classifications_approved.csv, 77 rows):
  The 77 routes this packet left unresolved now have approved audit classes:
    ROUTINE_READ (3)         GET /api/admin/billing/fee-tiers,
                             GET /api/admin/billing/barn-platform-fee,
                             GET /api/admin/retention/policy — static / default
                             configuration, no customer-specific records; may
                             answer during audit-write failure behind the
                             existing degraded indication and failure count.
    FAIL_CLOSED_READ (45)    a sanitised access audit persisted before any
                             customer, financial, support, security or
                             operational receipt data is disclosed; the
                             aggregate CSV export under a stricter export rule.
    FAIL_CLOSED_ACTION (29)  intent persisted before the mutation, the outcome
                             linked by a stable action identity, safe before /
                             after evidence, uncertainty reconciled; aliases on
                             the same action contract; a retry never repeats an
                             effect; receipt GETs may reconcile stored
                             acknowledgements or audit metadata, never replay
                             the domain effect.
  These are additional classifications; the classes this packet already
  implemented are unchanged. Audit class is separate from permission: the
  table's permission notes are reconciled into the D-02 / D-05 permission
  matrix **before** P01-E2 implements any class — a design / records step that
  is an explicit entry requirement of P01-E2, produced and reviewed (Codex)
  before P01-E2 starts, so the schedule cannot defer it; runtime role
  enforcement of that matrix stays with P01-H, later in the order. Production
  bans and customer / guardian consent checks still apply; audit-failure
  policy never grants permission, and an audit class is not a permission.
  Implementation: packet P01-E2 (ADM-005 part 2), positioned after P01-D in the
  build order with the reviewed matrix reconciliation above as its entry
  requirement; it moves the 77 entries out of UNRESOLVED in core/audit_policy.py
  with exact route-inventory coverage, persisted-audit read-back tests,
  disclosure / action refusal tests, normal-path tests, alias consistency and
  no-effect-replay tests, and corrects the OUTSIDE_P01E_ROUTERS comment. The
  five outside-router routes stay outside this packet; their ownership roles
  and authority boundaries are in outside_p01e_followups.md (18 Oct), and
  since 19 Oct 2026 (Founder decision D-08b; decisions/
  founder_decision_D-08b_2026-10-19.md) their scoped packets are assigned:
  P01-E3 provider-invoices run, P01-E4 Pulse visibility policy, P01-E5
  trainer-package resync, P01-E6 guardian restriction create + withdraw
  under the D-08b protective-creation / withdrawal policy (which supersedes
  the earlier "open domain review" statement, kept as history). Packet files
  PACKET_P01-E3…E6_ADM-005-outside.md; gate placement APG-01 on ADM-005's
  row; prerequisites per packet; none of them is started by being named.
  Correction: not every unresolved route attempts an audit write today, so the
  failure count captures failed attempts, not all unaudited activity.
  Classification acceptance does not complete ADM-005; P01-E2's acceptance,
  this packet's Founder acceptance and the gate remain separate.

Data change: none (new audit rows: `<action>.intent`, `job.*`; new metadata
  keys action_id / phase / external_started_at; new ledger field
  audit_action_id). Rollback: revert the commit.
Authority: build/review under the standing build assignment and D-08; merge
  per the Founder's auto-merge instruction after Codex review and GitHub
  approval; auto-merge off until Codex reviews the head.
```

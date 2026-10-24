# Build packet P01-E2: the 77 Founder-approved audit classes (ADM-005 part 2, D-08a)

```text
Gate: APG-01 / review checklists RV-02, RV-B, RV-D, RV-H, RV-04, RV-05
Task: ADM-005 Define and implement durable audit for privileged operations (part 2)
Owner: Claude Code builds; Codex reviews. Accountable: Founder.
Authority: D-08 (accepted with amendments 15 Oct 2026) and its addendum D-08a
  (18 Oct 2026: the 77 audit classes in decisions/founder_decisions_2026-10-18/
  audit_route_classifications_approved.csv, 3 routine reads / 45 fail-closed
  reads / 29 fail-closed actions); D-02 / D-04 / D-05 as recorded; the Founder's
  accepted build order (P01-D → P01-E2 → P01-H). Implementation authority only.
Entry requirement (met): the 77 routes' permission notes reconciled into the
  D-02 / D-05 permission matrix (APG-01_PERMISSION_MATRIX_D02_D05.csv / .md,
  Codex-approved, merged as e19b538 on 23 Oct 2026). This packet starts from
  that main. The permission side of every route is the matrix's and is enforced
  by P01-H; an audit class is not a permission (D-08a).
Status: BUILT 23 Oct 2026 on claude/admin-portal-p01e2 from main e19b538
  (evidence/P01-E2/P01-E2_BUILD_RECORD_2026-10-23.md). Codex reviewed 9589afb
  on 23 Oct: REWORK (R-487-01, R-487-02, N-487-01, N-487-02); all four repaired
  on the same branch the same day (see "Rework" below); awaiting Codex review
  of the repaired head; auto-merge off. Not Founder acceptance, not ADM-005 completion, not APG-01
  closure. Packet row: APG-00_FIXTURES.md §3 (P01-E2, medium / high).

Problem: P01-E (merged d77dac9, accepted D-22) left 77 privileged routes named
  UNRESOLVED in core/audit_policy.py (fail-open, losses counted, behaviour
  unchanged) pending a Founder classification. D-08a supplied all 77 classes.
  Until they are implemented, a customer record can be disclosed, and an
  administrative or financial-policy change can be made, without a
  persisted audit row (the loss is counted, not refused).

Scope (exactly the 77 rows of the D-08a table; nothing outside it changes
  class):
  Fail-closed reads (45): a sanitised access row is acknowledged before any
    customer, financial, support, security or operational receipt data leaves
    the server; the aggregate CSV export under the stricter export rule;
    receipt GETs may reconcile stored acknowledgements or audit metadata, never
    replay the domain effect.
  Fail-closed actions (29): an intent row acknowledged before the mutation;
    the outcome linked by action_id; safe before / after evidence; uncertainty
    reconciled; an alias on the handler's contract; a retry never repeats an
    effect. The 29 rows are twenty canonical routes and nine editor-command
    aliases (N-487-01; the practice fee tier shares the provider fee tier's
    handler); the aliases call the canonical handlers and carry the audit id
    on their receipts (#406 / P01-E plumbing).
  Routine reads (3): static / default configuration with no customer record;
    they answer during an audit-write failure behind the existing degraded
    indication and failure count.
  Out of scope: the five outside-router routes (P01-E3 … E6, D-08b); the
    sixteen F-PM-4 routes (named, unchanged, proposed to the Founder below);
    any permission change (P01-H).

Design:
  Reads: core/audit_route.AuditedRoute, the route class every admin router
    already uses for the P01-E denial row, now writes the access row for every
    route in audit_policy.GENERIC_ACCESS_ROWS (the 45): once the handler has
    produced a success response and before it is sent, `admin.read.access`
    (actor; the route template; the path ids; the query keys; no values, no
    record content) goes through audit.record_required; a store that does not
    acknowledge raises AuditUnavailable (503) and the response is discarded.
    The same row is written fail-open (audit.record) for the three routine
    reads so a lost row is counted. The four Assist reads keep P01-E's
    in-handler required row and get no second one. The handlers' own
    fail-open detail rows (18 of the 45 already wrote one, e.g.
    admin.portal.read.users) are unchanged; the access row is the D-08a gate,
    the detail row stays the detail (consolidation is a later packet).
    Why the route class: a read discloses nothing before its handler runs,
    so the gate is route-level and uniform; why after the handler: the
    actor is resolved by the route's dependencies, and "before disclosing"
    is satisfied because nothing is sent until the row is acknowledged.
  Actions: by hand in each of the twenty canonical routes, as P01-E did
    (the "uncertain" verdict depends on where the first irreversible write
    sits, which only the handler knows): audit.required_action around the
    mutation, act.effect_started() right before the first local write
    (R-420-02: a write may commit before its acknowledgement is lost), the
    existing fail-open audit.record turned into the linked outcome
    (act.note), the receipt carrying act.summary() (audit_action_id,
    audit_outcome, audit_outcome_recorded) so the editor aliases show it.
    users approve / reject / reactivate / request-info: the shared
      _apply_user_mutation gains required=True (suspend already had it).
    facilities PATCH, reenable; support status / assign / notes (note body
      never in the row); billing: fee-tier assign (both PUTs through
      _assign_fee_tier), barn platform-fee assign, KYC review, KYC override,
      payouts backfill (intent before the provider read; effect at the local
      records; a Stripe refusal is a refused outcome), resync ×2 (_log_action
      with the handle), webhook-event note (note body out of the row:
      presence and length only); retention recovery rewrap (apply only; a dry
      run writes nothing and leaves no intent); seed (intent after the
      attempt row, before the reset).
  Action identity (R-487-01, added in the rework): every one of the twenty
    runs through core/admin_action_claims.run. The Idempotency-Key header (or
    a key the server mints and returns on every answer, an uncertain one
    included) names the action; an alias passes its own receipt id. A claim
    record (admin_action_claims) holds the fingerprint of the input, one
    action_id for every attempt, a lease, and the plan the first attempt
    fixed (timestamps, ids, before evidence; never a note body). Each
    single-record write stamps _editor_command_proofs["admin_action:<claim>"]
    in the same update (an alias's own receipt key under an alias), the field
    every read serializer already strips. The intent row has a deterministic
    id, so a retry writes the same row. A retry under the same key: completed
    → the receipt again (replayed), never the effect; another attempt holding
    the lease → 409 admin_action_in_progress; uncertain → the record's proof
    is read: landed → the idempotent remainder (ledger row keyed to the
    action) and an admin.<action> resolution row on the same action_id;
    unreadable → 409 admin_action_unresolved, held; absent → the write runs
    again under the same action_id and cannot apply twice (the support-note
    push and the barn-fee history push are conditioned on the proof being
    absent; review and ledger rows have fixed ids; set-type writes repeat the
    first attempt's values). The same key with different input → 409
    admin_action_mismatch; a malformed key → 422. A request under a new key
    first settles an earlier uncertain claim on the same record whose proof
    is present, so a desired-state no-op never hides a landed write that lacks
    its ledger row and outcome. Payout backfill, the two resyncs, the rewrap
    and the starter reset are re-derivations with no single-record proof:
    a retry re-runs them under the same action_id; their ledger rows are keyed
    to the claim. An uncertain answer is 503 admin_action_uncertain with the
    action_id and the key (it was a bare 500).
  Starter reset (R-487-02): core/seed_data.run_seed no longer clears
    audit_log; the attempt row, this action's intent and its outcome, and all
    earlier history survive the reset (a guard refuses the list if audit_log
    is ever added back).
  Rewrap counters (N-487-02): the outcome keeps an explicit allowlist of the
    real service's nested integer counters (rewrapped, held, already_current,
    key_unavailable, changed_during_rotation, policy_migration_required,
    would_rewrap) and the truncation flag; nothing else from the batch.
  Inventory: audit_policy.py names the 77 route by route in the table's
    words (_D08A_FAIL_CLOSED_READS, _D08A_ACTION_SUBTYPE,
    _D08A_ROUTINE_READS), merged into the P01-E sets; ACTION_CLASS carries
    the table's subtype; UNRESOLVED is empty and kept as a name;
    OUTSIDE_P01E_ROUTERS keeps the five with their packets; a new
    UNCOVERED_PLATFORM_ROUTES names the sixteen F-PM-4 routes (classify →
    "uncovered"), outside ALL_CLASSIFIED, behaviour unchanged.

Acceptance → tests (backend/tests/test_admin_audit_p01e2.py, real app on the
  local database unless noted; plus the P01-E suite with three assertions
  updated to the Founder's classes):
  AE-1  the policy module equals the D-08a table row by row (class, subtype);
        P01-E's classes untouched; sets disjoint; UNRESOLVED empty; ALL =
        4 + 18 + 13 + 77; UNCOVERED = the matrix's F-PM-4 list (16), unclassified.
  AE-2  every fail-closed read is driven: a 2xx answer has exactly one access
        row (route template, ids ≤ 64 chars, query keys only); a refusal has
        none; twenty named routes are asserted to answer 200 for a super-admin
        with a proven session (N-487-01: the other templates are driven with
        placeholder ids and may answer 404 / 422 before any data; that is not
        claimed as a successful read); the Assist reads get no second row.
  AE-3  with a store that does not acknowledge, no fail-closed read answers
        200, eight named routes are asserted 503 audit_unavailable, and the
        health indication shows the losses (N-487-01: a placeholder detail id
        that answers 404 / 422 is not counted as a measured denial).
  AE-4  the three routine reads answer 200 with the store down and the loss is
        counted; on a working store they leave a fail-open access row.
  AE-5  every one of the twenty canonical actions (N-487-01: the practice fee
        tier and the starter reset added): with the store down the intent is refused
        before any write (the target row is unchanged, 503); with the store up
        an intent row precedes the write and the outcome row shares its
        action_id; the receipt carries audit_action_id / audit_outcome.
  AE-6  an editor alias of a wired action carries the same audit id on its
        receipt and a retry under the same request id repeats no effect.
  AE-7  the note bodies (support notes, webhook-event note) never reach an
        audit row; the facility edit records changed fields only.
  AD-19 (P01-E) the classification is disjoint and names only mounted
        routes; AD-27 the alerts read is fail-closed (was unresolved).
  Rework cases (backend/tests/test_admin_action_claims_p01e2.py, real app on
  the local database; faults injected on one Motor call):
  AC-1  support note, acknowledgement lost after the write: 503
        admin_action_uncertain with the action_id and key; the retry under the
        key answers reconciled with the same action_id; one note, one intent
        row, an uncertain outcome and one resolution row; a further retry is a
        replay; the note body is in no audit row and not on the action record.
  AC-2  a minted key returned on the uncertain answer confirms the action.
  AC-3  a delayed write: the first attempt's request never reached the
        server; the retry applies once; the first attempt's write delivered
        afterwards matches nothing; outcomes uncertain then success, one id.
  AC-4  a retry while another attempt holds the lease: 409
        admin_action_in_progress, nothing applied, no intent; after the lease
        lapses the retry takes over under the same action_id and applies once.
  AC-5  the same key with different input: 409 admin_action_mismatch, no
        effect; a malformed key: 422.
  AC-6  fee tier, acknowledgement lost before the ledger: the retry under the
        key writes the one ledger row with the previous terms (standard → pro)
        and the resolution row; a later new-key request is a true no-op.
  AC-7  Codex's reproduction (no key reused): the second request settles the
        landed assignment (ledger row, resolution) before answering no-op.
  AC-8  an outcome row lost after a completed action is written as a
        resolution row on the next answer under the key; one ledger row.
  AC-9  the starter reset through the endpoint and the real seeder: earlier
        history, the attempt row, the intent and the outcome all survive.
  AC-10 an interruption after the destructive boundary: the trail survives,
        the answer is uncertain, the retry settles it under the same id.
  AC-11 the reset stays off by default, refused before any effect with the
        audit store down, and blocked in production.
  Rewrap (test_recovery_disposition.py): the real rewrap_batch through the
        route; the outcome carries counts {already_current: 1} and no
        plaintext, ciphertext or key material.

Findings for the Founder (proposals, not implemented; D-08 makes every class
  a Founder decision):
  F-P01E2-1 (from F-PM-4 / F-PM-1): sixteen platform-gated or platform-branch
    routes outside the P01-E routers have no audit class. Proposed classes
    for a D-08c addendum: fail-closed reads for the five legacy billing
    reads, GET /api/admin/barns, the two review-queue reads, the
    minor-contact and pulse platform branches; fail-closed actions
    (access_change) for grant-facility-access and the review-queue approve /
    reject; fail-closed actions (messaging) for the SMS proof-send, the drain
    and the SMS editor alias. Implementation would wire routes/admin_billing.py,
    routes/admin_review.py and notifications.py for the route class and the
    contract (a named follow-up packet). Behaviour unchanged until then.
  F-P01E2-2: 18 of the 45 reads keep a fail-open detail row beside the
    access row (two rows per read). Consolidation into one required row
    with the detail metadata is a later records-free change; proposed for
    P01-H or a cleanup packet, not done here to keep this packet to D-08a.

Rework dispositions (Codex review of 9589afb, 23 Oct 2026):
  Pack: reviews/codex_pr487_rework_9589afb_2026-10-23/ (byte-for-byte, 34 / 34
    checksums).
  R-487-01 repaired: the action identity above, on all twenty canonical routes
    (inventory: the twenty are every newly classified canonical mutation;
    P01-E's suspend shares the user helper and gains it too; P01-E's facility
    disable, legal holds, retention run, tenant reset, refunds and the other
    P01-E actions are unchanged here). The approved guarantee is unchanged in
    the records.
  R-487-02 repaired: the reset keeps the audit trail (above).
  N-487-01 applied: 20 canonical + 9 aliases; AE-5 covers all twenty; AE-2 /
    AE-3 claims narrowed to what is measured.
  N-487-02 applied: the rewrap counters allowlist and a real-shape test.
  Not changed: ordering between two different keys on one record (each
    applies or is refused on its own terms); no frontend change (the admin UI
    calls the aliases, which carry their receipt id; no frontend code calls the
    twenty canonical routes directly); admin_action_claims has no retention
    rule yet (proposed with P01-H or a cleanup packet).

Data change: none (new rows `admin.read.access`, `<action>.intent`, and on a
  settled uncertainty `<action>` with phase resolution; new action names
  admin.billing.resync, admin.retention.recovery.rewrap, admin.seed;
  webhook-note rows carry presence / length instead of the note; a new
  admin_action_claims collection; proofs under _editor_command_proofs on the
  target records; audit_log is no longer cleared by the dev-only starter
  reset). Rollback: revert the commit.
Authority: build / review under the standing assignment and D-08 / D-08a;
  merge per the Founder's auto-merge instruction after Codex review and
  GitHub approval; auto-merge off until Codex reviews the head.
```

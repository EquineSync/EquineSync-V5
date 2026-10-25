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
  on 23 Oct: REWORK (R-487-01, R-487-02, N-487-01, N-487-02), repaired as
  945a5ca. Codex reviewed 945a5ca on 23 Oct: REWORK (R-487-D01 … D07,
  N-487-D01 / D02), repaired as e56053a. Codex reviewed e56053a on 24 Oct:
  REWORK (R-487-D07 open, R-487-D08 new, R-487-D02 and R-487-D06 narrowed);
  D08, D02 and D06 repaired as 37788f2. Codex reviewed 37788f2 on 24 Oct:
  REWORK (D08 resolved; D02 and D06 remaining; D07 open with six amendments to
  the proposal); D02 and D06 repaired as 10216db and the D07 proposal amended
  (v2). Codex reviewed 10216db on 24 Oct: REWORK with only R-487-D07 open (D02,
  D06, D08 resolved). The D07 design (proposal v3) was approved, Care's shared
  contract amendment accepted as a shared-interface proposal, and the canonical
  ACK approved after two corrections (D07-ACK-01, D07-ACK-02). Care's default-off
  shared change merged to main as 098fe330 (#492); main is merged into this
  branch and D07 is implemented to that contract as eb46a4a (see "D07
  integration dispositions"). Codex reviewed eb46a4a on 24 Oct: REWORK
  (R-487-D07-01 direct/alias collision, R-487-D07-02 association schema before
  "no seal", R-487-D07-03 null proof container), repaired on the same branch
  (see "D07 integration rework dispositions") as 72eefdb. Codex reviewed the
  merged head c6a81cd on 24 Oct: REWORK (R-487-D07-04 direct-first receipt-key
  collision), repaired on 72eefdb and rebuilt on current main (see "D07-04
  dispositions"); awaiting Codex review of the rebuilt head; auto-merge off. Not Founder acceptance, not ADM-005 completion, not APG-01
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
  Action identity (R-487-01, reworked for R-487-D01 … D07): every one of the
    twenty runs through core/admin_action_claims.run. The Idempotency-Key header
    names the action and is required (R-487-D08): the caller holds the identity
    before anything happens, so a whole lost answer never strands a retry; a
    request without one is refused with 428 admin_action_key_required before any
    claim, audit row or effect (the refusal suggests a key). An alias passes its
    own receipt id. P01-E's facility disable (critical, D-08) runs through the
    same runner since D07, so its alias can seal a refused intent like the
    others; its step-up, validation, already-disabled 409 and the details kept
    off the audit row are unchanged. A claim record (admin_action_claims) holds
    the input fingerprint, one action_id for every attempt, the initiating actor
    (id, platform role), a lease and the plan.
    Authority (D01): the route's own gates run first, and a route's target-level
      check (the user mutations' actor-over-target rule) runs inside the runner
      before every path, replay and reconciliation included.
    One plan, one owner (D02, D04): every claim transition (plan, effect marker,
      settlement) is a compare-and-set on the holder's lease that must match; a
      holder fenced out by a takeover applies nothing. The first stored plan is
      immutable and every later attempt adopts it; completion reads only the plan
      and the initiating actor, never the request that triggers it (a resolution
      row records initiated_by and resolved_by).
    Fenced writes (D03): every single-record write is filtered on its own proof
      being absent and stamps _editor_command_proofs[<proof key>] in the same
      update (an alias's own receipt key under an alias), the field every read
      serializer strips; a late delivery matches nothing, whatever changed since.
    Retry under the key: completed → a read-only receipt (no domain write; a lost
      outcome row is then written as a resolution row); live lease → 409
      admin_action_in_progress; effect never started → runs; effect possibly
      started → the record's proof is read: landed → the bounded completion
      (ledger rows keyed to the action, the KYC account pointer moved only from
      the value it had at planning, suspend's session revoke only while the user
      is still suspended by this action and only for sessions issued before it)
      and a resolution row on the same action_id; unreadable → 409
      admin_action_unresolved, held; absent → the fenced write runs again. Same
      key, different input → 409 admin_action_mismatch; a malformed key → 422.
    Siblings (D05): a request under a new key first reads every unsettled claim
      on the record (state and target selected in the query, no page cap) and
      settles those whose proof is present; one that cannot be read or taken is
      an explicit held answer; a refused or no-op claim clears its marker.
    Re-derivations (D06): payout backfill, the two resyncs, the rewrap and the
      starter reset have no single-record proof; an uncertain one is held (409
      admin_action_unresolved), never re-run automatically; their ledger rows are
      keyed to the claim. An uncertain answer is 503 admin_action_uncertain with
      the action_id and the key.
    Alias not applied (D07, on Care's contract from main 098fe330): every one of
      the eleven aliases opts in (register_editor_command not_applied=, with the
      strict positive observer as reconcile). Admission (D07-ACK-02): before any
      call into the canonical handler the alias reads its stored receipt row and
      requires it pending, well formed (Care's _not_applied_editor_binding) and
      equal to the request in identity, context and base version; otherwise 409
      editor_receipt_pending, reason receipt_binding_unconfirmed, and nothing
      canonical runs. Only then are claims.alias_key and claims.alias_binding set,
      each with its own token, reset in finally. Association (correction 2): a
      fresh alias claim records the closed sixteen-field association (the
      receipt's editor half, frozen from the stored row, and the claim's
      canonical half) once, at creation; a later attempt with a different
      association is held (409 admin_action_unresolved). Key ownership
      (R-487-D07-04): every action key is owned per actor by one protocol,
      decided by a unique insert in admin_action_keys; the alias reserves its
      receipt id at admission (before any further awaited work) and again in
      the runner; a direct request is held (409 admin_action_unresolved) before
      any claim, audit row or effect when the key is owned by an alias or names
      a stored editor receipt; alias claims live in their own claim-id
      namespace, so neither protocol can create, take or complete the other's
      claim, and an alias always proceeds under its own association. Protocol
      fence
      (R-487-D07-01): an existing claim carrying any association (malformed or
      null included) belongs to the alias protocol; a request without an
      admitted alias binding is held (409 admin_action_unresolved) before any
      takeover, audit row or effect. Seal: when the intent
      is refused before any effect on a request carrying the current admitted
      binding (whose association equals the claim's), the runner seals the
      claim under its own lease BEFORE any release: the compare-and-set requires the exact lease,
      state running, no effect marker and the unchanged association, and writes
      only state sealed_no_effect, reason intent_refused, sealed_at, the
      cleared lease and expiry, and updated_at. The claim is read back whatever the write
      returned or raised; only a confirmed seal yields the witness (the
      association, the fixed schema admin_action_not_applied/v1 and the exact
      persisted reason and sealed_at), raised as Care's CommandNotApplied; an
      unconfirmed seal answers the plain refusal with no release. A sealed claim
      refuses every later transition (_cas excludes it; _take answers 409
      admin_action_not_applied). Observer (D07-ACK-01): confirmed_not_applied
      reads at most two claims by proof key and validates the single candidate
      (recognised state, self-consistent id, proof key, action id, alias
      mapping, actor, the candidate's own canonical fields by schema (64-hex id,
      fingerprint and proof key; bounded non-blank action id, action and
      resource type; resource id null or bounded non-blank), and any present
      association as the closed schema (sixteen keys in order, each field typed
      and bounded) and against its exact sources, key order included) before it
      may answer no seal (R-487-D07-02); a valid seal is the witness; anything else
      holds. The positive observer reports domain proof only (R-487-D07-03: an
      absent proof container is no proof; a present non-mapping, null included,
      is malformed and holds): the audit
      identity is carried with its verification unknown and the shared recovery
      re-reads it once by exact id. The interim release (_release_refused) is
      removed. Direct keyed requests carry no association and keep their
      behaviour (a refused intent releases open; the same key then runs).
    Historical evidence (R-487-D02): a completion records what the action
      itself did, from its plan: the barn-fee ledger's effective terms (the
      platform default included) resolved when the action was planned and
      frozen in the plan, the fee tier's rate frozen the same way (a plan
      without frozen terms is reported with historical_terms_recorded false,
      never reconstructed from today's configuration), a user action's after-state as its
      before-state with its own write applied, a facility re-enable's after
      status from its write. The record as read at completion is a separate,
      named observation (observed_now / observed_status_now).
    Stored data (N-487-D01): the plan holds timestamps, ids, before evidence, and
      the reason strings of the financial-policy actions (fee tier, barn fee, KYC
      override: the new reason and, inside the before evidence, the previous
      one), which the intent audit row and the ledger already record. It never
      holds a support or webhook note body, a user review note, a KYC review
      note, changed facility values or an assignee email: an effect takes those
      from its own request, whose fingerprint the claim pins. No retention rule.
  Starter reset (R-487-02, R-487-D06): core/seed_data.run_seed no longer
    clears audit_log; the attempt row, this action's intent and its outcome, and
    all earlier history survive the reset (a guard refuses the list if audit_log
    is ever added back). R-487-D06 (delta-3): the /api/seed route refuses the
    reset (409 starter_reset_unavailable) after its access and step-up gates and
    before any claim, intent or effect, recording the attempt as denied, until a
    writer-enforced maintenance boundary exists. Nothing the server can read
    proves a record predates a reset (a client-generated id or timestamp can
    predate a delayed insert; a standalone server has no snapshot). run_seed is
    used only by the startup auto-seed, which runs on a database with no users.
  Rewrap counters (N-487-02): the outcome keeps an explicit allowlist of the
    real service's nested integer counters (rewrapped, held, already_current,
    key_unavailable, changed_during_rotation, policy_migration_required,
    would_rewrap), the truncation flag and the non-secret continuation id
    (N-487-D02: a replayed page returns next_after); nothing else from the batch.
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
  AE-5  nineteen of the twenty canonical actions (N-487-01: the practice fee
        tier added; the starter reset is refused before any effect, AE-5b): with the store down the intent is refused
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
  AC-2  (D08) a request without a key is refused 428 with no claim, audit row or
        note; AC-2b a whole lost answer is recovered by the caller's key, changed
        input under it is refused, and a second key is a second note.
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
  AC-9  (delta-3) an enabled reset is refused 409 before any effect; every record,
        the earlier history and a denied attempt row remain; no intent, no claim.
  AC-10 an interruption after the destructive boundary: the trail survives,
        the answer is uncertain, the retry settles it under the same id.
  AC-11 the reset stays off by default and blocked in production.
  AC-10 / AC-10b (delta-1 / delta-2 reset retry and late-delete cases) were
        retired at delta-3: the reset route no longer runs, so they are replaced
        by AC-9, AE-5b and the delta-matrix D06 refusal case.
  Rewrap (test_recovery_disposition.py): the real rewrap_batch through the
        route; the outcome carries counts {already_current: 1} and no
        plaintext, ciphertext or key material; a replayed page keeps its
        truncation flag and next_after.
  Delta matrix (backend/tests/test_admin_action_claims_delta_p01e2.py):
  D01   a replay by an operator demoted to support_admin is 403, like a fresh
        request; a completed suspend replay after a reactivation revokes no
        new session; a completed KYC review replay leaves the pointer on the
        later review (two review rows).
  D02   a landed assignment settled by a later request of another operator
        with other input keeps its own inputs and actor in its ledger row and
        resolution; the later action has its own correct row.
  D03   for support status, support assignment, facility edit, fee tier and
        webhook note: a delayed original delivered after the keyed retry and
        after a newer action matches nothing; the newer value stays.
  D04   overlapping owners (core runner): an owner paused in preparation is
        fenced after a takeover; a taker adopts the first stored plan and the
        stalled owner applies nothing; an owner resuming its write after a
        takeover applied it matches nothing; one plan, one effect each time.
  D05   21 no-op claims and 25 unsettled unlanded claims ahead of a landed
        assignment never hide it: its ledger row and resolution are written.
  D07   (updated at integration) an alias refused by audit is a confirmed
        command_not_applied rejection from a sealed claim; the reload and the
        same request replay it and a new request completes; a lost domain
        acknowledgement on an alias stays held and reconciles from the proof
        without a second write.
  D07 claim suite (backend/tests/test_admin_action_claims_d07_p01e2.py; the
        runner on the in-process store with every write recorded, and the real
        local driver for exact embedded-document matching and a raised-write
        readback): the association recorded once and never on a direct claim;
        seal before any release with only the terminal fields written; a lost
        seal acknowledgement confirmed with the persisted seal time; an unread
        or unapplied seal answers the plain refusal and releases nothing; each
        seal precondition (lease, state, effect marker, association, held
        lease); a sealed claim refuses every transition; a stale owner cannot
        seal a claim taken over; direct-key, NoEffect and precondition controls;
        a changed association on an existing claim is held; confirmed_not_
        applied controls (none, valid unsealed with and without association,
        valid seal), 21 invalid-candidate kinds (each unsealed and sealed) and
        10 incomplete-seal kinds that hold, failed reads, two candidates, malformed or unmapped rows, and
        no writes.
  D07 editor suite (backend/tests/test_admin_editor_not_applied_p01e2.py; the
        real portal router on the local database): all eleven aliases refused
        before effect give the confirmed rejection, reload and same-request
        replay, nothing changed, then a new request completes; seven admission
        failures on two aliases with a healthy backend give zero handler and
        runner calls (instrumented), zero claims, zero audit rows, no domain
        change and a pending receipt; an admitted row carries its stored
        fingerprint; ContextVars restored after nested, sequential, exception and
        cancellation paths, with a same-context positive control; a direct
        request after aliases has no binding; lost rejection acknowledgements
        (applied or not) confirm or converge; positive proof with a malformed or
        unread seal record is held; proof and seal together are an integrity
        hold; the positive observer completes from exact proof and holds on a
        malformed one; facility disable keeps its 428, validation, step-up,
        critical class, replay and already-disabled 409.
  Delta-2: D02 a scheduled barn-fee policy settled after its activation keeps
        its as-of ledger (default terms, scheduled); a rejection settled after a
        later approval records its own after-state (rejected) and the live one
        as observed_now (active). D06 (superseded at delta-3 by the refusal
        regressions) records created while the reset runs (same
        second from another process, this process, a new undated string id)
        survive; proven-older records are removed; an undated old string-id
        record is left and counted. These and AC-2 fail on e56053a; AC-2b is a
        control that passes on both.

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

D07 integration dispositions (Codex delta-4 review of 10216db and the D07
  agreement, 24 Oct 2026):
  Packs stored byte-for-byte with this substantive records touch:
    reviews/codex_pr487_delta4_review_10216db_2026-10-24/ (52 / 52),
    reviews/codex_pr487_d07_v3_design_approval_2026-10-24/ (8 / 8),
    reviews/codex_pr487_d07_care_contract_intake_2026-10-24/ (28 / 28),
    reviews/codex_pr487_d07_canonical_ack_corrections_2026-10-24/ (12 / 12),
    reviews/codex_pr487_d07_ack_correction1_review_2026-10-24/ (11 / 11),
    reviews/codex_pr487_d07_ack_correction2_approval_2026-10-24/ (12 / 12).
  R-487-D02, D06, D08: resolved by Codex at 10216db; unchanged.
  R-487-D07 implemented to the approved contract (v3, Care's amendment
    42e0e09f…, the canonical ACK with corrections 1 and 2): main 098fe330 merged
    by rianray2012-coder; the P01-E2 side as described under "Alias not
    applied" above; Care's shared files untouched beyond the merge.
  Behaviour changes asserted beside the earlier cases: an opted-in alias
    answers a lost final receipt write held (409 editor_receipt_pending) rather
    than a 500, and the following read completes it; facility disable's landed
    but unacknowledged write answers 503 admin_action_uncertain like its
    neighbours (it was a bare 500).
  Wording: seed_data's comment states that it writes no audit rows of its own.
  Held by design: an alias retry of a claim created without an association is
    held (no such claim exists outside tests: aliases first ran under the
    runner in this PR).

D07 integration rework dispositions (Codex review of eb46a4a, 24 Oct 2026):
  Pack: reviews/codex_pr487_d07_integration_rework_eb46a4a_2026-10-24/ (4 files,
    3 / 3 checksums), byte-for-byte with this substantive records touch.
  R-487-D07-01 repaired: the protocol fence in claims.run before takeover, and
    seal eligibility tied to the current admitted binding (a stored association
    alone never seals). Regressions: an alias precondition refusal leaves an
    open associated claim; a direct request under the receipt-id key with
    matching input, audit refusing or healthy, is held with no write, audit row
    or effect, and the claim is byte-identical; the alias retry then completes
    once; a malformed or null association fences the same way; a direct
    refusal on its own claim never seals.
  R-487-D07-02 repaired: the candidate's canonical fields and any present
    association are validated by schema and source before "no seal" or a
    witness. Regressions: nine self-consistent malformed values (fingerprint
    malformed, uppercase or null; resource id too long, blank or non-string;
    action id too long; canonical action blank; resource type too long), each
    unsealed and sealed.
  R-487-D07-03 repaired: absent versus present non-mapping proof container.
    Regression through the real router: a valid pending receipt with the
    target's container null holds on GET and on the repeated POST, with zero
    handler and runner calls, claims, audit rows and domain change; the absent
    control stays pending.
  Wording: the seal's write set lists updated_at.
  Boundary kept: sibling settlement (D05) still settles a landed alias claim
    found on the record before a new action; it never seals.

D07-04 dispositions (Codex review of c6a81cd, 24 Oct 2026):
  Pack: reviews/codex_pr487_d07_rework_review_c6a81cd_2026-10-24/ (6 files,
    5 / 5 checksums), byte-for-byte with this substantive records touch.
  R-487-D07-04 repaired: key ownership by unique reservation
    (admin_action_keys, one document per actor and key) plus an alias claim-id
    namespace. Order by order: alias admitted first, then a direct request
    under the receipt id: held before any claim (the reservation, and the
    stored receipt); a direct request after the receipt is stored but before
    admission: held (the stored receipt); a direct request before any receipt
    exists: it is its own direct action, and the later alias completes its own
    action under its association in its own namespace, the direct claim never
    taken, released, settled or sealed, the receipt never stranded; a direct
    audit refusal first: its claim stays open and untouched, and the alias
    retry completes. Keys unrelated to an editor receipt keep their behaviour.
  Rebuilt: the repair is committed on 72eefdb and current main is merged
    afresh; the earlier merge c6a81cd is not extended.

Delta-3 dispositions (Codex review of 37788f2, 24 Oct 2026):
  Packs: reviews/codex_pr487_delta2_rework_e56053a_2026-10-24/ (50 / 50) and
    reviews/codex_pr487_delta3_rework_37788f2_2026-10-24/ (43 / 43), both
    byte-for-byte with this substantive records touch.
  R-487-D08 resolved by Codex (bounded to the examined callers).
  R-487-D02 repaired: the barn-fee terms (default included) and the fee-tier
    rate are frozen in the plan; a changed default before settlement no longer
    reaches the ledger; plans without frozen terms are reported, not invented.
  R-487-D06 repaired by refusal: the reset route refuses before any effect until
    a writer-enforced boundary exists (Codex's stated alternative).
  R-487-D07 open: proposal v2 ("Claude outputs/P01-E2_D07_SHARED_EDITOR_
    CONTRACT_PROPOSAL_v2_2026-10-24.md") applies the six amendments: a sealed
    terminal no-effect claim state that fences stale owners, both fingerprints
    bound explicitly, lost acknowledgements as unknown with read-back, the
    seal-then-receipt order with contradictions held, authority and protected-
    protocol boundaries kept with a default-off opt-in, and the hook saving
    recovery state before releasing the UI. Care writes the shared symbols, P01-E2
    the seal, binding and alias; the G3 coordinator serializes them.
  Wording: _apply_user_mutation states the required key; seed_data no longer
    promises a reset the route performs.
  New regressions: D02 a default-configuration change before settlement, for a
    scheduled override and a default-policy assignment; D06 a reset around a
    preallocated-id insert removes nothing; AE-5b / AC-9 / AC-11 refusal and
    controls.

Delta-2 dispositions (Codex review of e56053a, 24 Oct 2026; the pack is stored
  with the delta-3 records touch):
  R-487-D08 repaired: the key is required (428 before any effect); callers
    migrated: the suites that test domain behaviour send one fresh key per
    operation (backend/tests/idempotency_test_support.auto_keyed), the six live
    suites use the keyed requests wrapper, no frontend code calls the twenty
    canonical routes, the alias keeps its receipt identity.
  R-487-D02 repaired: historical fields from the plan, observations named.
  R-487-D06 repaired: proven-age membership, topology independent.
  R-487-D07 open: interim alias release kept; durable contract proposed for
    agreement (shared symbols named in the proposal).
  Follow-ups: the payout-backfill comment corrected; the suspend revoke cutoff is
    now the completion moment while the user is still suspended by the action;
    the pre-existing refresh-token field mismatch (revoked_at written, revoked
    read) is a separate task, not claimed fixed here.

Delta rework dispositions (Codex review of 945a5ca, 23 Oct 2026):
  Pack: reviews/codex_pr487_delta_rework_945a5ca_2026-10-23/ (byte-for-byte,
    51 / 51 checksums).
  R-487-D01 repaired: target-level authority on every path; read-only replays;
    bounded completions (suspend revoke, KYC pointer).
  R-487-D02 repaired: completion from the stored plan and the initiating actor.
  R-487-D03 repaired: every single-record write fenced on its proof.
  R-487-D04 repaired: lease compare-and-set on every transition; immutable plan.
  R-487-D05 repaired: complete sibling discovery; held when incomplete.
  R-487-D06 repaired: uncertain re-derivations held; generation-bounded reset.
  R-487-D07 repaired: the alias releases a refused intent as confirmed no-effect
    (admin-specific; no shared editor symbol changed).
  N-487-D01 applied: plans minimized and the stored data stated exactly.
  N-487-D02 applied: rewrap replay keeps next_after.
  Reproduction: the router-level D01, D02, D03 (5), D05 and D07 cases and both
    D06 reset cases fail on 945a5ca and pass here; the D07 lost-acknowledgement
    control passes on both; D04 is reproduced by Codex's probes and exercised here
    on the new runner.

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
  a new admin_action_keys collection (one key-ownership document per actor
  and key);
  alias claims carry an association and may be sealed_no_effect with reason
  and sealed_at; an editor receipt may be rejected with command_not_applied
  and its no_effect_proof (Care's contract);
  webhook-note rows carry presence / length instead of the note; a new
  admin_action_claims collection; proofs under _editor_command_proofs on the
  target records; audit_log is no longer cleared by the dev-only starter
  reset). Rollback: revert the commit.
Authority: build / review under the standing assignment and D-08 / D-08a;
  merge per the Founder's auto-merge instruction after Codex review and
  GitHub approval; auto-merge off until Codex reviews the head.
```

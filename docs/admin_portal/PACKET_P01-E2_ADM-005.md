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
  (evidence/P01-E2/P01-E2_BUILD_RECORD_2026-10-23.md); awaiting Codex review;
  auto-merge off. Not Founder acceptance, not ADM-005 completion, not APG-01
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
    effect. Eighteen canonical handlers; the eleven editor-command aliases
    call those handlers and carry the audit id on their receipts (#406 /
    P01-E plumbing).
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
  Actions: by hand in each of the eighteen canonical handlers, as P01-E did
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
  AE-2  every fail-closed read: a 2xx answer has exactly one access row (route
        template, ids ≤ 64 chars, query keys only); a refusal has none; twenty
        named routes answer 200 for a super-admin with a proven session; the
        Assist reads get no second row.
  AE-3  with a store that does not acknowledge, every fail-closed read is
        refused (503 audit_unavailable) and nothing is disclosed; the health
        indication shows the losses.
  AE-4  the three routine reads answer 200 with the store down and the loss is
        counted; on a working store they leave a fail-open access row.
  AE-5  every fail-closed action: with the store down the intent is refused
        before any write (the target row is unchanged, 503); with the store up
        an intent row precedes the write and the outcome row shares its
        action_id; the receipt carries audit_action_id / audit_outcome.
  AE-6  an editor alias of a wired action carries the same audit id on its
        receipt and a retry under the same request id repeats no effect.
  AE-7  the note bodies (support notes, webhook-event note) never reach an
        audit row; the facility edit records changed fields only.
  AD-19 (P01-E) the classification is disjoint and names only mounted
        routes; AD-27 the alerts read is fail-closed (was unresolved).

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

Data change: none (new rows `admin.read.access`, `<action>.intent`; new
  action names admin.billing.resync, admin.retention.recovery.rewrap,
  admin.seed; webhook-note rows carry presence / length instead of the
  note). Rollback: revert the commit.
Authority: build / review under the standing assignment and D-08 / D-08a;
  merge per the Founder's auto-merge instruction after Codex review and
  GitHub approval; auto-merge off until Codex reviews the head.
```

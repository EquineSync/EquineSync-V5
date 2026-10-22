# APG-01 permission matrix: the 77 approved routes reconciled into D-02 / D-04 / D-05

Records step, 22 October 2026. Entry requirement of **P01-E2** (ADM-005 part 2) and the design input of **P01-H** (runtime enforcement of the matrix). Builder: Claude Code. Reviewer: Codex. Records only: no route, gate or test changes here. Recording this matrix is not enforcement, not a new Founder decision, not packet acceptance, not ADM-005 or ADM-006 completion and not APG-01 closure.

The matrix is `APG-01_PERMISSION_MATRIX_D02_D05.csv` (**136 rows**, plain LF, no BOM). It supersedes the `proposed_target_allowed` column of `APG-00_ROUTE_ROLE_ACTION_MATRIX.csv` as the target role policy; that file stays as the APG-00 baseline and the source of the `current_allowed` facts. Every row of the APG-00 matrix (100) is carried, plus the routes the Founder's D-08a table names that the APG-00 matrix lacked (the 22 admin editor commands, receipts and sources, the recovery inventory and rewrap, the operation receipt read), plus every other route on the P01-E audit inventory or the D-03 step-up inventory (the operation reconcile, the two P01-E editor aliases, the three notification entry points), plus the five outside-router follow-ups as excluded rows. All 77 D-08a rows are present; the generator checked that the matrix covers the whole `core/audit_policy.ALL_CLASSIFIED` set and the whole `core/privileged_session` step-up inventory.

## Inputs (all at `main` `4ff7e47`)

| Input | Where | What it supplies |
|---|---|---|
| D-02 (roles, with limits), D-04 (money limits, Founder-only initial policy), D-05 (critical actions, procedure design) | `APG_DECISION_LOG.md`; `decisions/founder_decisions_2026-10-18/FOUNDER_DECISIONS_APPROVED.md` | the policy the target column must satisfy |
| D-08a table | `decisions/founder_decisions_2026-10-18/audit_route_classifications_approved.csv` (77 rows) | the approved audit class and the `permission_gate_notes_for_matrix_reconciliation` note, quoted verbatim in `permission_note_source` |
| Outside-router follow-ups | `decisions/founder_decisions_2026-10-18/outside_p01e_followups.csv` (5 rows); D-08b | their authority boundary, quoted; owning packets P01-E3 … E6 |
| APG-00 route matrix | `APG-00_ROUTE_ROLE_ACTION_MATRIX.csv` (100 rows) | `current_allowed` (the gate as built, verified at `fcf03c3`) and the APG-00 proposed target, kept in `apg00_proposed_target` so every departure is visible |
| Section map | `backend/routes/admin_portal/_helpers.py` `SECTION_CAPABILITIES` | the read policy D-02 keeps and makes server-enforced |
| D-03 step-up inventory | `backend/core/privileged_session.py` (41 routes + 2 apply-only; P01-D, merged `314842e`) | `d03_step_up`, read from the code |
| P01-E audit inventory | `backend/core/audit_policy.py` | `d08_audit_class` for the routes P01-E already classified |
| Editor authorisation | `backend/core/recovery_admin_editors.py` `authorize` | the adapter role sets and live-role recheck behind the editor commands, receipts and sources |

## Columns

`method`, `path`, `surface`, `source`; `current_allowed` (as built); `apg00_proposed_target`; `d02_authority_class`; `d02_target_allowed` (the target role set: SA super_admin, PA platform_admin, SUP support_admin, BA billing_admin, AUD read_only_auditor); `d04_execution_limit`; `d05_named_procedure`; `d03_step_up`; `d08_audit_class`; `permission_note_source` (the table's note, verbatim); `reconciliation` (how the note and the decisions yield the target, naming any APG-00 proposal superseded); `p01h_change_from_current` (the gate change P01-H must make, computed from `current_allowed` against the target); `owning_packet`.

## Reconciliation rules (applied in this order)

1. **Section reads** keep the section map and make it server-enforced on every endpoint (D-02; closes F-06-2). The APG-00 target already expressed the map, so those targets are kept. The billing-admin exception D-02 names is written in: BA reads its own `admin.billing.*` audit rows (F-06-9).
2. **Legacy `/api/admin/*` routes lose the barn-role double gate** (D-02; F-06-3): the platform role set alone decides, and a platform role never becomes customer membership, ownership or consent.
3. **Money actions** (refund, credit, void ×5, the operation reconcile): eligible roles SA and BA (D-02); BA's execution limit is zero until a recorded delegation (D-04), so the effective executor is the Founder's SA; PA removed. D-04's reason, exact transaction, step-up, operation id and reconciliation requirements are already the P01-E operation contract.
4. **Critical / destructive operations are super-admin-only under D-05**: access changes (approve, reject, reactivate, suspend, reenable, disable, grant-facility-access, and the review-queue approve / reject which are the same change on a second path, F-06-10), the dunning tick (a money-and-messaging batch), tenant reset and seed (non-production only), retention apply, legal-hold lift (plus hold-specific release authority), the recovery rewrap. D-02's sentence "all critical / destructive operations are super-admin-only" replaces the APG-00 proposal's "SA + PA where noted"; every such departure names it in `reconciliation`.
5. **Financial-policy changes** (the three fee-tier / platform-fee PUTs, the KYC override) follow the table's note: super-admin only with D-03 step-up and a D-05 procedure; APG-00's SA BA is superseded. Payouts backfill is "initially Founder only" per its note; a D-04 delegation may later name BA.
6. **Named capabilities without a narrowing note** keep the APG-00 target: KYC review SA BA; resync and the webhook note SA PA BA; support writes SA PA SUP; request-info SA PA SUP; facility profile edit SA PA; messaging batches as proposed (email-pass SA PA BA, care reminders SA PA, KYC reminders SA BA).
7. **Editor aliases follow their canonical handler**: one action contract, the handler's gate and step-up. Where the adapter's role set is wider than the handler's target (the user-action editor allows SUP, the canonical approve / reject / reactivate / suspend are SA only), P01-H narrows the adapter or the handler refuses; the matrix records the target, not the adapter. Receipts and editor sources keep the adapter roles, the actor / request binding and the live-role and target checks; a receipt read is never permission to perform the action.
8. **Configuration reads** (the three D-08a routine reads) are named capabilities with no expansion of authority; AUD is added to the legacy billing reads as the billing section already allows (APG-00 target).
9. **Product routes and platform branches** (pulse today, subscriptions checkout, recurring-charges run, send-nudges, the minor-contact platform branch) are not admin-portal routes; the minor-contact platform branch keeps the APG-00 proposal (SA PA SUP, existence only, case reason) under ADM-041.
10. **Outside-router follow-ups** are rows so the inventory is complete, with the Founder's authority boundary quoted; D-02 platform roles do not substitute for the facility-manager or active-guardian gates; their targets are set by P01-E3 … E6.
11. D-03 step-up and D-08 audit apply independently of role (D-02); an audit class is not a permission (D-08a).

## What P01-H must change (56 rows, plus the audit-log detail row that follows its list; every other row keeps its roles, enforced server-side, or belongs to another packet)

| Change | Rows |
|---|---|
| Critical access changes and their aliases lose PA (and the review-queue approve / reject and the user-action aliases lose SUP): approve, reject, reactivate, suspend, reenable, disable, grant-facility-access | 14 |
| Money actions and the operation reconcile lose PA (SA BA; BA at zero under D-04) | 6 |
| Super-admin only (PA and BA removed): dunning tick, the three financial-policy PUTs, the KYC override, payouts backfill | 6 |
| KYC review and KYC reminders lose PA; care reminders loses BA and the dead `ops_admin` entry | 3 |
| The barn-role double gate removed on the legacy `/api/admin/*` routes (overview, subscriptions ×2, stuck events / emails, barns, grant-facility-access, email-pass) and the barn-role seed gate replaced | 9 |
| Section map enforced on portal reads: Users loses BA, Approvals loses SUP BA AUD, Facilities loses BA AUD, retention runs loses SUP BA, legal-holds read loses BA | 7 |
| AUD added to the legacy billing reads and the operation receipt (billing section) | 10 |
| BA reads its own `admin.billing.*` audit rows (list and detail) | 1 (+1) |

The tests APG-00 named as locking the wider behaviour (`test_admin_portal_admin4.py:96-110`, the batch-1 fixtures, `test_platform_role_isolation.py`) change deliberately in P01-H, never by bypass; `test_admin_portal_route_lock_guard.py` extends to every platform route (F-06-11).

## Findings for the owning packets

- **F-PM-1** (P01-E2): the three notification entry points R-465-M01 put on the D-03 step-up inventory (`POST /api/notifications/sms/proof-send`, `POST /api/notifications/drain`, the SMS editor alias) are platform-only sensitive actions outside the P01-E audit inventory, because the notifications router is not one of the five routers P01-E wires. P01-E2 should classify them (messaging, fail-closed action) or record why not.
- **F-PM-2** (P01-H): the user-action editor adapter authorises SUP while its approve / reject / reactivate / suspend aliases target SA only; P01-H must make the alias and the handler agree.
- **F-PM-3** (ADM-031 / P01-H): the BA zero limit under D-04 is a role eligibility plus an execution limit; the matrix records the eligibility (SA BA) and the limit (zero until delegation). Whether P01-H refuses BA outright or ADM-031 enforces the limit at execution is an implementation choice to be made in P01-H's packet, not here.

## Not resolved here

D-09 coverage hours; the guardian protective-create domain review (P01-E6); amounts and delegation under D-04 (ADM-031); which routes get a D-05 procedure first (the P01-H packet proposes the order).

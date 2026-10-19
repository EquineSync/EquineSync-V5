# EquineSync — approved Founder decisions

18 October 2026. Prepared from the decision log, entity map, capability policy and handlers at PR #420 head `8cb55cd4e5708449669a081ec59c133d6befb643`, based on main `d93b6448bfac8cf84a5bf74ae2d78936a88944ed`.

**Founder-approved in this conversation on 18 October 2026.** Exact approval: “Founder decisions approved. Redraft as approved to share with Claude”. This record restates the preceding recommendations as approved; it is ready for Claude to enter through the repository records process. This artifact does not claim that the repository decision log has already been updated.

The Founder separately confirmed “Founder only at this time” for support. D-09 staffing is approved; coverage days/hours/time zone and response commitments remain outstanding. D-03, D-06 and D-08 remain accepted as already recorded; their superseded proposals are historical. The D-08 route-classification addendum below is additional implementation policy. The cited source snapshot is historical evidence, not a claim about the current deployed product.

## Approved decisions for Claude to record

The Founder has approved the following decisions within their stated scope and limitations. These decisions set implementation policy; they do not authorize a production backfill, customer-data change, payment, deployment, packet acceptance or gate closure.

### D-01 — Customer-account identity: APPROVED WITH AMENDMENTS

Use the existing billing-workspace `account_id` as the canonical customer-account key. Count people, accounts, facilities, subscriptions and income recipients separately. A free workspace is an account, not a paying account. Subscription MRR, platform-fee revenue, customer payment volume and payouts are different measures.

Keep provider/trainer income identities as the verified owner kind and owner ID. Provider and trainer activity belonging to the same individual can share that individual's income identity; a practice and its members are separate. Connect IDs are payment-provider references, not canonical customers. Link an income identity to a billing workspace only through an explicit, auditable mapping proving the same commercial account. Never merge distinct accounts solely because they share an email, operator, purchaser, membership or provider reference.

Count each resolved account once within the named metric. Until the income-to-workspace mapping is complete, report workspace and income-recipient counts separately, with unmapped/conflicting coverage. Do not add those counts or publish a combined unique-customer headline. An onboarded Connect account alone is not proof of a paying customer. Update the entity map and independent fixtures before using customer-labelled totals. This decision does not merge stored accounts or change billing.

### D-01b — Multiple facilities: APPROVED DEFERRAL OF ORGANISATION GROUPING

Do not build a parent-organisation account or consolidated billing/reporting across facilities in this initial release. Each existing billing workspace remains a separate customer account. Preserve current multi-barn memberships, active-barn switching and separate private workspaces. Revisit organisation grouping when an actual customer needs it, as a separately scoped identity, billing, permissions and migration packet. Do not describe all multi-barn use as unsupported.

### D-01c — Population: APPROVED WITH AMENDMENTS; FIELD AND BACKFILL PLANNING

Use explicit classifications: `customer`, `internal_staff`, `founder`, `uat`, `demo`, `synthetic`, and `unknown`. Apply them to people and to the workspace/practice entities counted in metrics. Classify people and their businesses independently: a Founder or staff login must not automatically exclude a genuine external customer's barn it administers.

Missing, conflicting or unverified legacy classifications are `unknown`, not `customer`. A documented trusted customer-provisioning path may assign `customer`; the client must not select its own classification. Seed/provenance markers can establish exclusions, but absence of a marker, an email pattern, a platform role or a live payment alone cannot establish genuine external-customer status. Founder/internal test businesses remain excluded; ambiguous business identity requires review.

Preserve immutable fixture provenance. Shared-environment synthetic records must never become eligible through a population override. Retain classification changes with actor, reason, evidence, before/after values, policy version and effective time.

Until the field and backfill are implemented, label derived metrics **“Provisional — derived exclusions; classification incomplete.”** Show included, excluded and unknown coverage. Verified subtotals are allowed if labelled; unresolved identity/population coverage cannot become a trusted complete customer total. Unknown money stays visible for reconciliation. Classification must not delete financial history or erase valid historical revenue when an account is later deleted. Missing live-mode evidence is unknown, not live.

Authorize development of the field, derived rules and backfill plan. Production apply remains separately authorized under SR-04/SR-05, from approved deployed code, with a reviewed dry-run diff, exact scope, reconciliation/rollback plan and an audit row per changed record. Assign the near-term derived/coverage work to ADM-008/P01-F and the field/history/migration work to a named APG-06 packet; do not leave the work unowned between gates.

### D-02 — Roles: APPROVED WITH EXPLICIT LIMITS

Enforce the section/action capability map server-side on every privileged endpoint, including endpoints outside `/admin/portal`. The same map should drive the UI. Remove the barn-role double gate on platform operations; do not turn a platform role into ordinary customer membership, ownership or consent.

Retain the five platform roles and the existing section-read policy, including the auditor's approved read access and billing-admin's billing/subscription/report reads and own billing audit rows. Platform-admin, support-admin and auditor cannot refund, credit or void. Super-admin and billing-admin are the eligible financial roles, but D-04 keeps billing-admin's effective execution limit at zero during Founder-only operation.

All critical/destructive operations are super-admin-only, subject to D-05. This explicitly replaces the proposal's ambiguous “SA+PA where noted.” Super-admin never overrides owner consent, privacy boundaries, removed-custodian restrictions, retention holds, provider eligibility requirements or production prohibitions. Apply accepted D-03 MFA/step-up and D-08 audit requirements independently of role permission. Preserve audited bootstrap role assignment; this decision provisions no employees and creates no `ops_admin` role.

### D-04 — Money limits: APPROVED FOUNDER-ONLY INITIAL POLICY

Only the named Founder super-admin may execute financial writes initially. Every other role, including billing-admin, has a **zero execution limit** until a recorded delegation defines actions, transaction and cumulative limits, currency and account scope. This restriction concerns platform operations, not customers' existing authorized business workflows.

Refunds cannot exceed the specific original payment's verified remaining refundable value. Reconcile pending/uncertain refunds and other remedies before another attempt; do not spend the same available balance twice. Follow the original payment method and provider/merchant authority. A role is not authority to use another business's funds. Store-managed purchases retain their existing store-only refund rules.

A void applies only to an eligible unpaid obligation and cannot erase a settled payment. Corrective credits are noncash adjustments, bounded by the documented remaining billing/service error after prior remedies. Do not invent a general goodwill allowance: any discretionary goodwill credit needs the Founder's exact amount, currency and reason for that case. A credit is not a recorded payment or provider payout.

Require a stated reason, exact account/transaction, current-session step-up, persisted audit intent, stable operation ID and truthful outcome/reconciliation. Unknown financial state blocks the action. Implement the monetary controls in ADM-031/APG-05 and coordinate the earlier role denial changes with P01-H; recording this decision is not proof current routes enforce it.

### D-05 — Critical actions: APPROVED PROCEDURE DESIGN; NO BLANKET EXECUTION

Authorize building named critical-action procedures. Each must bind the authenticated Founder, environment, target IDs, reason/authority, previewed effects and explicit human confirmation to one action ID. Recheck prerequisites immediately before acting; require D-03 step-up, D-08 persisted intent/outcome, before/after evidence and safe handling of uncertain results. AI can prepare and review, but is not a second human approver. A required independent authorization cannot be replaced by an AI review.

New critical portal actions remain blocked until their procedure and tests are reviewed and accepted. Apply agreed restrictions to existing routes through named implementation work, rather than claiming a decision changes current behavior.

| Action | Required boundary |
|---|---|
| Tenant reset / seed | Keep prohibited in production. The current reset deletes across the database; allow only an explicitly verified disposable development dataset, with collection/count preview. Do not present it as a tenant-scoped customer reset. |
| Retention apply | Bind to the approved retention policy and exact eligible record set; recheck active holds and scope before deletion; retain execution evidence. |
| Legal-hold lift | Require recorded, hold-specific release authority from the party authorized to release that hold. A super-admin role or AI recommendation is insufficient. Preview resulting deletion eligibility. |
| Dunning tick | Treat as a money-and-messaging batch: preview targets, amounts, currencies and communications; preserve per-operation identity, eligibility and reconciliation. No generic approval for unrestricted bulk execution. |
| Grant facility access | Verify the customer's request/consent and exact facility/account entitlement, capabilities and expiry. It does not restore horse-ledger grants or confer payment/ownership rights. |
| Other critical changes | Access restoration, financial-policy or KYC overrides and recovery-key rewrap each need an explicit procedure; never override payment-provider eligibility or cryptographic recovery prerequisites. |

### D-09 — Support: PARTIALLY RESOLVED; STAFFING APPROVED, HOURS OPEN

Record **Founder-only support; no backup is currently named**. Preserve `/support` as the system of record and the existing approved fallback for someone who cannot sign in.

Coverage days/hours/time zone and response commitments remain unconfirmed. Do not publish a new 24/7 or guaranteed response promise. Keep D-09 **partially resolved**, with staffing known and coverage outstanding; do not mark ADM-021 or staffed alert escalation complete on this basis.

Reconcile the existing pilot runbook's “within one hour during the pilot day / same evening otherwise” wording once actual coverage is supplied. Do not silently weaken or replace that existing commitment. If the Founder chooses best-effort support instead, record that as an explicit amendment and update the customer-facing/runbook wording consistently.

### D-14 — Grant restoration: APPROVED ASSIGNMENT TO P03-GRANT

Create the dedicated APG-03 backlog item and **P03-GRANT** packet, using ADM-016 action controls. Keep ADM-017 focused on verification, invitations and session recovery.

Require current-owner consent to the exact grantee, grant category, scope and expiry, and revalidate current ownership and eligibility. Preserve the revoked/expired grant and its history; prefer a new linked grant rather than rewriting the revocation. Do not resurrect expired lessee entitlement or removed-custodian access. General ledger grants and lessee grants have different barn/membership rules and must retain them. Support can diagnose and prepare; execution remains Founder-only initially after implementation and acceptance. The current first support scenario stays read-only until this packet is ready.

## D-08 classification addendum — APPROVED AUDIT CLASSES FOR 77 ROUTES

The **audit classes** in the companion 77-row route table are Founder-approved as a D-08 implementation addendum, without reopening the accepted D-08 policy. The table separates audit class from role/critical-action permission; permission recommendations must also be reconciled into the D-02/D-05 matrix before implementation.

| Approved class | Count | Meaning |
|---|---:|---|
| Routine read | 3 | The static fee schedule, default barn-fee configuration, and retention policy may answer during audit-write failure, with the existing degraded-state indication and failure tracking. No customer-specific assignments or records are included. |
| Fail-closed read | 45 | Persist a sanitized access audit before disclosing customer, financial, support, security or operational receipt data. The aggregate CSV export is deliberately included under a stricter export rule; it is not misdescribed as containing customer rows. |
| Fail-closed action | 29 | Persist intent before a mutation, link its outcome by stable action identity, preserve safe before/after evidence and reconcile uncertainty. Aliases use the same action contract; a retry must not repeat an effect. |

These are **additional classifications for the 77 unresolved entries**; they do not replace the already classified P01-E routes. The three newly approved routine paths are:

- `GET /api/admin/billing/fee-tiers`
- `GET /api/admin/billing/barn-platform-fee`
- `GET /api/admin/retention/policy`

Receipt GETs may reconcile stored acknowledgements or audit metadata; preserve those narrow semantics and never replay the domain effect. Production bans and customer/guardian consent checks still apply. Audit-failure policy never grants permission.

Assign the implementation and failure-path evidence to a named P01-E follow-up under ADM-005. Require exact route-inventory coverage, persisted-audit readback tests, disclosure/action refusal tests, normal-path tests, alias consistency and no-effect-replay tests. Classification acceptance alone does not complete ADM-005.

The source also names **five routes outside the wired P01-E routers**. Give them explicit owning packets and tests; the companion appendix describes them. In particular, current minor-contact writes require active-guardian authority and visibility-policy changes require facility-manager context. Do not turn them into super-admin overrides merely because an older inventory called them platform-related.

One correction to the status summary: not every unresolved route currently attempts a successful-read audit write. Failure counts capture failed attempts, not all unaudited activity. Do not claim all 77 already have complete loss detection.

## Recording and sequencing

Record the decisions approved above, citing the Founder's exact approval message and this approved record. Preserve old proposal text as superseded history; do not re-open D-03/D-06/D-08. Keep D-09 partially resolved with missing hours explicit. Update affected packets/backlog dependencies and return the records PR for Codex review. Retain the normal exact-head review and merge process; keep auto-merge off until Codex reviews the records head.

Preserve the accepted P01-E → P01-F → P01-D build order unless the Founder changes it. Give the audit-classification follow-up and P01-H explicit positions/dependencies, without silently inserting broad scope into #420's approved head. No pack or gate is complete merely because its policy questions were answered.

## Basis and references

- Repository snapshot: `docs/admin_portal/APG_DECISION_LOG.md`, `APG-00_ENTITY_MAP.md`, `APG-00_ROLES_SCOPES_ACTIONS.md`, `PACKET_P01-E_ADM-005.md`, `backend/core/audit_policy.py`, `docs/PILOT_SUPPORT_RUNBOOK.md`, and the handlers cited in the companion route table, all at `8cb55cd…`.
- Server-side least privilege and authorization on every request: [OWASP Authorization Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html).
- Confirmation bound to significant transaction details and enforced transaction flow: [OWASP Transaction Authorization Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Transaction_Authorization_Cheat_Sheet.html).
- Refund totals cannot exceed the original charge; refunds ordinarily return through the original payment method; Connect charge types determine which balance bears the refund: [Stripe refund documentation](https://docs.stripe.com/refunds). These provider mechanics do not establish a customer's refund entitlement or permission to use a merchant's funds.

## Approval provenance

The exact Founder message above approves the preceding recommendation artifact by reference; the detailed policy wording here is a restatement, not a fabricated verbatim Founder quote. The source files are preserved unchanged. Their SHA-256 digests and the scope of this conversion are in `APPROVAL_RECORD.json`. Companion files: `audit_route_classifications_approved.csv` / `.md` and `outside_p01e_followups.csv` / `.md`.

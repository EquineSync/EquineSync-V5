# Build packet P01-E5: trainer purchase reconciliation audit (ADM-005 outside-router follow-up)

```text
Gate: APG-01 (ADM-005's gate) / review checklists RV-02, RV-B, RV-D, RV-H, RV-04, RV-05
Task: ADM-005 outside-router follow-up — one of the five routes outside the P01-E
  routers (trainer billing domain). Tracked on ADM-005's row; no new backlog row.
Owner: Claude Code builds; Codex reviews. Accountable: Founder.
Authority: Founder decision of 19 Oct 2026 (`decisions/founder_decision_D-08b_2026-10-19.md`): the
  route-to-packet mapping for the five outside-router routes, with D-08b for the
  guardian domain; D-08 / D-08a audit policy; D-02 / D-03 / D-04 / D-05 as
  recorded in APG_DECISION_LOG.md. Implementation authority only.
Status: NOT STARTED (defined 19 Oct 2026). Packet ids identify scope, not an
  execution order; this packet is scheduled through its prerequisites below
  and does not reprioritise or widen P01-F, P01-D, P01-E2 or P01-H.

Route(s): POST /api/admin/billing/trainer-package-purchases/{purchase_id}/resync
  Include the canonical route and any editor, retry / recovery or shared-service
  entry point that can execute the same action (the inventory at build time
  names them); the same authority and effect boundaries are tested across all
  of them. A manual operator's permissions are never applied automatically to a
  scheduler or to another customer's workflow.

Scope and authority (Founder's words, 19 Oct 2026):
  Audit the exact provider read and local entitlement reconciliation. Confirm
  persisted intent before the protected action; pin the purchase/provider
  binding, handle unknown outcomes and prevent duplicate entitlement grants.
  Founder-only initial administrative repair under D-02/D-04, with D-03/D-08
  controls. Do not create a new charge, refund or payout, bypass settlement
  rules or imply general money-movement authority.

Prerequisites (explicit; the packet starts only when they hold):
  - D-03 step-up implemented (P01-D).
  - D-02 / D-04 runtime enforcement (P01-H) — Founder-only repair.
  - The money-operation contract of P01-E (operation_id, pinned binding,
    evidence verdicts) reused, not re-invented.

Acceptance evidence (minimum):
  - intent before the provider read; the purchase / provider binding pinned and
    a changed binding refused; unknown provider outcome → uncertain, reconciled
    from the provider's record; a second resync never grants a second
    entitlement; no charge, refund or payout path reachable; synthetic provider
    only in tests.

Not implied: completion of ADM-005 or of this route's audit by the existence of
  this packet; any new role permission; live execution of the action; packet
  acceptance (Founder), gate closure, staging or production action.
```

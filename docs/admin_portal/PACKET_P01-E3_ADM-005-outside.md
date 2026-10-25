# Build packet P01-E3: provider invoice automation audit (ADM-005 outside-router follow-up)

```text
Gate: APG-01 (ADM-005's gate) / review checklists RV-02, RV-B, RV-D, RV-H, RV-04, RV-05
Task: ADM-005 outside-router follow-up — one of the five routes outside the P01-E
  routers (provider invoicing domain). Tracked on ADM-005's row; no new backlog row.
Owner: Claude Code builds; Codex reviews. Accountable: Founder.
Authority: Founder decision of 19 Oct 2026 (`decisions/founder_decision_D-08b_2026-10-19.md`): the
  route-to-packet mapping for the five outside-router routes, with D-08b for the
  guardian domain; D-08 / D-08a audit policy; D-02 / D-03 / D-04 / D-05 as
  recorded in APG_DECISION_LOG.md. Implementation authority only.
Status: NOT STARTED (defined 19 Oct 2026). Packet ids identify scope, not an
  execution order; this packet is scheduled through its prerequisites below
  and does not reprioritise or widen P01-F, P01-D, P01-E2 or P01-H.

Route(s): POST /api/admin/provider-invoices/run
  Include the canonical route and any editor, retry / recovery or shared-service
  entry point that can execute the same action (the inventory at build time
  names them); the same authority and effect boundaries are tested across all
  of them. A manual operator's permissions are never applied automatically to a
  scheduler or to another customer's workflow.

Scope and authority (Founder's words, 19 Oct 2026):
  Fail-closed audit for invoice materialization and messaging. Before execution,
  bind the permitted run/targets to persisted intent; keep per-effect identity,
  truthful outcomes and safe retry/reconciliation. Preserve minor restrictions
  and apply the approved D-02/D-04/D-05 platform boundaries: Founder-only initial
  execution, required step-up and named batch procedure. No blanket batch or
  live-send authorization.

Prerequisites (explicit; the packet starts only when they hold):
  - D-03 step-up implemented (P01-D) — a batch run needs current-session step-up.
  - D-02 / D-04 / D-05 runtime enforcement (P01-H) — Founder-only execution and the
    named batch procedure (D-05 dunning-tick row applies by analogy: preview of
    targets, amounts, currencies and communications; per-operation identity).
  - The D-08a matrix reconciliation reviewed before P01-E2 (shared entry rule).

Acceptance evidence (minimum):
  - intent persisted before any materialisation or message; per-effect identity;
    lost reply → uncertain receipt and reconciliation, never a repeated send;
    minor-contact restrictions honoured on every message; the scheduler hook in
    routes/service_provider_payments.py tested under the same boundaries; no
    live provider or mail call in tests.

Not implied: completion of ADM-005 or of this route's audit by the existence of
  this packet; any new role permission; live execution of the action; packet
  acceptance (Founder), gate closure, staging or production action.
```

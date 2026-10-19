# Build packet P01-E4: facility visibility policy audit (ADM-005 outside-router follow-up)

```text
Gate: APG-01 (ADM-005's gate) / review checklists RV-02, RV-B, RV-D, RV-H, RV-04, RV-05
Task: ADM-005 outside-router follow-up — one of the five routes outside the P01-E
  routers (Pulse / facility context domain). Tracked on ADM-005's row; no new backlog row.
Owner: Claude Code builds; Codex reviews. Accountable: Founder.
Authority: Founder decision of 19 Oct 2026 (`decisions/founder_decision_D-08b_2026-10-19.md`): the
  route-to-packet mapping for the five outside-router routes, with D-08b for the
  guardian domain; D-08 / D-08a audit policy; D-02 / D-03 / D-04 / D-05 as
  recorded in APG_DECISION_LOG.md. Implementation authority only.
Status: NOT STARTED (defined 19 Oct 2026). Packet ids identify scope, not an
  execution order; this packet is scheduled through its prerequisites below
  and does not reprioritise or widen P01-F, P01-D, P01-E2 or P01-H.

Route(s): PUT /api/pulse/visibility-policy
  Include the canonical route and any editor, retry / recovery or shared-service
  entry point that can execute the same action (the inventory at build time
  names them); the same authority and effect boundaries are tested across all
  of them. A manual operator's permissions are never applied automatically to a
  scheduler or to another customer's workflow.

Scope and authority (Founder's words, 19 Oct 2026):
  Persist sanitized intent before the tenant-policy change and retain
  before/after evidence with safe concurrency/recovery. Preserve active
  facility-manager membership, facility context and disabled-facility checks. A
  platform role is not a substitute for this customer-domain authority.

Prerequisites (explicit; the packet starts only when they hold):
  - P01-E core (merged as d77dac9) — required_action / operation identity.
  - No dependency on P01-E2 or P01-H: this is a customer-domain gate, not a
    platform-role action; it can be scheduled after P01-F / P01-D at the
    Founder's direction.

Acceptance evidence (minimum):
  - sanitized intent before the write (no policy body in the audit row beyond
    opaque references); before / after evidence; a lost acknowledgement is
    uncertain and reconciled; concurrent writes do not interleave; the active
    facility-manager, facility-context and disabled-facility checks are pinned
    and a platform role alone, without the required facility-manager
    authority, is refused (a valid facility manager who also holds a platform
    role is not denied for holding it).

Not implied: completion of ADM-005 or of this route's audit by the existence of
  this packet; any new role permission; live execution of the action; packet
  acceptance (Founder), gate closure, staging or production action.
```

# Build packet P01-E6: guardian restriction durability (ADM-005 outside-router follow-up)

```text
Gate: APG-01 (ADM-005's gate) / review checklists RV-02, RV-B, RV-D, RV-H, RV-04, RV-05
Task: ADM-005 outside-router follow-up — one of the five routes outside the P01-E
  routers (guardian / minor contact domain). Tracked on ADM-005's row; no new backlog row.
Owner: Claude Code builds; Codex reviews. Accountable: Founder.
Authority: Founder decision of 19 Oct 2026 (`decisions/founder_decision_D-08b_2026-10-19.md`): the
  route-to-packet mapping for the five outside-router routes, with D-08b for the
  guardian domain; D-08 / D-08a audit policy; D-02 / D-03 / D-04 / D-05 as
  recorded in APG_DECISION_LOG.md. Implementation authority only.
Status: NOT STARTED (defined 19 Oct 2026). Packet ids identify scope, not an
  execution order; this packet is scheduled through its prerequisites below
  and does not reprioritise or widen P01-F, P01-D, P01-E2 or P01-H.

Route(s): POST /api/minor-contact-restrictions and POST /api/minor-contact-restrictions/{restriction_id}/withdraw
  Include the canonical route and any editor, retry / recovery or shared-service
  entry point that can execute the same action (the inventory at build time
  names them); the same authority and effect boundaries are tested across all
  of them. A manual operator's permissions are never applied automatically to a
  scheduler or to another customer's workflow.

Scope and authority (Founder's words, 19 Oct 2026):
  Implement D-08b's separate creation and withdrawal contracts, their private
  audit records, safe recovery and effective communication enforcement. Current
  active-guardian authority only; no platform/barn-admin override.
  D-08b (same record): creation = restriction + minimal private audit
  intent/outbox in one confirmed durable atomic commit, effective on the covered
  paths without waiting for central audit delivery, delivery durably pending and
  retried by stable event identity; withdrawal = stricter: central sanitized
  intent confirmed before relaxing anything; failure / uncertainty rules; privacy
  rules (no reason, content, names or secrets in audit, alerts or analytics).

Prerequisites (explicit; the packet starts only when they hold):
  - P01-E core (merged as d77dac9) — operation identity and audit primitives.
  - A demonstrated durable atomic commit on the supported deployment topology
    (document-embedded event or a correctly configured transaction; CI's
    transactional Mongo replica set is the reference environment).
  - No platform-role dependency: active-guardian authority only.

Acceptance evidence (minimum):
  - the protected communication path, not only persistence; central audit
    outage and recovery; failure before the atomic commit; uncertain / lost
    acknowledgement incl. delayed visibility; process restart; duplicate and
    concurrent creates; revoked guardian authority; create / withdraw races;
    replay after withdrawal; central-intent failure before withdrawal; uncertain
    withdrawal. Proven: no silent loss of a pending audit event, no duplicate
    effect, no stale reactivation, no reason leakage; an unavailable restriction
    lookup is never read as 'unrestricted'; existing authorization boundaries
    preserved, never broadened to make a test pass.

Not implied: completion of ADM-005 or of this route's audit by the existence of
  this packet; any new role permission; live execution of the action; packet
  acceptance (Founder), gate closure, staging or production action.
```

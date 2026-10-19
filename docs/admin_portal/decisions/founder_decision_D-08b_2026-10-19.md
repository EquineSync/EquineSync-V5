# Founder decision record — D-08b and the four outside-router packets (19 October 2026)

Received verbatim from the Founder in the builder session on 19 October 2026 and stored unchanged as the controlling record for decision log row **D-08b** and the packet mapping P01-E3 … P01-E6. It supersedes, by a new dated record, the "open domain review" statement for the guardian protective-create failure policy in `founder_decisions_2026-10-18/outside_p01e_followups.md`, which is preserved unchanged as history. Naming-collision check at recording time: `D-08b` and `P01-E3` … `P01-E6` were unused in `docs/admin_portal/` at `f2e898f`.

---

# EquineSync —  Founder response: guardian policy and five outside-router routes

Prepared 19 October 2026. **founder  accepted decision.** Source checked against main `f2e898ffd6ba99a8ef45273b8f9bcc2cf5a8e6a0`, the verified #457 merge. `D-08b` and `P01-E3` through `P01-E6` were unused in the admin records at that snapshot. Recheck for a naming collision when recording.


I approve the following guardian-domain failure policy as **D-08b**, and the four scoped packets below for the five outside-router routes. This extends the recorded implementation decisions; it does not change the 77 approved D-08a audit classes or grant any new role permission.

### D-08b — Protective creation, uncertainty and withdrawal

**Authority.** Only a currently authorized active guardian of the target student may create or withdraw a restriction. Revalidate that authority and the exact student, barn, scope and target at the mutation boundary. Founder, platform-admin and barn-admin roles provide no override. Preserve the existing scope of the guardian feature and its communication rules; do not claim protection over unsupported or off-platform channels.

**Creation.** Persist the active restriction and a minimal private audit intent/outbox record together in one confirmed durable atomic commit. An embedded event in the same document or a correctly configured database transaction may satisfy this; two unrelated writes or an in-memory queue do not. The implementation must demonstrate durability and atomicity on the supported deployment topology.

Once that commit is confirmed, the restriction takes effect on the covered communication paths without waiting for delivery to the central audit store. A central audit outage may leave delivery pending; it must not discard, deactivate or roll back the restriction. Keep the event durably pending, retry delivery safely by stable event identity, and expose delivery backlog/failures to the Founder without exposing the safeguarding details. Delivery retries must not repeat the domain mutation.

**Failure and uncertainty.** If the atomic write is confirmed not committed, do not report successful creation or alter an existing restriction. If an acknowledgement is lost or the outcome is otherwise uncertain, show that the request is unconfirmed, retain a stable operation ID and reconcile against authoritative state. Do not equate a timeout or one empty read with proof that no write occurred. A retry uses the same operation identity bound to the guardian, student and requested action; changing that payload under the same ID is refused. A stale create replay must not reactivate a restriction withdrawn afterward. The guardian's UI must reflect the confirmed current state, separately from audit-delivery status.

**Withdrawal is stricter.** Because it removes protection, confirm its required sanitized audit intent in the central audit store before starting the withdrawal. The creation-specific central-outage exception does not apply. If that prerequisite cannot be confirmed, do not begin relaxing the restriction. Link the state transition and outcome to the same action ID, and persist a durable outcome/outbox record with the transition. If a response or subsequent audit delivery fails after the transition may have occurred, reconcile before saying either “withdrawn” or “still active”; a later audit failure does not prove that withdrawal failed. Preserve history, and prevent a delayed withdrawal retry from affecting a later, separately created restriction.

**Privacy.** Audit/outbox records contain only the minimum opaque references and lifecycle metadata required for accountability and replay. Never copy the guardian's private reason, message content, full request, names or secrets into audit events, operational alerts or analytics. Keep reasons in their existing restricted domain storage. Responses from duplicate creation, retry, recovery or withdrawal must not disclose another guardian's private reason. General operational alerts should report delivery health/counts without guardian/student identifiers.

**Acceptance evidence.** P01-E6 must cover the actual protected communication path as well as persistence. Test central audit outage and recovery, failure before the atomic commit, uncertain/lost acknowledgement including delayed visibility, process restart, duplicate/concurrent creates, revoked guardian authority, create/withdraw races, replay after withdrawal, central-intent failure before withdrawal, and uncertain withdrawal. Prove no silent loss of the pending audit event, no duplicate effect, no stale reactivation and no reason leakage. An unavailable restriction lookup must not be treated as evidence that covered contact is unrestricted. Preserve existing authorization boundaries rather than broadening them to make a test pass.

### Four scoped packets covering all five routes

Keep guardian create and withdrawal in one packet with separate acceptance cases: they share authority, storage, lifecycle and replay handling. Packet IDs identify scope, not an implied execution order.

| Packet | Exact method and route | Scope and authority |
|---|---|---|
| **P01-E3 — Provider invoice automation audit** | `POST /api/admin/provider-invoices/run` | Fail-closed audit for invoice materialization and messaging. Before execution, bind the permitted run/targets to persisted intent; keep per-effect identity, truthful outcomes and safe retry/reconciliation. Preserve minor restrictions and apply the approved D-02/D-04/D-05 platform boundaries: Founder-only initial execution, required step-up and named batch procedure. No blanket batch or live-send authorization. |
| **P01-E4 — Facility visibility policy audit** | `PUT /api/pulse/visibility-policy` | Persist sanitized intent before the tenant-policy change and retain before/after evidence with safe concurrency/recovery. Preserve active facility-manager membership, facility context and disabled-facility checks. A platform role is not a substitute for this customer-domain authority. |
| **P01-E5 — Trainer purchase reconciliation audit** | `POST /api/admin/billing/trainer-package-purchases/{purchase_id}/resync` | Audit the exact provider read and local entitlement reconciliation. Confirm persisted intent before the protected action; pin the purchase/provider binding, handle unknown outcomes and prevent duplicate entitlement grants. Founder-only initial administrative repair under D-02/D-04, with D-03/D-08 controls. Do not create a new charge, refund or payout, bypass settlement rules or imply general money-movement authority. |
| **P01-E6 — Guardian restriction durability** | `POST /api/minor-contact-restrictions` **and** `POST /api/minor-contact-restrictions/{restriction_id}/withdraw` | Implement D-08b's separate creation and withdrawal contracts, their private audit records, safe recovery and effective communication enforcement. Current active-guardian authority only; no platform/barn-admin override. |

**Ownership and tracking.** The Founder is accountable for each packet, Claude Code is builder and Codex is reviewer. Track all four explicitly against ADM-005's outside-router follow-up list, identifying the affected provider-invoicing, Pulse, trainer-billing or guardian domain in each packet. Include canonical routes and any editor, retry/recovery or shared-service entry point capable of executing the same action; test the same authority/effect boundaries across them. Do not automatically apply a manual operator's permissions to a scheduler or another customer's workflow.

Create the packet files and make gate placement/dependencies explicit in the records. If new backlog rows are needed, use unused IDs and add each to its assigned gate register. Preserve the existing P01-F → P01-D → P01-E2 → P01-H order and the reviewed permission-matrix entry requirement before P01-E2. Schedule these separately scoped follow-ups through their documented prerequisites; naming them does not silently reprioritize or widen an already approved implementation packet.

Record D-08b and this route-to-packet mapping in a records PR for Codex review before implementation cites them. Keep the received 18 October decision pack unchanged; supersede the protective-create “open policy” statement through a new dated record, preserving its history. Do not mark these routes or ADM-005 complete merely because the decision and packet IDs have been recorded. Implementation, technical review, Founder packet acceptance and any deployment/live execution authority remain separate.

## Technical basis — explanatory notes outside the suggested message

The recommendation deliberately separates failure to store protection from failure to forward its audit evidence. MongoDB supports atomic changes within a document and transactions across documents; durability depends on the chosen read/write concern configuration. A success response alone is not a substitute for the packet's persistence and recovery evidence. [MongoDB transaction documentation](https://www.mongodb.com/docs/manual/core/transactions/).

Sanitizing audit events, restricting their access and testing logging failures follow OWASP's logging guidance. These references support the engineering design; they do not establish approval, current implementation or legal compliance. [OWASP Logging Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html).

Source anchors at the snapshot: `docs/admin_portal/decisions/founder_decisions_2026-10-18/outside_p01e_followups.md`; `backend/core/minor_contact_restrictions.py` create/withdraw/enforcement; `backend/routes/minor_contact_restrictions.py`; `backend/routes/service_provider_payments.py` manual automation run and shared scheduler hook; `backend/routes/pulse.py` visibility-policy write; `backend/routes/trainer_billing_packages.py` resync. This draft does not claim the above safeguards are already implemented.

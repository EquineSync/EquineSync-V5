# Pilot Evidence Privacy Protocol

Status: `IN FORCE` — written 11 September 2026 for the EquineSync closed production pilot (FD-2026-09-11-01). Owner: Founder / Rian Ray. Pinned by `backend/tests/test_gate7_pilot_evidence_privacy_protocol.py`; rubric item `pilot_evidence_privacy_protocol` in `backend/core/readiness_rubric.py`.

This protocol says who may see pilot evidence, what evidence may be captured, how it is redacted, where it lives, how long it is kept, and what stays switched off while the pilot runs. "Pilot evidence" means anything captured to prove that the platform works for real people: screenshots, screen recordings, exported rows, API responses, logs, support tickets, audit extracts, and the notes people write about them. The companion operator document is `docs/PILOT_SUPPORT_RUNBOOK.md`. The data inventory it relies on is `docs/SERVICE_PROVIDER_REGISTER.md`; the retention windows are in `docs/DATA_RETENTION_JOB.md`.

## Decisions this protocol front-loads

- Raw pilot evidence may be viewed only by the founder and the EquineSync platform roles that own the support ticket or evidence row that needs it (`super_admin`, `platform_admin`, `support_admin`). "Admin" here means an EquineSync employee; a client's Barn Admin never sees pilot evidence about another facility.
- Redacted Gate 7 evidence may be stored under `outputs/` in the repository; raw evidence never is. Raw evidence must not be bundled into implementation PRs.
- Credential files, environment files, provider keys, and runtime secrets must remain in ignored secret locations (the vault under FD-OPS-036, the deployment service's environment, or the ignored `.env` files) and never appear in evidence, tickets, PR descriptions, or chat.
- Do not use pilot evidence for marketing, sales demos, model training, provider expansion, public launch claims, or unrelated analytics. Its only purpose is to prove or disprove that a workflow works and to fix it when it does not.
- Support ticket descriptions and internal notes may contain sensitive free text. That text stays in `support_tickets`; audit metadata, PR descriptions, issue titles, and public-facing evidence must stay routing-only and redacted.
- Owner document evidence must prove owner-safe status projection without copying document contents.
- DocuSign sandbox proof does not authorize production envelope sending. Adobe Sign remains deferred.
- Pilot billing evidence shows amounts, states, and audit outcomes for live web Stripe subscriptions and invoices, never Stripe identifiers (FD-2026-09-11-01 with FD-2026-09-09-13, the latter superseded by FD-2026-09-11-03 for store billing). Store subscriptions run in sandbox on TestFlight and Google Play internal testing during the pilot (FD-2026-09-11-04); their evidence shows product, state, and amount, never store transaction identifiers. Live billing surfaces are enabled one at a time with the founder's proof; the evidence for each activation is the proof, not a screenshot of a customer.
- Evidence involving minors, guardians, riders, emergency contacts, household relationships, custody, safeguarding, or location patterns must use the minimum necessary proof.
- Do not include real horse medical details, owner-hidden barn notes, staff performance details, private schedules, or facility security patterns in shared evidence.
- AI evidence must show `official_records_written=false` for every draft job captured during the pilot.
- On any privacy incident: Preserve the minimum necessary evidence, redact before broad sharing, freeze the smallest unsafe workflow, and escalate to the founder the same day.

## Evidence Owner And Access

| Role | May capture | May view raw | May view redacted | May publish redacted to `outputs/` |
| --- | --- | --- | --- | --- |
| Founder / Rian Ray | yes | yes | yes | yes |
| `super_admin`, `platform_admin` | yes, for a named ticket or evidence row | yes, for that ticket or row | yes | through a reviewed PR |
| `support_admin` | yes, for a ticket they own | yes, for that ticket | yes | no |
| `billing_admin`, `read_only_auditor` | no | no | yes, read-only | no |
| Barn Admin, trainer, owner, provider, rider, guardian (pilot participants) | their own screenshots when reporting a problem | their own data only | no | no |
| Claude Code and Cowork sessions | redacted evidence only, produced by scripts that redact at capture | no | yes | through a reviewed PR |

Access to raw evidence follows the ticket: when the ticket is resolved, the operator's reason to hold the raw material ends and it is deleted from their working copy. Every assist read of an account, horse, or facility during evidence work is audited as `admin.assist.read.<scope>` with the reason (FD-2026-09-09-31); the reason is the ticket reference.

## Allowed Pilot Evidence

- Redacted screenshots and recordings of the workflow under test, with names, emails, phone numbers, addresses, horse registered names, and document contents masked at capture.
- HTTP status codes, timings, and sanitized response shapes (field names and types, not values) from the API.
- Console error text and server log lines with identifiers replaced by their hash or a placeholder.
- Counts, rates, and aggregates: users who logged in, tasks completed, invoices created, tickets by severity.
- Audit-log extracts limited to action, actor role, target kind, timestamp, and outcome.
- The feature usability report from the EquineSync Admin portal (`GET /admin/portal/assist/features`), which is aggregate by design.
- Test-account data created for the pilot and labelled as such.
- Participant feedback quoted with consent, with the participant's identity reduced to role and facility.

## Prohibited Pilot Evidence

- Passwords, refresh tokens, access tokens, API keys, webhook secrets, connection strings, private keys, or any string shaped like them.
- Full card numbers, bank details, tax identifiers, or Stripe customer, subscription, account, or checkout identifiers in the clear.
- Unredacted DocuSign or Adobe Sign envelope identifiers, signed document images, or envelope recipient lists.
- Raw support-ticket bodies and internal notes outside `support_tickets`.
- Minor/guardian private details: a minor's full name, birthdate, school, address, photograph, medical or behavioural notes, or the relationships in a household.
- Horse medical records, farrier and veterinary notes, medication schedules, and injury details tied to an identifiable horse or owner.
- Owner-hidden barn notes, staff performance notes, staff schedules, pay, and payroll rows.
- Facility security patterns: gate codes, alarm schedules, camera positions, key holders, who is on site when.
- Anything captured from production for a purpose other than the ticket or evidence row it was captured for.

## Required Redaction Rules

1. Redact at capture, not after. Evidence scripts and screenshot tooling mask before the file is written; if a capture cannot be masked at source, it is raw evidence and stays with the founder.
2. Identifiers become stable placeholders (`user-A`, `horse-3`, `barn-1`) or their first eight hash characters, never partial real values.
3. Free text is quoted only as much as the proof needs; whole ticket bodies, notes, and messages are never quoted.
4. Money appears as amounts and states (`paid`, `refunded`, `void`), never with the Stripe identifiers that would let someone look the payment up.
5. Dates keep day precision only where the proof needs sequence; otherwise use relative terms (`day 3 of the pilot`).
6. Screenshots of minors' or guardians' surfaces are taken on test accounts whenever the proof allows; when a real account is unavoidable, the capture shows the workflow control and nothing of the record.
7. Anything that fails the secret-shape scan in `backend/tests/test_gate7_pilot_evidence_privacy_protocol.py` or the audit metadata redaction rules is rejected before it is stored.
8. A second person (founder or `platform_admin`) reviews every evidence set before it moves from a working copy to `outputs/`.

## Storage Locations

| Evidence class | Where it lives | Who controls it |
| --- | --- | --- |
| Raw captures | the founder's encrypted machine folder, or the operator's working copy for the life of one ticket | founder; operator per ticket |
| Redacted evidence sets | `outputs/` in the repository, through a reviewed PR | founder and reviewers |
| Support ticket bodies and internal notes | the `support_tickets` collection in the production database | platform roles per the runbook |
| Audit entries | the `audit_logs` collection; the Audit Logs surface of the EquineSync Admin portal | platform roles, read-only auditor |
| Secrets | the vault (FD-OPS-036) and the deployment service's environment | founder |
| Pilot tracker and correspondence | the founder's own accounts (Cowork workspace) | founder |

Nothing in the raw class is uploaded to a shared drive, a chat channel, an issue tracker, or an AI session.

The public shell loads no script from a third-party host. The Emergent builder's preview logger, which wrapped
every request and captured response bodies for a preview panel, left `frontend/public/index.html` on 12 September 2026;
`backend/tests/test_public_shell_third_party_scripts.py` keeps it out.

## Retention And Disposition

- Raw captures: deleted when the ticket or evidence row closes, and in any case within 30 days of the end of the pilot.
- Redacted evidence sets in `outputs/`: kept as the pilot's record; they contain nothing that identifies a person, horse, or facility.
- Support tickets and their notes: the retention windows in `docs/DATA_RETENTION_JOB.md` apply; a legal hold suspends deletion for the records it names and is lifted only by the founder.
- Audit entries: the audit retention window in the same document.
- Participant feedback with consent: kept in the pilot tracker until the close-of-pilot review is recorded, then reduced to the findings.
- Disposition is recorded in the ticket or the evidence row: what was deleted, by whom, when.

## Support Evidence Handling

Support ticket descriptions and internal notes may contain sensitive free text. That is expected: a guardian describing a problem will name the rider; a Barn Admin will name a horse. The rule is containment, not prohibition:

- Free-text bodies and internal notes live in `support_tickets` and are read on `/support` (the participant's own tickets) and `/admin/portal/support` (platform roles).
- Support audit metadata stays routing-only: ticket reference, category, severity, status transition, assignee role, timestamps.
- An engineering hand-off from a ticket carries the issue record defined in the runbook, not the ticket body.
- Screenshots attached to tickets are treated as raw evidence until redacted.

## Owner Documents And Legal Evidence

- Owner document evidence must prove owner-safe status projection without copying document contents. The proof is the status and visibility fields the owner sees, never the document image or text.
- Upload evidence shows the upload intent, the storage confirmation, and the signed-read audit entry, never the object.
- DocuSign sandbox proof does not authorize production envelope sending. During the pilot every legal signature send stays disabled; evidence of the sandbox flow is labelled sandbox.
- Adobe Sign remains deferred. There is no Adobe Sign evidence to capture.

## Payment And Tax Evidence

- Pilot billing evidence shows amounts, states, and audit outcomes for live web Stripe subscriptions and invoices, never Stripe identifiers. The proof of a live surface is the founder's activation proof for that surface (cutover plan section 4.5), the subscription or invoice state, and the audit entry, never a customer's Checkout page or portal.
- Each live billing surface (Checkout, collection, the Customer Portal) is enabled one at a time during the pilot with its own founder proof; an activation without its proof is a privacy incident and a rollback.
- No live automatic tax evidence exists because `STRIPE_LIVE_AUTOMATIC_TAX_ENABLED` stays unset until the founder enables it.
- Barn invoice and provider payout evidence follows the same rule: amounts, states, and audit outcomes, never Stripe identifiers.
- Where a test-mode Checkout is exercised on staging during the rehearsal, the evidence is labelled test mode.

## Minors, Guardians, Riders, And Safety

- Evidence involving minors, guardians, riders, emergency contacts, household relationships, custody, safeguarding, or location patterns must use the minimum necessary proof.
- Guardian sign-up evidence shows that the guardian path collected the facility contact fields and produced a limited-trial account; it does not show the rider.
- The assist surface flags any record that holds a minor's data; an operator opening such a record states the ticket as the reason and captures nothing beyond the control under test.
- Safeguarding concerns raised in a ticket go to the founder directly and are never summarised in shared evidence.
- Location patterns (who is at which facility when) are never aggregated in evidence below the facility level.

## Horse Health And Barn Operations

- Do not include real horse medical details, owner-hidden barn notes, staff performance details, private schedules, or facility security patterns in shared evidence.
- Care-ledger proofs use test horses or show only the presence and shape of a record (`farrier visit recorded`, `alert raised`), with the FD-27 redaction categories applied as if the viewer were a prospective buyer.
- Owner full-view proofs (FD-28) show the owner's own test horse.
- Roster and schedule proofs show counts and states, never names against times.

## AI Evidence Handling

- Every AI draft job captured during the pilot must carry `official_records_written=false`; the pilot grants no official AI save authority and no AI autonomous mutation.
- AI evidence shows the job state, the source byte and token counts, the budget outcome, and the review decision, never the source documents or the drafted text beyond a masked excerpt.
- Prompts and sources that contain personal data are raw evidence.

## Privacy Incident Escalation

A privacy incident is any evidence, ticket, or share that crosses a rule above, or any access to a record without a ticket reason.

1. Preserve the minimum necessary evidence, redact before broad sharing, freeze the smallest unsafe workflow, and tell the founder the same day.
2. The founder decides whether participants must be told and whether a legal hold is placed (`POST /admin/retention/legal-holds`).
3. The incident, the records touched, and the fix are recorded in the audit trail and the pilot tracker; the incident record itself follows this protocol.
4. The workflow stays frozen until the founder lifts the freeze.

## Pilot Cohort And Roster Shape (FD-2026-09-20-17)

The closed pilot is three invited facilities, about 12 to 20 active users, three weeks, paying on web Stripe and using EquineSync for daily work rather than scripted tests. Evidence rows are captured against this shape (`PILOT_COHORT` in `backend/core/rf19_staging_uat_evidence_capture.py`):

| Facility | Kind | Roles in the pilot | What their evidence exercises |
| --- | --- | --- | --- |
| Abby Road Eventing | boarding facility | barn admin/manager, staff, owners/boarders | barn invoicing, owner portal and updates, daily care and tasks, the leasee model |
| Bridget Mason Eventing | individual trainer with a training and riding program | trainer, riders, guardians | trainer packages and per-lesson credits, lesson programs, the rider and guardian paths; the expected first trainer Connect onboarding under B1 to B7 |
| LVM Riding | boutique riding program | Program Director (Barn Admin role), instructors, riders, guardians | lesson programs; the minor-safety rules (guardian consent, guardian-copy messaging, stop-contact requests, the email and SMS delivery guard) |

Outside-provider payments are proven separately under FD-2026-09-19-01; no cohort provider is required. The open date is TBD: under FD-2026-09-20-26 the pilot opens only when G1 to G7 are closed or explicitly deferred in writing, including the B1 to B7 live activations after the 2 October freeze, and hard launch follows the pilot and its close-of-pilot review. The minors rules above apply with full force to the Bridget Mason and LVM rosters: evidence about a rider or guardian uses the minimum necessary proof, and the assist surface's minor flag is honoured on every read.

## Close-Of-Pilot Criteria (FD-2026-09-20-19)

Set before the pilot opens. The RF19 rows are accepted, failed, deferred or rerun at the close-of-pilot review against this list (`CLOSE_OF_PILOT_CRITERIA`, `classify_pilot_finding` in the RF19 collector).

- **Hard-launch blockers:** a P0 or P1 security defect; cross-tenant, role or permission leakage; wrong or missing money movement; data loss or corruption; a lost or duplicated medication, care or incident record; a core horse-care journey that cannot be completed; a pilot role that cannot onboard, authenticate or use its permissions; an unresolved legal or privacy launch blocker; a repeatable crash or failure on a core journey.
- **Non-blocking:** visual polish; terminology; low-frequency friction with a documented safe manual workaround; reporting and filter enhancements; convenience automation.
- **Close also requires:** every RF19 journey passed with evidence; production observability operating; pilot users completing real workflows; an explicit founder pilot-close decision.
- **Not pilot-close blockers:** the two 14-day observations (the first real provider under FD-2026-09-19-01; the first real veterinarian sign-up under D-V13) are post-activation events on their own clocks.

A finding that names any hard-launch blocker class is a blocker regardless of the severity a participant filed it at; a finding that names only a non-blocking class is non-blocking; anything else goes to the founder for review.

## Pilot Conditions (lifted by FD-2026-09-11-01)

*Sequencing revised 20 Sep 2026 by FD-2026-09-20-26: the pilot no longer opens on cutover; it opens when G1 to G7 are closed or deferred in writing. The conditions below are unchanged.*

These were Gate 7 stop rules. Under the closed production pilot they are conditions of the pilot, each enabled one surface at a time with the founder's proof, and each reversible by flag (the support runbook's rollback):

- Production deployment: the pilot runs on the production service, deployed by the founder through the release workflow after the staging rehearsal passes.
- Customer-facing live Checkout: `STRIPE_LIVE_CHECKOUT_ENABLED`, on with the founder's proof.
- Live payment collection: live charges, invoice collection, and payouts through the surfaces the founder has enabled.
- Stripe Customer Portal activation: `STRIPE_LIVE_PORTAL_ENABLED`, on with the founder's proof.

## Retained Activation Stop Rules

These stay off for the duration of the pilot. Each is a flag or a founder action, and none may be turned on as part of capturing evidence:

- Live automatic tax activation. `STRIPE_LIVE_AUTOMATIC_TAX_ENABLED` stays unset.
- Legal signature sends. No envelope leaves the platform.
- DocuSign production envelopes. Sandbox only, and only with the sandbox flag on.
- Adobe Sign activation. Deferred.
- Provider-live activation or public directory expansion. Provider surfaces stay at their current verified set; no public directory.
- Official AI save authority. `AI_OFFICIAL_SAVE_ALLOWED_ROLES` stays empty for pilot users.
- AI autonomous mutation. Drafts only; a person saves.

## Decision applied

FD-2026-09-11-01 (recorded 11 September 2026 in `docs/FOUNDER_DECISIONS_2026-09-09.md`) re-shaped the pilot from a rehearsal-plus-UAT gate into a closed production pilot. The pilot conditions above are the rows that changed; every other rule in this protocol is unchanged. Real customers make the redaction, minors, horse-health, and incident rules more important, not less.

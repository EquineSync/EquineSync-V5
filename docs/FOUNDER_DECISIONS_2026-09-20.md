> **Filed by the engineering session, 20 Sep 2026.** Final ids assigned on intake: the package proposed FD-2026-09-20-02 to -24, but -02 and -03 had been assigned that morning to the minor-communication directive (guardian stop-contact request; email/SMS recipient guard; PR #154), so every package id below is the proposed number plus two: item 1 is FD-2026-09-20-04, item 22 is FD-2026-09-20-25, and the sequencing ruling is FD-2026-09-20-26. Item numbers are unchanged. The register rows are in `docs/FOUNDER_DECISIONS_2026-09-09.md`; the engineering actions are tracked in `docs/FOUNDER_DIRECTIVE_QUEUE.md`.

# Founder Decisions — 20 September 2026

**Package id (proposed):** FD-2026-09-20-04 through FD-2026-09-20-26. FD-2026-09-20-01 is the Veterinarian Profile and Clinical Records Implementation Directive (v1.4), already issued. The engineering session assigns final ids as it did for FD-2026-09-19; the item numbers below are stable for cross-reference.

**Decided by:** Rian Ray, Founder, 20 Sep 2026, in the Cowork session against *The EquineSync Flight Plan* (19 Sep update) and *EquineSync Pre-Launch Checklist*.

**Effect:** Closes every open founder decision the Flight Plan carried on 19 Sep. Revises FD-2026-09-11-01 (pilot sequencing), the G3 Stead criterion, the G6 exit criterion, the G8 PIA criterion, and the FD-OPS-035 correction of 6 Sep. Adds engineering scope to G1 (field-reliability dedupe, D-V11 document reconciliation, Stead build) and moves items between gates as listed.

**Ground rules unchanged:** no work deferred past hard launch without a written deferral (the D-V9 exception stands); secrets only in the vault; repo docs remain sources of truth; report options and recommendations, the founder decides.

---

## 0. Sequencing ruling (FD-2026-09-20-26) — read first

**Decision.** The closed production pilot opens only when every gate ahead of it (G1–G7) is closed or explicitly deferred in writing, including the B1–B7 live activations after the 2 Oct freeze. Hard launch (G8) follows the pilot and its close-of-pilot review.

**Revises.** FD-2026-09-11-01, under which the pilot could begin once the cutover completed (it did, 18 Sep). The Flight Plan's 18 Sep note "the pilot may begin" is superseded.

**Consequence.** On the current G1 close of 2–6 Nov, earliest pilot open is early-to-mid November and earliest hard launch is December. G2–G7 have no close dates; engineering proposes them in the next Flight Plan update. G6 (marketing) must be live before the pilot, not alongside it. G5 TestFlight and Play internal builds are what the pilot runs on, so G4/G5 precede the pilot as before.

**Engineering action.** Update `docs/G1_COMPLETION_PLAN.md` and the cutover plan's sequencing section; propose G2–G7 close dates; the Flight Plan (Cowork artifact) is updated by Cowork.

---

## 1. Scope and schedule

### FD-2026-09-20-04 — Catalog placement outside G1 (item 1)
**Decision.** Confirm the 16 Sep engineering placement for all non-G1 rows: G2 (2), G3 (3), G4 (8), G7 (4), G8 (3), G9 (141). G9 is an unsequenced holding position, not cancellation or permanent deferral. Any later move is a section 06 amendment with its own FD id.
**Engineering action.** Mark the section 06 rows confirmed in `Claude outputs/Features_vs_Flight_Plan_2026-09-16.csv` (or its successor); no estimate change required for G9.

### FD-2026-09-20-05 — G1 close date (item 2)
**Decision.** G1 closes the week of 2–6 November 2026. The 67 rows deferred to G9 under FD-2026-09-18-03 do not return to G1 absent an explicit founder exception tied to launch safety, revenue, or core usability.
**Engineering action.** None beyond the G1 completion plan; re-baseline the plan's end date if the additions in FD-2026-09-20-06, -10 and -07 move it, and say so.

### FD-2026-09-20-06 — Field reliability (item 3)
**Decision.** Queued retry is launch-required (G1) for daily care checks and feed, medication and incident notes. The requirement is *never silently lost and never silently duplicated*: a visible unsent state on the device; idempotent submission (client-generated idempotency key); and a same-horse, same-medication, same-window duplicate check on sync that surfaces a conflict for staff review rather than writing a second record. Owner-request queued retry is deferred to G9; failed owner-request sends must be surfaced to the sender.
**Engineering action.** Add to `docs/G1_COMPLETION_PLAN.md` with an estimate. If the dedupe work does not fit the 2–6 Nov close, report the slip with the option to defer the whole item in writing; do not ship the queue without the dedupe.
**Evidence.** Tests named for each of the three properties; an RF19 scenario covering a medication note entered offline twice.

### FD-2026-09-20-07 — CSV onboarding imports (item 4)
**Decision.** The pilot is not gated on imports; the three pilot facilities are onboarded by hand. Hard launch (G1): horse/owner, staff, riders, feed, medications, providers, training logs, calendars. G9: supply and inventory. Every import runs preview → validation report → confirmation → import; no direct write from upload.
**Engineering action.** Move supply and inventory import rows to `docs/G9_DEFERRED_CATALOG_ROWS.md`; keep the eight hard-launch types in G1 with the four-step flow as an acceptance criterion.

### FD-2026-09-20-08 — Sector expansion (item 5)
**Decision.** No implementation timing is set. Continued specification of the seven sectors and the four new profile types (Equine Transporter; Equine Insurance Provider or Agent; Feed and Supply Vendor; Tack and Equipment Seller) is approved. Sequencing is decided one sector at a time after the Stripe policy review and the monetization and document-gating recommendations are delivered. Transporters are the expected first sector, since the 18 Sep competition-movement decision already places the haul beside the show itinerary.
**Engineering action.** None until the reviews land. Working doc remains *EquineSync Sector Expansion — Working Notes* (Cowork).

## 2. Product and brand

### FD-2026-09-20-09 — EquineSync Stead (item 6)
**Decision.** Stead will be functional before the pilot opens. Canonical name: **EquineSync Stead**. This revises the G3 exit criterion that kept production off until launch-gate approval.
**Prerequisites, in order.** (1) Founder decision note authorizing V5 scope. (2) The remaining choices, to be put to the founder by engineering as a short options note before build: form (hidden easter egg, onboarding companion, visual badge, animation, command trigger, or a mix); approved surfaces from the allowlist (onboarding completion, dashboard empty state, low-risk help moment, non-critical preference confirmation, hidden brand interaction); interactive or decorative; flag scope (per environment, per tenant, global); analytics, if any; accession approver. (3) Either a byte-exact V0.3.1 accession through `backend/scripts/stead_accession.py` or a fresh build under the supersession recorded in `docs/STEAD_DECISION_NOTE.md`.
**Hard constraints (unchanged from V4).** Never renders on a medication, injury/incident, safeguarding/minor/guardian, payment-approval, security, legal/document-signature, or outage/degraded/failed-write surface; never implies success before the server confirms; never hides status or a warning; reduced-motion honoured; frequency caps and dismiss path if it animates; accessible name if interactive. Denylist tests land before any surface. No backend involvement.
**Engineering action.** One component under `frontend/src/components/`, one policy helper (e.g. `frontend/src/lib/steadPolicy.js`), behind `REACT_APP_ENABLE_STEAD`; enable on Gate D first with desktop/mobile, light/dark and reduced-motion screenshots; production on before pilot open. Add to `docs/G1_COMPLETION_PLAN.md` as a pre-pilot item with a date. Stead is not readiness evidence and never a reason to advance any other gate.

### FD-2026-09-20-10 — Smartwatch (item 7)
**Decision.** Parallel readiness. Keep event and API shapes watch-compatible; no watch client before hard launch. The first slice, when authorized, stays exactly: urgent-alert glance, today's-task glance, one-tap acknowledge. Nothing sensitive reaches the wrist.
**Engineering action.** Record in the G4 section; no build.

### FD-2026-09-20-11 — Trainer premium plan (item 8)
**Decision.** No trainer-specific premium plan at launch and no build. Trainers never buy Service Provider Premium (8 Sep). Revisit after pilot trainers show what they would pay to upgrade for.

### FD-2026-09-20-12 — Document uploads (item 9)
**Decision.** Activate the built provider document-upload capability under existing entitlements and flags, with file-type, size, storage and access limits stated in the readiness doc. The 19 Sep R2 storage proof satisfies the infrastructure prerequisite. Separately, reconcile with D-V11 (FD-2026-09-20-01): Coggins/EIA results, CVIs and vaccination certificates are **horse documents uploadable by the owner or a provider from Gate A**, shared routinely for transport, boarding/training enrollment and competition entry; they sit outside the Premium gate. Lab reports and imaging stay behind Gate B.
**Engineering action.** Add `document_uploads` to the verified capability set in `core/provider_entitlements.py` with the audit and QA evidence the launch constraint requires; update `docs/SERVICE_PROVIDER_PREMIUM_READINESS.md`; open a G1 line for the D-V11 owner-upload horse-document class (owner-initiated, per-horse, not Premium-gated) and say whether it shares the provider upload plumbing.

## 3. Money, activation and proof

### FD-2026-09-20-13 — B1–B7 live activations (item 10)
**Decision.** The ordered sequence under FD-2026-09-18-08 is approved as the process. No individual PASS is pre-authorized. Each surface goes live only on its evidence record and a separate, dated founder PASS, one surface per step, enforced by the Mac script's `activate` command. Provider payments activate on the sandbox proof under FD-2026-09-19; the first real provider on production remains a 14-day observed event with the tripwire (restricted > 3 business days, or a failed first payout → flag unset pending review).
**Engineering action.** None beyond the existing evidence-record shape; each PASS is recorded as its own FD entry when given.

### FD-2026-09-20-14 — Staged automation (item 11)
**Decision.** The full two-week manual/gated observation period is retained for dunning tick, community-help escalation, external provider KYC notifications, billing-retry communications and broad SMS/push, and is extended to the retention job's apply mode (`RETENTION_JOB_APPLY`). Nothing switches on early by default; an early exception is individual, on evidence, recorded as its own decision.
**Engineering action.** Add the retention job to the staged-automation table in `docs/V5_PRODUCTION_CUTOVER_PLAN.md` if it is not already there.

### FD-2026-09-20-15 — Proof-row closures (item 12)
**Decision.** FD-27 through FD-33 (PR #72) are ratified as closed by their recorded recommended defaults. They stand unless a concrete conflicting requirement is later identified, in which case the row reopens by its own FD.

### FD-2026-09-20-16 — Premium-to-fee-tier mapping (item 13)
**Decision.** Left explicitly open; not launch-required. Service Provider Premium never implies the Pro fee tier and never auto-grants any tier. If a mapping is ever needed without a newly approved higher-priced provider plan, Standard is the presumptive mapping.

## 4. Pilot cohort

### FD-2026-09-20-17 — Pilot cohort (item 14)
**Decision.** Three invited facilities, approximately 12–20 active users, three weeks, paying on web Stripe and using EquineSync for daily work rather than scripted tests:
- **Abby Road Eventing** — boarding facility (barn admin/manager, staff, owners/boarders).
- **Bridget Mason Eventing** — individual trainer with a training and riding program (trainer, riders, guardians).
- **LVM Riding** — boutique riding program (Program Director (Barn Admin role), instructors, riders, guardians). *Erratum, FD-2026-09-20-28: the original text read "program admin"; that is a client role, not a platform role, and the decision is unchanged.*

Together they exercise barn invoicing, trainer packages and per-lesson credits, lesson programs, the rider and guardian paths (minor-safety, guardian consent, guardian-copy messaging), and the leasee model. Outside-provider payments are proven separately under FD-2026-09-19; no cohort provider is required.

**Pilot open date: TBD**, per FD-2026-09-20-26. The date is set when G1–G7 are closed or deferred in writing.

**Engineering action.** Seed the pilot roster shape (three facilities, roles above) in the RF19 evidence protocol and `docs/PILOT_SUPPORT_RUNBOOK.md`; Bridget Mason Eventing is the expected first trainer Connect onboarding under B1–B7; LVM Riding's riders make the minor-safety rules part of the RF19 evidence.

### FD-2026-09-20-18 — Practice flag (item 15)
**Decision.** KYC-2/KYC-3 (`PROVIDER_PRACTICE_ACCOUNTS_ENABLED`) stay off. No invited participant is a clinic or group practice. Admitting one later triggers a founder review to promote the two capabilities into scope at that point, not before.

### FD-2026-09-20-19 — Close-of-pilot criteria (item 16)
**Decision.** Set now, before the pilot opens.
**Hard-launch blockers:** P0/P1 security defects; cross-tenant or role/permission leakage; wrong or missing money movement; data loss or corruption; lost or duplicated medication, care or incident records; a core horse-care journey that cannot be completed; a pilot role that cannot onboard, authenticate or use its permissions; an unresolved legal/privacy launch blocker; a repeatable crash or failure on a core journey.
**Non-blocking:** visual polish, terminology, low-frequency friction with a documented safe manual workaround, reporting and filter enhancements, convenience automation.
**Close also requires:** every RF19 journey passed with evidence; production observability operating; pilot users completing real workflows; an explicit founder pilot-close decision.
**Not pilot-close blockers:** the two 14-day observations (first real provider under FD-2026-09-19; first real veterinarian sign-up under D-V13) are post-activation events and run on their own clocks.
**Engineering action.** Encode the blocker list in the RF19 evidence collector's pass criteria and `docs/PILOT_EVIDENCE_PRIVACY_PROTOCOL.md`.

## 5. Legal and compliance

### FD-2026-09-20-20 — PIA sign-off (item 17)
**Decision.** Outside counsel review is not required. The founder, as an attorney, signs off the PIA. This revises the G8 criterion and the 6 Sep FD-OPS-035 path (which chose outside counsel for independence). The sign-off date is recorded when given. D-V12 still limits any outside hiring to counsel and a clinical reviewer.
**Engineering action.** Update the G8 go-criteria wording wherever the repo restates it (cutover plan, readiness docs).

### FD-2026-09-20-21 — DocuSign (item 18)
**Decision.** Deferred past hard launch with a written G8 deferral, unless an invited facility requires boarding agreements or waivers signed in-app (none identified). Guardian consent does not depend on DocuSign. Until activation, no UI or copy represents a live legal-signature capability. The in-app copy audit stays in G1 (FD-2026-09-18-07).
**Engineering action.** Record the G8 deferral (reason, residual risk, mitigation, owner, revisit trigger); keep the copy audit in the G1 plan.

### FD-2026-09-20-22 — Imagery rights and safeguarding checklist (item 19)
**Decision.** P0. Approved in principle; the checklist is written and in place before G6 starts and before the store screenshot set is shot. Separate rules for: EquineSync-made horse imagery; customer-supplied imagery; identifiable adults; identifiable minors (affirmative parent or guardian permission for any marketing use, never buried in platform terms); facility and property imagery (consistent with the 4 Sep property/location privacy posture); testimonials and case studies; store screenshots; revocation and removal; licence and source documentation; AI-generated imagery if used.
**Owner.** Founder (Cowork drafts). Engineering has no action until a consent record is needed in-product, which is not launch scope.

## 6. Marketing, sales and hiring

### FD-2026-09-20-23 — Marketing model (item 20)
**Decision.** Instagram and Facebook are the primary customer and community channels; LinkedIn is secondary (milestones, partnerships, provider ecosystem, industry credibility). Founder approval on every post through launch. Authorize a part-time content/social contractor; no full-service agency before launch evidence. The G6 exit criterion is revised from "three channels at sustained cadence" to "two primary channels at sustained cadence, LinkedIn active". G6 must be live before the pilot (FD-2026-09-20-26).
**Engineering action.** Lead-capture flow on the public site remains a G6/G7 build item; no other action.

### FD-2026-09-20-24 — Sales tooling and incentives (item 21)
**Decision.** Sell against approved launch pricing unchanged. Choose the smallest CRM on capability (accounts, contacts, opportunity stage, source/referrer, next action, expected value, won/lost reason), not on vendor. Barn referral: a two-sided credit paid after 60–90 days of retained payment, **defined as web-Stripe credit or store promotional offers** — an account credit cannot be applied to an Apple or Google subscription. Provider referral: non-cash (a waived or credited period), reviewed against state veterinary fee-splitting and referral rules before it opens to veterinarians. Icon-set and usability-test contractors remain optional G3 hires.
**Engineering action.** When the referral program is specified, the credit mechanism must be modelled per billing source (Stripe coupon/credit vs. store promotional offer via RevenueCat); flag if any product change is needed for the "60–90 days retained" trigger.

## 7. Closing the gates

### FD-2026-09-20-25 — Written deferrals and the launch call (item 22)
**Decision.** No gate may remain implicitly unresolved. Every open item at pilot open and again at hard launch either closes or receives a written deferral with: item, reason, residual risk, mitigation, accountable owner, revisit trigger or target gate. Hard launch requires an explicit signed founder GO; merge status, CI, pilot results, engineering readiness or any recommendation cannot substitute. Housekeeping: delete the temporary `RENDER_API_KEY` vault entry now (Directive 7 complete); retire the V4 Vercel rollback project fourteen clean days after pilot close, not at hard launch.
**Engineering action.** Add the deferral template to the G8 section of the cutover plan; confirm nothing still reads `RENDER_API_KEY` from the vault before the founder deletes it.

---

## Summary of plan revisions this package makes

| Area | Before | After |
|---|---|---|
| Pilot sequencing (FD-2026-09-11-01) | Pilot may begin after cutover | Pilot opens after G1–G7 close or defer; hard launch after pilot |
| G3 Stead criterion | Flag off in production until G8 approval, or defer | Functional before pilot; prerequisites and denylist unchanged |
| G6 exit criterion | Three channels live at cadence | IG + FB at cadence, LinkedIn active; live before pilot |
| G8 PIA criterion / FD-OPS-035 | Outside counsel sign-off | Founder (attorney) sign-off |
| G1 scope | — | + field-reliability queue with dedupe; + D-V11 owner horse-document uploads; + Stead build (pre-pilot) |
| G1 → G9 | — | Owner-request queued retry; supply and inventory imports |
| G8 | DocuSign as go-criterion | DocuSign deferred past hard launch by written deferral |
| Staged automation | Five surfaces held two weeks | + retention job apply mode |

## Still open by design

- Item 5 sector sequencing: waits on the Stripe policy review and the monetization / document-gating recommendations.
- Item 14 pilot open date: set when G1–G7 close.
- Stead choices (form, surfaces, interactivity, flag scope, analytics, accession approver): engineering puts an options note to the founder before build.
- G2–G7 close dates: engineering proposes in the next Flight Plan update.

*Prepared by Cowork for hand-off to the Claude Code session. Cowork does not write to the repository; this file is for Rian to place in `docs/` (suggested name `docs/FOUNDER_DECISIONS_2026-09-20.md`) or paste into the engineering session.*

# G1 completion plan: Core Platform Functionality

Written 18 September 2026 from the Flight Plan's G1 section, the 9 and 10 September founder decisions, the section 06 catalog addendum (130 rows assigned to G1 on 16 September), and the state of `main` after the V5 production cutover (FD-2026-09-18-01). Every item below is either already in the Flight Plan or is a finding recorded in a repo document; nothing here is new scope. Weeks are working estimates for the current team (the engineering session, Cowork, the founder), not commitments.

## 1. Where G1 stands

Of the fourteen exit criteria in the Flight Plan:

| State | Count | Criteria |
| --- | --- | --- |
| Done | 4 | Stripe live checkout, portal and webhook proof; two-tier refund/void; dunning; known-failure baseline (at zero since PR #108) |
| Built, awaiting a live or pilot proof | 7 | Provider payments; trainer packages; barn platform fee; community help; community-help alerts and escalation; practice-aware KYC (KYC-1/2/3 merged); Service Provider Premium (two capabilities verified) |
| Not started | 3 | Push iOS parity close-out; QuickBooks live; certification path mismatch |

Five task-list items have no code yet: SMS activation (waits on A2P), the DocuSign production gate, field-reliability extension, the CSV import expansion, and the privacy nudge. Five smaller items from the 9 September "still not started" list are open: the F-2 training-log decision, the tier-assignment UI, the bookkeeping refund's non-atomic update, trainer-package and community-help front ends, and the remaining Premium capabilities. And the 130 catalog rows are placed but unestimated, which is the single largest unknown in the gate.

The cutover changes one thing about how the rest of G1 is proven: "live" now means on production under the staged-automation rules of cutover plan 4.5, one surface at a time, each with the founder's proof, after the two-week freeze that began 18 September.

## 2. Workstreams

### WS-A. Close out what is built (weeks 1 to 2, engineering)

Small, independent, all on `main` through normal PRs.

| # | Item | Source | Work | Est. |
| --- | --- | --- | --- | --- |
| A1 | **F-2 training log to owner.** Founder decides: a per-session "share with owner" control on the Training Log that sets `owner_visible`, or Owner Updates as the only owner channel with the dead summary section removed. Build the chosen one with a test that a shared session appears and an unshared one does not. | Rehearsal finding F-2 | Decision, then 1 PR | 2 d |
| A2 | Certification path mismatch: point the RF4 certification builder at the moved docs, or retire it under FD-29 (RF4 superseded). | G1 exit criterion | 1 PR | 0.5 d |
| A3 | Bookkeeping `/refund`: make the `refunded_amount` read-then-write atomic (`$inc` with a guard, or a compare-and-set), with a concurrency test. | 9 Sep not-started list | 1 PR | 0.5 d |
| A4 | Privacy nudge at the connected-user invite flow (G0 Decision 7). | G1 task | 1 PR | 0.5 d |
| A5 | Tier-assignment UI on the admin billing surface for the PR #40 endpoint. | 9 Sep not-started list | 1 PR | 1 d |
| A6 | Front ends still API-only: trainer package offerings and the owner's package checkout; the barn switches and review queue for community help. Verify first; build only what is missing. | 9 Sep not-started list | 1 to 3 PRs | 3 to 5 d |
| A7 | Push iOS parity: PRs #99, #103 and #104 carry the APNs and FCM proofs; retire the "deferred" language in the RF13 delivery-truth report and close the criterion, or record what is still missing. | G1 exit criterion | Docs, maybe 1 fix | 0.5 d |
| A8 | Premium, remaining capabilities: run the Gate D storage proof so document uploads move from built to verified; build provider messaging as the fourth capability (grant- and ID-scoped, FD-17); founder defines "premium workspace features" before anything is built for it. | G1 exit criterion; 8 Sep decision (1) | 2 to 3 PRs | 5 d |

### WS-B. Live proofs on production (weeks 2 to 6, founder-gated)

Nothing here is engineering work; it is the pilot and the founder's activation sequence under cutover plan 4.5. Each row closes a G1 criterion from "built" to "live".

| # | Surface | Flag or switch | Proof that closes it |
| --- | --- | --- | --- |
| B1 | Checkout and Customer Portal | `STRIPE_LIVE_CHECKOUT_ENABLED`, `STRIPE_LIVE_PORTAL_ENABLED` | One pilot subscription purchased and cancelled through the portal; webhook rows `ok` |
| B2 | Provider payments | `STRIPE_LIVE_PROVIDER_PAYMENTS_ENABLED` | One cohort provider completes Express onboarding (`account.updated` reaches the connected-account endpoint), invoices, is paid by destination charge, payout timing observed |
| B3 | Trainer packages | `STRIPE_LIVE_TRAINER_PACKAGES_ENABLED` | One package bought, one lesson completed, credit decremented |
| B4 | Barn invoice collection and platform fee | `STRIPE_LIVE_BARN_INVOICES_ENABLED` | One owner invoice collected with the 0.75%/$25 fee visible in the revenue report |
| B5 | Community help and alerts | Barn or trainer switch; `DISABLE_COMMUNITY_HELP_ESCALATION` stays `true` for two weeks | Pilot barn turns it on; one report approved through the review queue; one alert acknowledged; escalation loop enabled after clean evidence |
| B6 | Practice-aware KYC | `PROVIDER_PRACTICE_ACCOUNTS_ENABLED` only if a cohort provider is a practice | The sandbox test-mode proof in `docs/PROVIDER_KYC_PRACTICE_ARCHITECTURE.md` section 5, run by Cowork; individual KYC-1 proven by B2 |
| B7 | Premium | Live Prices already set | One provider on Premium sees the verified capabilities and is refused the unverified ones |

Prerequisite for B2 to B4: the seven webhook secrets already match the vault (Directive 9b), Connect is enabled on the live account, and each flag is set explicitly on the service by the Mac script, one at a time, with the activation recorded in the decisions log.

### WS-C. Verify the 37 "exists in source" rows (weeks 1 to 3, Cowork with engineering)

Section 06 assigned 33 `V5F` rows and 4 AI-boundary rows to G1 with the note "exists in V5 source; verify, not assume". None needs a build unless verification fails. The work is an audit pass in the shape the readiness rubric (FD-29) already requires: for each row, a test that exercises it or a captured evidence entry, and a row in the readiness evaluation report. Rows that fail verification become WS-A items. Cowork captures evidence on staging from the hosted front end; engineering writes the tests.

### WS-D. External-dependency items (parallel, each blocked on something outside the repo)

| # | Item | Blocked on | Engineering once unblocked | Est. |
| --- | --- | --- | --- | --- |
| D1 | SMS (FD-18) | A2P registration approval (founder, carrier) | Set `TWILIO_SMS_ENABLED=true`, run the founder-controlled STOP/HELP proof, record the activation | 0.5 d |
| D2 | DocuSign production gate (FD-19, FD-21) | Production credentials, legal approval of templates, signer policy sign-off | Webhook/Connect wiring, retention hook, admin MFA on the signing surface, the audit of in-app copy so nothing outside DocuSign says "legal signature" | 3 to 5 d |
| D3 | QuickBooks "fully live" | **Founder decision: launch-required or G9.** Today the integration reports `credentials_required` and an export-ready flag; nothing syncs. | If launch-required: QuickBooks Online OAuth, company mapping, one-way invoice and payment sync for barn invoices, expense export; nothing else | 1.5 to 2 wk |
| D4 | Field reliability (FD-22 narrow field core) | None; needs a short design note on which writes join the queued-retry pattern | Extend the accepted queue to daily care checks, feed/medication/incident notes and owner requests; conflict rule is last-write-wins with an audit row; no full offline | 1 wk |
| D5 | CSV import expansion | None | The remaining import types from G0's list (staff, riders with guardian review, feed, medications, supply, inventory, calendars, training logs, providers), each with a dry-run preview and the existing minor-safety hold on riders | 1 to 1.5 wk |

### WS-E. The 130 catalog rows: triage, then build (founder decision first)

This is what sets G1's end date. The 130 rows split into:

| Bucket | Rows | What they are | Recommendation |
| --- | --- | --- | --- |
| Verify only | 37 | `V5F` and AI-boundary rows that exist in source | WS-C, no build |
| Safeguarding and security detail | 6 | Four `HLF` rows (conflicting guardian authority, protected reporting, emergency vet authorization limits, claim review and appeal) and two identity rows (passkeys/MFA, delegation) | Launch scope by G8's no-go rule; build in G1 (see E-list) |
| Historical catalog, never named | 87 | `ES-FEAT-*` rows across shows and events (14), inventory (11), incidents and welfare (11), facility operations (8), horse lifecycle (7), relationships (6), media (6), care (5), documents (5), tasks (4), communications (4), lessons (3), reporting (3), financial (2) | **Founder triages into launch-required and G9** using the rule below |

**Triage rule proposed:** a row is launch-required if a pilot barn would hit its absence in the first month of daily use or if it protects a horse, a minor, or a legal record. By that rule engineering's proposed launch-required list is 24 rows, about 4 to 6 weeks of build:

- Incidents and welfare: emergency contacts, escalation, medication error, loose horse, evidence preservation.
- Care: missed care, care-plan changes, stall rest.
- Tasks: quiet hours, time zones, schedule conflict handling.
- Documents: requests, expiration, decline, revocation, correction.
- Communications: read acknowledgment, attachments.
- Horse lifecycle: passport (V5F-028 covers it; verify), transfer, retirement.
- Financial: add-ons (V5F-097 covers it; verify), estimates.
- Lessons: safety interruption (V5F-073 covers it; verify).
- Plus the 6 safeguarding and security rows above.

The other 63 (shows, events, travel and transport; purchasing, receiving, lots, vendors and AI identification in inventory; capital improvements, contractors and business operations; media derivation, OCR and search indexing; reporting lineage and confidence; historical and cross-tenant relationships; memorialization; and similar) move to G9 as the tracked backlog the Flight Plan already describes. If the founder keeps all 87 in G1, the build is 12 to 20 weeks and G1 cannot close before the end of the year.

## 3. Sequence and critical path

```text
Week 1-2   WS-A close-outs (A1..A8)        WS-C audit starts        Founder: F-2, QuickBooks, catalog triage, Premium workspace definition
Week 2-3   WS-D4 field reliability, D5 CSV  WS-C continues           Freeze ends 2 Oct: B1 checkout/portal
Week 3-6   WS-E launch-required builds      B2..B5 one surface at a time as cohort providers onboard; B6 sandbox proof
Week 6-8   WS-E finishes; D2 DocuSign and D1 SMS when unblocked; D3 QuickBooks if launch-required
Close      Section 4 checklist all true
```

Critical path: the catalog triage decision (week 1) and the pilot's provider onboarding (B2, which needs a real provider willing to complete Express onboarding). Everything in WS-A and WS-C runs regardless.

With the recommended triage, G1 closes in the week of 2 to 6 November 2026. QuickBooks as launch-required adds two weeks; the full catalog adds three months or more.

## 4. Closing checklist

G1 is closed when every line reads true, with the evidence named:

1. All fourteen Flight Plan exit criteria show Done, each with a PR, a proof record, or a founder activation entry in `docs/FOUNDER_DECISIONS_2026-09-09.md`.
2. Every `STRIPE_LIVE_*_ENABLED` surface in WS-B has one recorded live proof, or a written founder deferral to G8.
3. The 37 verify-only rows each have a test or an evidence row in the readiness evaluation report; failures were built and re-verified.
4. The launch-required catalog subset is merged with tests; the remainder is listed in the Flight Plan's G9 backlog by row id.
5. WS-D items are either done or carry a written external blocker with an owner and date (A2P, DocuSign legal, QuickBooks decision).
6. The known-failure baseline is still zero, and the readiness rubric report has no G1 row marked not launch-ready.

## 5. Decisions needed from the founder, in order

1. **F-2 path**: share-with-owner control on the Training Log, or Owner Updates only. (Unblocks A1.)
2. **Catalog triage**: accept the 24-row launch-required list, amend it, or keep all 87. (Sets the end date.)
3. **QuickBooks**: launch-required in G1, or G9. (Adds 2 weeks if G1.)
4. **Premium workspace features**: what they are, or drop the capability from the launch set. (Unblocks A8.)
5. **Cohort providers**: name the first provider willing to complete Express onboarding, and whether any is a practice. (Unblocks B2, B6.)
6. **External items**: A2P status; DocuSign credentials and legal approval date.

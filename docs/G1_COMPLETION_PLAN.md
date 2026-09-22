# G1 completion plan: Core Platform Functionality

Written 18 September 2026, decisions applied 19 September (FD-2026-09-18-02 to -08), from the Flight Plan's G1 section, the 9 and 10 September founder decisions, the section 06 catalog addendum (130 rows assigned to G1 on 16 September), and the state of `main` after the V5 production cutover (FD-2026-09-18-01). Every item below is either already in the Flight Plan or is a finding recorded in a repo document; nothing here is new scope. Weeks are working estimates for the current team (the engineering session, Cowork, the founder), not commitments.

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

### WS-A. Close out what is built (weeks 1 to 2, engineering) — A1 to A6 done 19 Sep; A7 and A8 wait on founder proofs

Small, independent, all on `main` through normal PRs.

| # | Item | Source | Work | Est. |
| --- | --- | --- | --- | --- |
| A1 | **F-2 training log to owner.** Decided FD-2026-09-18-02: per-session "Share with owner" control setting `owner_visible`; Owner Updates stays the narrative channel; internal records stay internal. **Built 19 Sep** (share route, create-time flag, Training page toggle, owner-ledger note, six tests). | Rehearsal finding F-2 | Done | |
| A2 | Certification path mismatch. **Done 19 Sep (#138):** RF18 read 50 V4-archive paths and was permanently blocked; it now certifies each phase, evidence area and overclaim guard from the readiness rubric (FD-29); V5 RF18 doc added; its tests back in CI. | G1 exit criterion | Done | |
| A3 | Bookkeeping refund atomicity. **Done 19 Sep (#137):** compare-and-set on the value read, re-validated on a miss, two race tests. | 9 Sep not-started list | Done | |
| A4 | Privacy nudge. **Done 19 Sep (#139):** `PrivacyNudge` before the form on the staff invite, leasee grant and ledger grant flows, linking location sharing and settings; component test in #144. G3 keeps the visual pass. | G1 task | Done | |
| A5 | Tier-assignment UI. **Done 19 Sep (#140):** fee-tier tab on the admin billing page over the KYC roster; component test in #144. | 9 Sep not-started list | Done | |
| A6 | API-only front ends. **Done 19 Sep (#141):** community help already had its page; trainer packages got the trainer offerings panel, the owner shop with hosted Checkout, and the return page; component test in #144. | 9 Sep not-started list | Done | |
| A7 | Push iOS parity. **Engineering done 19 Sep (#142):** no V5 document calls push deferred; RF13's next action now records FD-2026-09-11-02 (FCM at parity on both platforms) and that live delivery is gated on the founder's on-device proof after the TestFlight and Play builds. Criterion closes with that proof. | G1 exit criterion | Founder proof | |
| A8 | Premium, remaining capabilities. Storage proof: bucket half **PASS 19 Sep 11:24Z** (Cowork, `docs/evidence/storage-proof-20260919T112426Z.json`); seven `STORAGE_*` names on staging; `document_uploads` added to `VERIFIED_CAPABILITIES` with the app-half script `backend/scripts/storage_app_proof.py`; app half **PASS 20 Sep 03:20Z** on staging (`docs/evidence/storage-app-proof-20260920T032056Z.json`); the next promotion carries the capability to production. **Done 23 Sep:** owner visibility per FD-28 built; provider messaging built, gated, audited and verified (grant- and ID-scoped, shared minor-safety send path, in-app delivery per RF13); the workspace placeholder retired. | G1 exit criterion; 8 Sep decision (1) | Founder gate, then 1 PR; messaging 1 wk | 1 wk |
| A9 | **Owner horse documents (D-V11, FD-2026-09-20-12):** Coggins or EIA results, CVIs and vaccination certificates as horse documents uploadable by the owner or a provider from Gate A, shared routinely for transport, enrolment and competition entry, outside the Premium gate; lab reports and imaging stay behind Gate B. Shares the provider upload plumbing (`storage.py` presigned PUT and signed reads, the intent and confirm pattern of `core/provider_documents.py`) with its own document class, owner-facing routes, per-horse access rules and audit. | FD-2026-09-20-01 D-V11, FD-2026-09-20-12 | 1 PR | 1 wk |
| A10 | **EquineSync Stead, pre-pilot (FD-2026-09-20-09):** first an options note to the founder (form, surfaces from the allowlist, interactive or decorative, flag scope, analytics, accession approver), then one component and one policy helper behind `REACT_APP_ENABLE_STEAD` with denylist tests before any surface; Gate D first with the screenshot set; production on before pilot open. Never readiness evidence. | FD-2026-09-20-09 | options note, then 1 PR | 0.5 wk after the note |
| A11 | Sign out across devices, front-end surface (V5F-014, WS-C fail). Settings → sessions: a "sign out everywhere" action on the existing logout-all API. | WS-C audit | 1 PR | 0.5 d |
| A12 | Logout-all must end other sessions now, not at access-token expiry (V5F-014, WS-C fail): a session-version or revocation check on the access token so a second browser is signed out within a request, not within 4 hours. | WS-C audit; security | 1 PR | 1 d |
| A13 | Horse identity surfaces (V5F-028, -029, -030, WS-C fails). **Founder decision 20 Sep: build the UI**, passport first, because no horse's story may be lost across a change of owner or care provider: passport and registry identity on the horse profile, a reasoned correction that keeps the prior value in the horse's history, duplicate reconciliation with a reason, all over the existing APIs. | WS-C audit; founder | 1 PR | 2 d |
| A14 | Arena requests (V5F-068 partial and the sharing-state bug): an owner's arena request from the owner form reaches the arena approval path and becomes a booking on approval; the admin arena page shows "Live" only once something is published. | WS-C audit | 1 PR | 1 d |
| A15 | Records that exist but are not shown (V5F-143, V5F-097, AI-012, V5F-137 partials): reviewed AI work tickets read and listed; add-on catalog, AI provenance and the document uploader shown on their pages. | WS-C audit | 1 to 2 PRs | 2 d |
| A16 | Safety stop UI (V5F-073 partial): a trainer or manager can raise a safety stop on a lesson from the UI; the server already enforces it. | WS-C audit | 1 PR | 0.5 d |
| A17 | Date and unit rendering sweep (WS-C cross-cutting): the 25 pages with their own `toLocaleDateString` calls move to the shared `parseDate`; inventory quantity and unit render separately. | WS-C audit | 1 PR | 1 d |

### WS-B. Live proofs on production (weeks 2 to 6, founder-gated)

Nothing here is engineering work; it is the pilot and the founder's activation sequence under cutover plan 4.5. Each row closes a G1 criterion from "built" to "live".

| # | Surface | Flag or switch | Proof that closes it |
| --- | --- | --- | --- |
| B1 | Checkout and Customer Portal | `STRIPE_LIVE_CHECKOUT_ENABLED`, `STRIPE_LIVE_PORTAL_ENABLED` | One pilot subscription purchased and cancelled through the portal; webhook rows `ok` |
| B2 | Provider payments | `STRIPE_LIVE_PROVIDER_PAYMENTS_ENABLED` | **Evidence complete 20 Sep (FD-2026-09-19-01):** all four slots recorded in `docs/PROVIDER_PAYMENTS_SANDBOX_PROOF_2026-09-20.md` (test Express onboarding with `account.updated` verified; KYC-1 `eligible`; destination-charge invoice with the application fee; payout `po_1UHfBuR2OkUKoeZZRbECbzhQ` recorded by the app through `core/provider_payouts.py`). Activation in its FD-2026-09-18-08 turn after 2 Oct on the founder's go, after the pre-activation checklist in that document (live key Connect permissions, "Accounts v1 support" policy, live endpoint payout events). First real provider observed within 14 days; tripwire on Admin → Billing → KYC & payouts.
| B3 | Trainer packages | `STRIPE_LIVE_TRAINER_PACKAGES_ENABLED` | One package bought, one lesson completed, credit decremented |
| B4 | Barn invoice collection and platform fee | `STRIPE_LIVE_BARN_INVOICES_ENABLED` | One owner invoice collected with the 0.75%/$25 fee visible in the revenue report |
| B5 | Community help and alerts | Barn or trainer switch; `DISABLE_COMMUNITY_HELP_ESCALATION` stays `true` for two weeks | Pilot barn turns it on; one report approved through the review queue; one alert acknowledged; escalation loop enabled after clean evidence |
| B6 | Practice-aware KYC | `PROVIDER_PRACTICE_ACCOUNTS_ENABLED` only if a cohort provider is a practice | The sandbox test-mode proof in `docs/PROVIDER_KYC_PRACTICE_ARCHITECTURE.md` section 5, run by Cowork; individual KYC-1 proven by B2 |
| B7 | Premium | Live Prices already set | One provider on Premium sees the verified capabilities and is refused the unverified ones |

Prerequisite for B2 to B4: the seven webhook secrets already match the vault (Directive 9b), Connect is enabled on the live account, and each flag is set explicitly on the service by the Mac script, one at a time, with the activation recorded in the decisions log.

### WS-C. Verify the 35 "exists in source" rows (weeks 1 to 3, Cowork with engineering)

Section 06 names 35 rows with the note "exists in V5 source; verify, not assume" (31 `V5F` rows and the 4 AI-boundary rows; the plan first counted 37, corrected 20 Sep on the founder's confirmation). None needs a build unless verification fails. The work is an audit pass in the shape the readiness rubric (FD-29) already requires: for each row, a test that exercises it or a captured evidence entry, and a row in the readiness evaluation report. Rows that fail verification become WS-A items. Cowork captures evidence on staging from the hosted front end; engineering writes the tests.

**Audit result, 20 Sep 2026 (Cowork, Directives 16 and 17; Directive 9 sheet tabs `directive 16` and `directive 17`, 84 redacted screenshots under `EquineSync-ops/evidence/directive16/`).** Of the 35 rows: **20 verified, 11 partial, 4 fail** after AI-002 moved from fail to verified the same day (Directive 17: the staging AI bucket had no CORS policy at all; the approved one-origin rule fixed the browser upload, and both the photo and PDF paths now complete as draft-only). The four fails and the partials that need a build are WS-A rows A11 to A17.

| Row | Result | What was seen | Disposition |
| --- | --- | --- | --- |
| AI-002 Inventory recognition | verified (after Directive 17) | Photo and PDF paths complete end to end on staging as `draft_only`, `review_required`, nothing written. | Closed. Production needs its own AI bucket (see WS-D6). |
| V5F-014 Sign out across devices | fail → built 22 Sep | API exists (logout-all); no front-end surface. A second session stays alive on its access token for up to 4 hours after logout-all. | A11 (UI) and A12 (token revocation), built 22 Sep: Settings Sessions card; `session_version` claim refused on the next request. |
| V5F-028 Passport and registry identity | fail | Passport upsert exists in the API; no front-end surface. | A13, **founder decided 20 Sep: build the UI.** |
| V5F-029 Reasoned identity corrections | fail | Corrections require a reason (422 without); no front-end surface. | A13. |
| V5F-030 Duplicate horse reconciliation | fail | Merge requires a reason; no front-end surface. | A13. |
| V5F-068 Approved requests become arena bookings | partial | An admin-entered request approved from the bell becomes a reserved booking; an owner's arena request from the same form takes the owner-care-ledger path, which has no arena handling. | A14. |
| V5F-143 Reviewed AI work-ticket save | partial → built 23 Sep | Reviewed tickets are written to `ai_work_repair_tickets`; nothing reads or displays them. | A15, built 23 Sep: listed with provenance on the AI page. |
| V5F-097 Capacity usage and add-ons; AI-012 AI provenance; V5F-137 Source provenance | partial → built 23 Sep | Add-on catalog, AI provenance and the document uploader exist in records but are not shown on the pages. | A15, built 23 Sep: add-on card on Subscription & Billing; provenance on jobs, official records and inventory rows. |
| V5F-073 Lesson substitutions and safety stops | partial | Substitutions work in the UI; the safety stop is server-enforced (409) with no UI to raise one. | A16. |
| V5F-068 Approved requests become arena bookings | partial → built 23 Sep | An admin-entered request approved from the bell becomes a reserved booking; an owner's arena request from the same form takes the owner-care-ledger path, which has no arena handling. | A14, built 23 Sep: the owner's request is structured and approval books it. |
| V5F-143 Reviewed AI work-ticket save | partial | Reviewed tickets are written to `ai_work_repair_tickets`; nothing reads or displays them. | A15. |
| V5F-097 Capacity usage and add-ons; AI-012 AI provenance; V5F-137 Source provenance | partial | Add-on catalog, AI provenance and the document uploader exist in records but are not shown on the pages. | A15. |
| V5F-073 Lesson substitutions and safety stops | partial | Substitutions work in the UI; the safety stop is server-enforced (409) with no UI to raise one. | A16. |
| Cross-cutting: date-only values one day early | bug | Every page using the shared formatter rendered a `YYYY-MM-DD` value as the day before in US timezones (UTC-midnight parse). | **Fixed 20 Sep** (#157, `parseDate`); the sweep of the pages with their own date calls done 23 Sep (A17). |
| V5F-073 Lesson substitutions and safety stops | partial → built 23 Sep | Substitutions work in the UI; the safety stop is server-enforced (409) with no UI to raise one. | A16, built 23 Sep: raise from the lesson, manager lifts, both audited. |
| Cross-cutting: date-only values one day early | bug | Every page using the shared formatter rendered a `YYYY-MM-DD` value as the day before in US timezones (UTC-midnight parse). | **Fixed 20 Sep** (#157, `parseDate`); a sweep of the 25 pages with their own `toLocaleDateString` calls is A17. |
| Cross-cutting: arena sharing shows "Live" before anything is published while owners get 403 | bug | Admin arena page state label. | A14. |
| Cross-cutting: inventory shows "1250lb bags" for 12 × 50lb | bug → fixed 23 Sep | Unit and quantity rendered as one string. | A17, fixed 23 Sep: `quantityParts`, "12 × 50lb bags". |
| Cross-cutting: arena sharing shows "Live" before anything is published while owners get 403 | bug → fixed 23 Sep | Admin arena page state label. | A14, fixed 23 Sep: private for every role until published; "Not published" label. |
| Cross-cutting: inventory shows "1250lb bags" for 12 × 50lb | bug | Unit and quantity rendered as one string. | A17. |

### WS-D. External-dependency items (parallel, each blocked on something outside the repo)

| # | Item | Blocked on | Engineering once unblocked | Est. |
| --- | --- | --- | --- | --- |
| D1 | SMS (FD-18, FD-2026-09-18-07) | A2P registration approval; tracked with status, submission date, campaign id, next action, blocking party, approval date; **and FD-2026-09-20-03 (the minor recipient rule in every email and SMS delivery path) merged and proven on staging** (merged #155, proven 20 Sep under Cowork Directive 19; `docs/MINOR_MESSAGING_RULES.md`) | `activate TWILIO_SMS_ENABLED=true`, the founder-controlled STOP/HELP proof, activation evidence recorded | 0.5 d |
| D2 | DocuSign production gate (FD-19, FD-21). **Moved to G8 by FD-2026-09-18-07**; only the in-app copy audit stays in G1. | G8: production credentials, legal template approval, signer policy | G1: audit in-app copy so nothing claims a live legal signature | 0.5 d |
| D3 | QuickBooks. **Moved to G9 by FD-2026-09-18-04.** The G1 criterion now reads "one accounting interoperability path live through native Excel/PDF exports" (FD-14, shipped). | None | None in G1 | 0 |
| D4 | Field reliability (FD-22 narrow field core; **FD-2026-09-20-06** makes it launch-required with the dedupe) | None; design in `docs/FIELD_RELIABILITY_D4_DESIGN.md` | Queued retry for daily care checks and feed, medication and incident notes: a visible unsent state on the device, idempotent submission on a client-generated key, and a same-horse, same-medication, same-window duplicate check on sync that surfaces a conflict for staff review instead of a second record. Owner-request queued retry moved to G9; a failed owner-request send is surfaced to the sender. Tests named for each of the three properties; an RF19 scenario of a medication note entered offline twice. The queue does not ship without the dedupe. | 1.5 wk |
| D5 | CSV import expansion. **Done 19 Sep:** riders (adults only; under 18 or unknown age held for guardian review), staff (pending invitations, unsent), feed templates, medications, inventory and supplies, recurring schedules (calendars), training logs and service providers; every kind previews row by row and commit re-checks each row; Bulk import page at `/settings/import`; `docs/CSV_IMPORT_KINDS.md`. Guardian links stay out of bulk import. | Done; **FD-2026-09-20-07** acceptance: every kind runs preview, validation report, confirmation, import, no direct write from upload (built that way); supply and inventory recorded in G9 as not launch-required, the pilot facilities are onboarded by hand | | |
| D6 | **Production object storage, closed 20 Sep (Directive 18):** production reads all twelve storage values from the vault (twelve SHA-256 matches): documents on `equinesync-media` (the bucket the storage proof covered), AI intake on its own new private bucket `equinesync-ai-production-private` with a one-origin CORS rule for `www`, every storage credential a vault item. Applied through the Mac script's production path with no deploy, then the gated production deploy dep-dansf5oae00c739tfbg0 (readiness 200 from the instance started 11:47:57Z). C5 proved the AI intake on production with one synthetic draft-only PDF (upload intent 201, PUT 200, confirm 200, rejected, nothing written); C6 showed the staging bucket untouched. The 7 Aug `production` bucket was empty and is no longer referenced. Follow-ups: retire the `production` bucket and its public development URL; decide retention for rejected-draft source objects in the AI store. | Done | | |

### WS-E. The 130 catalog rows: triage decided (FD-2026-09-18-03), build the 24

This is what sets G1's end date. The 130 rows split into:

| Bucket | Rows | What they are | Recommendation |
| --- | --- | --- | --- |
| Verify only | 37 | `V5F` and AI-boundary rows that exist in source | WS-C, no build |
| Safeguarding and security detail | 6 | Four `HLF` rows (conflicting guardian authority, protected reporting, emergency vet authorization limits, claim review and appeal) and two identity rows (passkeys/MFA, delegation) | Launch scope by G8's no-go rule; build in G1 (see E-list) |
| Historical catalog, never named | 87 | `ES-FEAT-*` rows across shows and events (14), inventory (11), incidents and welfare (11), facility operations (8), horse lifecycle (7), relationships (6), media (6), care (5), documents (5), tasks (4), communications (4), lessons (3), reporting (3), financial (2) | **Founder triages into launch-required and G9** using the rule below |

**Triage rule (accepted):** a row is launch-required if a pilot barn would hit its absence in the first month of daily use or if it protects a horse, a minor, or a legal record. By that rule engineering's proposed launch-required list is 24 rows, about 4 to 6 weeks of build:

- Incidents and welfare: emergency contacts, escalation, medication error, loose horse, evidence preservation.
- Care: missed care, care-plan changes, stall rest.
- Tasks: quiet hours, time zones, schedule conflict handling.
- Documents: requests, expiration, decline, revocation, correction.
- Communications: read acknowledgment, attachments.
- Horse lifecycle: passport (V5F-028 covers it; verify), transfer, retirement.
- Financial: add-ons (V5F-097 covers it; verify), estimates.
- Lessons: safety interruption (V5F-073 covers it; verify).
- Plus the 6 safeguarding and security rows above.

The other 67, listed by id with reason and dependency in `docs/G9_DEFERRED_CATALOG_ROWS.md` (shows, events, travel and transport; purchasing, receiving, lots, vendors and AI identification in inventory; capital improvements, contractors and business operations; media derivation, OCR and search indexing; reporting lineage and confidence; historical and cross-tenant relationships; memorialization; and similar) move to G9 as the tracked backlog the Flight Plan already describes. If the founder keeps all 87 in G1, the build is 12 to 20 weeks and G1 cannot close before the end of the year.

## 3. Sequence and critical path

```text
Week 1-2   WS-A close-outs (A1..A8)        WS-C audit starts        Founder: F-2, QuickBooks, catalog triage, Premium workspace definition
Week 2-3   WS-D4 field reliability, D5 CSV  WS-C continues           Freeze ends 2 Oct: B1 checkout/portal
Week 3-6   WS-E launch-required builds      B2..B5 one surface at a time (B2 on sandbox evidence, FD-2026-09-19-01); B6 sandbox proof
Week 6-8   WS-E finishes; D2 DocuSign and D1 SMS when unblocked; D3 QuickBooks if launch-required
Close      Section 4 checklist all true
```

Critical path (revised 20 Sep): B2 is on sandbox evidence (FD-2026-09-19-01), so the critical path is WS-E's 24 rows plus the additions of FD-2026-09-20-06, -09 and -12 (D4 with dedupe, Stead, owner horse documents: about two engineering weeks together). **Sequencing ruling FD-2026-09-20-26:** the pilot opens only when G1 to G7 are closed or deferred in writing, including the B1 to B7 activations; hard launch follows the pilot. The G1 close of 2 to 6 November (FD-2026-09-20-05) holds if WS-C finds no builds and WS-E stays at 24 rows; a slip is reported at the mid-October checkpoint with the written-deferral option per FD-2026-09-20-25, never absorbed silently.

With the recommended triage, G1 closes in the week of 2 to 6 November 2026. QuickBooks as launch-required adds two weeks; the full catalog adds three months or more.

## 4. Closing checklist

G1 is closed when every line reads true, with the evidence named:

1. All fourteen Flight Plan exit criteria show Done, each with a PR, a proof record, or a founder activation entry in `docs/FOUNDER_DECISIONS_2026-09-09.md`.
2. Every `STRIPE_LIVE_*_ENABLED` surface in WS-B has one recorded live proof, or a written founder deferral to G8.
3. The 37 verify-only rows each have a test or an evidence row in the readiness evaluation report; failures were built and re-verified.
4. The launch-required catalog subset is merged with tests; the remainder is listed in the Flight Plan's G9 backlog by row id.
5. WS-D items are either done or carry a written external blocker with an owner and date (A2P, DocuSign legal, QuickBooks decision).
6. The known-failure baseline is still zero, and the readiness rubric report has no G1 row marked not launch-ready.

## 5. Founder decisions (all seven accepted 18 to 19 September; register rows FD-2026-09-18-02 to -08)

1. **F-2 path**: share-with-owner control on the Training Log, or Owner Updates only. (Unblocks A1.)
2. **Catalog triage**: accept the 24-row launch-required list, amend it, or keep all 87. (Sets the end date.)
3. **QuickBooks**: launch-required in G1, or G9. (Adds 2 weeks if G1.)
4. **Premium workspace features**: what they are, or drop the capability from the launch set. (Unblocks A8.)
5. **Cohort providers**: name the first provider willing to complete Express onboarding, and whether any is a practice. (Unblocks B2, B6.) *Superseded 19 Sep by FD-2026-09-19-01: no cohort provider was available; B2's evidence is the sandbox proof on staging, and the first real provider is a post-activation observation. B6 still needs a practice in the cohort.*
6. **External items**: A2P status; DocuSign credentials and legal approval date.


## 6. Progress log

- **23 Sep 2026.** A15 built (V5F-143, V5F-097, AI-012, V5F-137): reviewed official saves were written and never read; `GET /ai/draft-jobs/official-records?lane=` lists the barn's work, task and repair tickets and AI-saved inventory with provenance (source type, draft job, reviewer role, source hash; never the reviewer note or filename), shown at the foot of the AI page. Each draft job now carries its source's provenance (type, extension, size, sha256, upload time) on the job list and the job card. Inventory rows saved from an AI draft carry an "AI-assisted · reviewed" badge. The add-on catalog (`GET /billing/addons`, served and never shown) is a read-only card on Subscription & Billing naming each add-on and what it raises. 3 backend tests, 4 component tests.
- **23 Sep 2026.** A17 built (WS-C cross-cutting): every page-local date formatter now parses through the shared `parseDate` (a `YYYY-MM-DD` value is a local calendar day, never UTC midnight): the five staff pages' `fmtDateTime`, the care ledger's `fmtWhen`, the fourteen admin `formatTs` helpers and drawers, the billing, invite, equipment and curated-timeline calls; a shared `fmtDateTime(value, empty)` replaces the copies. No `new Date(x).toLocale…` call remains outside `lib/api.js`. Inventory quantity and unit render as two values through `quantityParts` and `fmtQuantity` ("12 × 50lb bags", never "1250lb bags") on Inventory, Supply Inventory and Feed. 4 helper tests; the whole frontend suite green (95).
- **23 Sep 2026.** A14 built (V5F-068 and the sharing-state bug): an owner's arena request now goes to `POST /service-requests` structured (horse, arena, date, start, duration) instead of a care-ledger note, so it reaches the barn's pending list and approval books the arena from the request's own fields; the route accepts an owner only for a horse that is theirs (owner, guardian or active lessee; 404 otherwise). The owner's list merges their arena requests with their care-ledger requests. Before the barn publishes, the arena and location boards are private for every role (the default had read enabled for admins, so the admin page said "Live" while owners were refused); the admin pages say "Not published" until then. 1 backend test in-process, 2 component tests.
- **23 Sep 2026.** A16 built (V5F-073): the server's safety-stop enforcement read a `safety_stops` collection nothing wrote. Now a trainer or manager raises a stop from a lesson (`POST /lessons/{id}/safety-stop`, horse or rider, reason required): the lesson ends with the stop as its reason, the subject is refused by the existing 409 on every later lesson or training entry, and only an admin or barn manager lifts it with a reason (`POST /safety-stops/{id}/lift`; capabilities `safety_stop:raise`, `safety_stop:lift`). Lessons page: Safety stop action beside Cancel, a stop badge on affected rows, an active-stops card with the manager-only lift. 2 backend tests in-process, 3 component tests.
- **22 Sep 2026 (late night).** A11 and A12 built (V5F-014): every access token now carries the user's `session_version` (`sv` claim); "sign out everywhere" (`/auth/logout-all`) bumps it alongside the refresh-token revocation, and both JWT dependencies (`core/auth.py` and the auth router's factory) refuse an older token on its next request through one shared rule, `auth_security.session_revoked`. A counter rather than a timestamp, so a sign-in in the same second as the revocation is still told apart; a token minted before this build has no claim and is refused only once its user signs out everywhere. Settings carries a Sessions card (`SessionsCard.jsx`: ask once, call logout-all, sign this device out). A8 provider messaging merged (#179). 2 backend tests in-process, 2 component tests.
- **23 Sep 2026.** A8 closed: Premium's remaining capabilities. Provider messaging built (FD-2026-09-09-17, RF13): `core/provider_messaging.py` and `routes/provider_messaging.py`, grant- and ID-scoped (a granted horse's owner, trainer, or the barn's admin and managers), through the one shared send path that `POST /messages` now also uses (the minor-communication gate, the guardian-minor gate, the recipient rules, the delivery record), stamped with the horse's barn, replies read by id; a Messages card on the provider dashboard; `messaging` joins `VERIFIED_CAPABILITIES`, so all four launch capabilities are verified and the "workspace features" placeholder is gone from the catalog (FD-2026-09-18-05). Owner visibility per FD-2026-09-09-28: the owner lists and opens the provider reports on their horse (`/horses/{id}/provider-documents`), with a read-only list on the owner's horse page and the staff ledger. RF13 gains the row `provider_messaging_scope`. Tests: `test_service_provider_messaging.py` (3), `ProviderDocumentsList.test.jsx`; the minor-messaging suites unchanged.
- **22 Sep 2026 (late night).** A11 and A12 built (V5F-014): every access token now carries the user's `session_version` (`sv` claim); "sign out everywhere" (`/auth/logout-all`) bumps it alongside the refresh-token revocation, and both JWT dependencies (`core/auth.py` and the auth router's factory) refuse an older token on its next request through one shared rule, `auth_security.session_revoked`. A counter rather than a timestamp, so a sign-in in the same second as the revocation is still told apart; a token minted before this build has no claim and is refused only once its user signs out everywhere. Settings carries a Sessions card (`SessionsCard.jsx`: ask once, call logout-all, sign this device out). A8 provider messaging in #179. 2 backend tests in-process, 2 component tests.
- **22 Sep 2026 (night).** A9 owner horse documents built (D-V11, FD-2026-09-20-12): `core/horse_documents.py` and `routes/horse_documents.py` on the provider-document plumbing (intent, presigned PUT, confirm, signed reads) with their own class (Coggins/EIA, CVI, vaccination certificate; lab reports and imaging refused by kind), access (owner reads and uploads; facility staff read under `health:read`; a granted provider reads and uploads on the owner's behalf; the owner alone archives), audit and retention; one shared `HorseDocumentsSection` on the owner's horse page, the staff care ledger and the provider dashboard; 3 backend tests in-process, 4 component tests. Promotion 4 live (1906be4, `dep-dap1lidg1s2s73938mq0`).
- **22 Sep 2026 (later).** A10 closed: Stead live on production (Directive 22; www serves the flagged bundle, denied route clean). Promotion 3 and the history repair #175 recorded in the cutover plan.
- **22 Sep 2026.** D4 field reliability built (FD-2026-09-20-06): server idempotency on `client_write_id` for daily checks, medication logs and incidents; queued duplicates held as `sync_conflicts` for staff review (Today and the horse's care ledger, admin or barn manager decides); late-write audit; one shared device queue with visible unsent, sending, not-saved and held states; RF15 rows moved to queued_write; RF19 row for the offline-twice medication note. Promotion 3 live (4a5dd2a, `dep-daoton60tbcc73fl65m0`); Stead production flag with Cowork (Directive 22).
- **21 Sep 2026.** A10 Stead: #167 merged; the staging flag is on (Cowork, Directive 20 Part A: Preview/`main` only, redeploy `dpl_H1gU6mHDjGQ866ssNTiehuHoZTvC`), bundle check passed from the session. Gate D screenshot set taken the same day (`docs/stead/GATE_D_SCREENSHOTS_2026-09-21.md`); staging finding: no mail leaves staging while verification is enforced, operator script `mark_email_verified.py` added. A11 platform roles: #168 merged; the production attestation read moved to Cowork (Directive 20 Part B) after the session's Atlas connection was refused by its permission layer.
- **20 Sep 2026 (night).** A10 Stead: the founder answered the six options (FD-2026-09-20-29, recommendations accepted with clarifications). Built as V5 Stead 1.0.0 (begun as a fresh superseding version; the V0.3.1 material arrived the same evening and is accessioned by exact bytes under `docs/stead/v0.3.1/`, so the badge is the mascot's default pose): `lib/steadPolicy.js` (default-deny, the only flag reader), `components/stead/` (decorative badge, one reveal per session, still under reduced motion), the dashboard empty-barn card and the onboarding setup-complete panel as the two surfaces; 52 denylist, accessibility, reduced-motion and success-only tests; accession manifest `c1b3799906c4…` under `docs/stead/`. Remaining for A10: `REACT_APP_ENABLE_STEAD=true` on the Vercel staging build, the Gate D screenshot set, then production before pilot open.

- **20 Sep 2026 (evening).** Minor-communication controls proven on staging (Cowork Directive 19): E1, S1 (hold form) and R1 verified, the dispatcher chokepoint observed; evidence in `docs/evidence/minor-comms-staging-proof-20260920.md`. Six findings: F-19-1 (guardian-link and consent endpoints returned 500 after writing), F-19-2 (minor horse owner never a notice candidate), F-19-3 (issued minor login had no verification mail), F-19-4 (delivery record labels) fixed in the follow-up PR; F-19-5 decided the same evening (FD-2026-09-20-27: fail-closed kept, sender notice built); F-19-6 was the harness. D1's FD-2026-09-20-03 prerequisite is met; SMS activation now waits on A2P and its own proof.

- **19 Sep 2026.** WS-A: A1 (#136/#143), A2 (#138), A3 (#137), A4 (#139), A5 (#140), A6 (#141) merged; A7 wording and the A8 storage-proof tooling merged (#142). Front-end component tests exist from #144 (React Testing Library under CRACO Jest, `frontend-tests` CI job, to be made required after a week of green runs). F-12 closed: the GitHub `production` environment carries `PRODUCTION_RENDER_SERVICE_ID`, `RENDER_API_KEY` and `PRODUCTION_HEALTH_URL`, so the next promotion deploys through the workflow's readiness gate (Directive 12 item 3). Open on the founder: R2 bucket and token for the storage proof (item 1); the primary and backup cohort provider and the onboarding window (item 2); A2P status; the on-device push proof.

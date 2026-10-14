# EquineSync Admin build: decision log

Canonical log for the admin portal build (APG gates). RV-10 evidence.
**RECORDED** means an existing Founder decision with its source; it is not re-asked. **PROPOSED** means awaiting the Founder; only the listed dependent work is blocked, and silence is not approval.

## A. Recorded decisions and standing rules that govern this build

| Ref | Rule (short) | Source | Applies to |
|---|---|---|---|
| R-01 | Initial audience is the Founder only; build is Founder-led with AI assistance; employees later | Build plan rev 3 Section 10; pack README | all gates |
| R-02 | Extend V5 `/admin/portal`; "Admin" = platform role on `user.platform_role`; "Barn Admin" = client `admin`; never cross | FD-2026-09-09-31; FD-2026-09-20-28 (PA-01…PA-07) | ADM-006, all UI copy |
| R-03 | Platform roles set only by `scripts/bootstrap_platform_admin.py` with audit; the named Founder address is super_admin with a device-held factor and vault-held recovery codes (PA-08); the former shared company address is none; UAT-R1 is read_only_auditor | FD-2026-09-24-32 (done 25 Sep, Directive 24) | ADM-006, ADM-003, ADM-047 |
| R-04 | Auditor may read the holders page and the Users view; mutates nothing | FD-2026-09-25-35 | ADM-006 |
| R-05 | **SR-01**: secret fields excluded at the query, never post-filtered; one shared serializer denylist on the platform side | FD-2026-09-24-32 (DEV-24-01) | ADM-002 (P01-A) |
| R-06 | **SR-04**: scripts that write to a production datastore run only from code on `release/production` at a named deployed commit | FD-2026-09-29-40 | any backfill (e.g. D-01c) |
| R-06b | **SR-05**: every operator write to a production datastore carries its own `audit_log` row (before/after) in the same apply | FD-2026-10-03-45 | D-01c backfill; F-06-1; D-08 |
| R-07 | Six-month billing cycle exists (Advanced Barn $749.99, Trainer + Lesson 50 $899.99; Provider Premium annual $179.99) | FD-2026-09-14-01 | ADM-008 fixtures |
| R-08 | Staged automation: dunning tick, billing-retry comms, KYC notices, broad SMS/push and retention apply stay manual/gated; early switch-on is its own decision | FD-2026-09-20-14 | ADM-027, ADM-031, retention routes |
| R-09 | PostHog is staging-only; no production analytics without a named approval | FD-2026-10-02-42 | ADM-023, ADM-034 |
| R-10 | Generic billing resync route for subscription/invoice/payment intent | FD-2026-09-24-33 | ADM-031 |
| R-11 | Support owner and escalation point is the Founder; in-app `/support` is the channel; SUP/PA/SA may own tickets, BA/AUD may not | `docs/PILOT_SUPPORT_RUNBOOK.md` (in force 11 Sep) | ADM-014, ADM-021 |
| R-12 | Merges via CLI (squash to main, merge commit to release/production); promotions via the two promotion scripts | **Source caveat (Codex):** this is recorded in session memory (Founder SOP, 22 Sep), not in a repository decision record. Use it as working practice only; it is not release authority until an authoritative reference is recorded | release of any packet (working practice only) |
| R-13 | In-app `/support` is the support channel and system of record (`docs/PILOT_SUPPORT_RUNBOOK.md`); QuickBooks integration was deferred to G9; a customer-facing QuickBooks CSV export exists | runbook (authoritative for the support channel); G1 decisions 18 Sep (session memory for G9). **Scope caveat (Codex):** a code/doc search found no helpdesk integration, but that is not proof that no external helpdesk or accounting system is in use. Confirm with the Founder before relying on it | Section 10 "helpdesk and accounting" default (provisional) |
| R-14 | Hard-launch blockers include cross-tenant/role leakage and wrong money movement | FD-2026-09-20-19 | stop conditions for every gate |

## A2. Founder decisions recorded during this build

| ID | Decision | Founder's words, date, channel | Scope and limits |
|---|---|---|---|
| **D-11 ACCEPTED** | APG-00 scope as corrected: Founder workflows WF-1…WF-6, the **read-only** first support scenario (diagnosis without any data edit; grant restoration unavailable, D-14), the fixture rules (provenance separate from simulated population) and the packet split (P01-A…H, P03-GRANT) in `APG-00_FIXTURES.md` | "Once changes above made - founder approved", Founder, 13 Oct 2026, Claude Code builder session. Conditioned on Codex's N-01/N-02 wording and the review-record update, made in `98d27c3` (document set `2d43687c…`) | Accepts the design deliverables at `98d27c3`. **It is not:** merge approval for PR #399 (D-12), release or deployment authority, verification of any implemented behaviour, or acceptance of any APG-01 packet |
| **D-13 ACCEPTED** | The initial Founder admin portal is supported and verified in the **web browser** (`www.equine-sync.com/admin/portal`); native shells are outside this bounded acceptance | same | Native build identities stay **unknown**. Native access is not disabled or verified safe by this decision, and native code stays relevant to regression analysis of shared code. ADM-001's shell-mapping item is N/A for the admin build's bounded scope |
| **D-15 ACCEPTED** | Packet **P01-A** (ADM-002's original Assist secret-exposure fix) within the reviewed scope and the documented evidence limitations: code `b7d39b1` (#400), staging tooling `3ae9b7f` (#401), staging evidence #402 (`6a5c336`) and #403 (`2614072`). ADM-002 is complete for that fix | "Founder accepts P01-A within the reviewed scope and documented evidence limitations", Founder, 14 Oct 2026, Claude Code builder session, after Codex's technical approval at `de7124c` | The bounded sender conclusion stands as recorded: it is not proof that no mail was attempted. **It is not:** acceptance of P01-I / F-P01A-1, which stays open with its owner and acceptance criteria unchanged and is required before APG-01 closes and before ADM-011 or the broader sensitive-read workflow is considered complete; APG-01 closure; production promotion; a resolution of MFA policy (D-03); or the staging-operator decision |

Superseded proposal text, kept for history:

| ID | (proposed, before acceptance) |
|---|---|
| D-11 (was proposed) | Accept APG-00 scope: Founder workflows WF-1…WF-6, the first support scenario, fixture rules and packet split (`APG-00_FIXTURES.md`) | accept / amend | accept as written | APG-00 PASS | APG-00 close |
| D-13 (was proposed) | Admin release surface for the Founder slices: web browser only (`www.equine-sync.com/admin/portal`), with the native shells out of admin scope until employee rollout | web only / web + shells | **web only** (recommended; still an unrecorded Founder decision). Native build identities stay outside that bounded acceptance and are recorded as unknown. This does not mean native access is disabled or verified safe, or that it is irrelevant to regression analysis of shared code. The shells bundle a web build of unrecorded commit (manifest §2), and Founder admin work does not need them. This makes the shell row of ADM-001 N/A for the admin build; otherwise that row stays BLOCKED until shell build→commit mapping is supplied | ADM-001 shell-mapping item; APG-00 PASS | APG-00 close |

## B. Proposed decisions (Founder)

| ID | Decision needed | Options | Recommendation | Blocks (only) | Needed by |
|---|---|---|---|---|---|
| **D-07** | Confirm (or withdraw) the narrow early start of P01-A (Assist secret repair, ADM-002) before APG-00 passes | (a) confirm; (b) withdraw and wait for APG-00 PASS | **(a)**. **Basis now recorded (not silence):** plan Section 10 "repair secret exposure immediately" and Section 2 "first engineering priority". On that basis P01-A rev 2 may be built and reviewed now (`PACKET_P01-A_ADM-002.md`, early-start block). It does not pass APG-00, does not start other APG-01 packets, and gives no merge, promotion or deployment authority | merge/promotion of P01-A (separate authority); nothing else | now (basis recorded; Codex re-review supports bounded build/review under it; not re-asked) |
| D-01 | Canonical customer account = billing workspace `account_id`; income identities for provider/trainer Connect counted once | as proposed / alternative grain | as proposed (`APG-00_ENTITY_MAP.md` §3) | ADM-008 totals labelled "customer"; ADM-011; ADM-034+ | APG-01 (ADM-008) |
| D-01b | Multi-facility organisations: record as **not supported** (no parent key) vs build a parent account | not supported now / build | not supported now; revisit when a real multi-facility customer exists | none now | APG-06 |
| D-01c | Add explicit `population` field + backfill from seed markers (under SR-04 and SR-05: one audit row per changed record) | field + backfill / derived exclusion only | field + backfill; derived exclusion (labelled) until then | trusted metric publication | APG-01 (derived) / APG-06 (field) |
| D-02 | Target role policy (`APG-00_ROLES_SCOPES_ACTIONS.md` §3): enforce section map server-side; remove barn-role double gate; PA loses money movement; critical actions SA-only | accept / amend per item | accept; implement as P01-H with deliberate test changes | P01-H; AC-06-04/05/06/11/20 targets | APG-01/02 |
| D-03 | MFA policy for platform roles: (1) enrolment mandatory for any platform session; (2) privileged session lifetime; (3) step-up window for sensitive/critical actions; (4) recovery path for the sole super_admin | values | (1) yes; (2) 12 h idle / 24 h absolute; (3) re-verify within 10 min; (4) existing vault-held recovery codes (PA-08) + documented runbook | P01-D (ADM-003 part 2) | APG-01 |
| D-06 | MRR policy: trial excluded; past-due shown separately; per-subscription half-up rounding then sum; catalog fallback flagged; unknown cycle excluded and disclosed; per-currency (USD only today) | accept / amend | accept (fixtures in `APG-00_FIXTURES.md` §2) | P01-F (ADM-008) | APG-01 |
| D-08 | Audit failure policy for sensitive reads and money/critical actions | fail closed (no data/action without persisted audit) / transactional outbox / fail open + alert | fail closed for Assist reads and money/critical actions; fail open + visible alert for routine portal reads | P01-E (ADM-005) | APG-01 |
| D-04 | Monetary limits for refund/credit by role | values | set before any finance write is extended; existing refund route unchanged meanwhile | ADM-031 changes | APG-05 |
| D-05 | Sole-operator procedure for critical actions (tenant-reset, retention apply, legal-hold lift, dunning tick, grant-facility-access) | block / named procedure | block new critical portal actions by default; existing routes unchanged until P01-H/ADM-016 | each new critical action | per action |
| D-09 | Actual support hours and urgent backup contact | values | document actual Founder hours; no 24/7 promise | ADM-021; alert reliance | APG-03 / APG-04 |
| D-12 | Land the canonical APG records on `main` | — | **Recorded outcome (not a new decision):** the Founder's merge decision "Founder approves" (13 Oct 2026, builder session, following Codex's READY_FOR_FOUNDER_MERGE_DECISION) and the standing instruction to set PRs to auto-merge; GitHub approval by the Founder's reviewer account at `15cd5b0`; merged by squash auto-merge as `67c341e` (tree = `4f4e925`). Source: `evidence/P01-A/P01-A_REVIEW.md` | done | — |
| D-14 | Which task owns **restoring a revoked horse-ledger grant** (the first scenario's correction) | (a) a new APG-03 backlog row/packet P03-GRANT (grant policy + action on the ADM-016 contract); (b) an explicit ADM-017 scope extension | **(a)**; **deferred** (allowed by Codex re-review) until the grant-restoration packet is scheduled. ADM-017's acceptance criteria cover verification, invitation and session recovery only; grant restoration changes horse-ledger access authority (owner-issued `ledger_view` grants, `docs/HORSE_LEDGER_ACCESS.md`; leasee grants additionally fall under FD-2026-09-09-08), so it needs its own policy on who may restore and with what owner consent | P03-GRANT only; the first scenario stays read-only | APG-03 |

## C. Changes to the pack recorded here (inconsistency resolution)

| Ref | Pack statement | Resolution |
|---|---|---|
| C-01 | Plan Section 2 baseline `65c11dc`; `release/production` `1d51ca4` | Superseded by `b4ee8ef` (first pinned at `fcf03c3`) / `45e02ee` (`APG-00_BASELINE_MANIFEST.md`); findings re-verified unchanged |
| C-02 | Backlog ADM-002 cites `helpers.py:48-60` and `platform_assist.py:68-79` | Current: `helpers.py:48-56`, `platform_assist.py:68-72` (+ scrub `:76-84`); content unchanged |
| C-03 | Backlog ADM-007 source "account_memberships" | Collection is `account_memberships` (`core/account_memberships.py:19`); "FD-48" is Add People. Multi-barn is FD-2026-10-05-50 |
| C-04 | Plan Section 4 lists five roles plus future capabilities | Code also references `ops_admin` (never matches; F-06-8). Not a sixth role; to be removed or decided under D-02 |
| C-05 | APG-00 entry rule "prerequisite gates PASSED" | APG-00 has no prerequisite gates; the rule reduces to task dependencies (ADM-006 and ADM-007 after ADM-001; ADM-010 after ADM-001 and ADM-006) |
| C-06 | Plan Section 9 maps scenario 3's "permitted correction" to APG-03 / ADM-016, 017 | ADM-017's acceptance criteria do not cover grants, and ADM-016 provides controls, not grant authority. Correction is unavailable until D-14 assigns a grant-policy/action packet; the first scenario is read-only (Codex R-03) |
| C-07 | Pack backlog columns `ai_implementation_role` / `ai_review_role` say the roles are interchangeable; the register names a generic AI reviewer | Working copies updated to **Claude Code builder / Codex reviewer** per the Founder's 13 Oct assignment (cited by Codex as Revision 3.1, text not supplied); the preserved pack is unchanged (Codex R-08) |

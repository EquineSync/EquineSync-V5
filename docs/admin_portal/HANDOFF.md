# EquineSync Admin build: handoff (read first, update last)

**Roles:** builder **Claude Code**; reviewer **Codex** (the Founder's assignment, 13 Oct 2026; Codex cites it as plan Revision 3.1, whose text is not in this repository). One active writer.
**Active writer:** Claude Code. Records merge to `main` through squash auto-merge pinned to the reviewed head (Founder instruction, 13 Oct). For evidence and records PRs, auto-merge is armed only after Codex's review of that head.
**Current gate / task / packet:** APG-00 **PASSED** 13 Oct 2026. APG-01 open. ADM-002 / P01-A: code merged (`b7d39b1`, #400); staging tooling approved and merged (#401 → `3ae9b7f`); **staging capture complete** (13 Oct 18:23Z on `3ae9b7f`, Render `dep-db770arl550s73avtaa0`; evidence #402 → `6a5c336`). **Codex reviewed the core specimen evidence: it passes within stated limits.** The sender evidence is bounded: zero matching fixture-domain and sender log lines in the queried service and window, a seven-request positive control, and zero fixture notifications; not proof that no mail was attempted (receipt `evidence/P01-A/P01-A_STAGING_LOG_RECEIPT_2026-10-13.md`). Codex approved the evidence records at `de7124c`; #403 squash-merged as `2614072` (tree identical to the final head `d9ee66e`). **Founder accepted P01-A on 14 Oct 2026** within the reviewed scope and documented evidence limitations (D-15): **ADM-002 is complete for its original Assist secret-exposure fix**, and its follow-up P01-I / F-P01A-1 is **complete** (below), so nothing on ADM-002 is outstanding. The dedicated staging operator `UAT_PLATFORM_LOGIN_GATE_D` was **demoted** on the Gate D database on the Founder's decision (D-16, 13 Oct): role removed through the audited bootstrap, sessions ended; account and vault item kept. **Verified 14 Oct 13:59Z** with the Codex-approved verifier (#408 → `a0abf68`): no platform role before or after, `/api/admin/portal/me` and Assist search both 403, the run's own session signed out and confirmed revoked, exit 0 (`evidence/P01-A/STAGING_OPERATOR_DEMOTION_2026-10-14.md`). Cowork's Directive 38B log read (received 14 Oct) agrees: the server logged exactly those two 403s, one login 200 and one logout 200 for the run; Cowork reported no matching `/api/admin/portal/...` 200 lines in a user-ID full-text search on the service from 13 Oct 18:23:38Z through 14 Oct 20:54Z, a bounded search result (interpretation note in `evidence/P01-A/STAGING_OPERATOR_DEMOTION_2026-10-14.md`, Part B). Records merged: #409 → `907e9af` (tree identical to `f6bffef`); #410 → `f226afe` (tree identical to `a3a5777`; Codex approval pack stored). **P01-I complete**: Codex approved `97e7f54` (#411), merged as `4b5af4c` (tree identical), Founder accepted 14 Oct (D-17); the ADM-002 follow-up F-P01A-1 is closed. MFA policy D-03 was **accepted with amendments on 15 Oct 2026** (implementation authority only; row below): P01-D (ADM-003 part 2) is pending implementation and acceptance, not blocked on a decision; no staging-role restoration is authorized (D-16). **P01-B (ADM-004) complete**: `submitter_user_id` is the canonical ticket requester, the three legacy names are read-only aliases, the canonical field wins, and the 200-ticket limit counts eligible tickets only; a person's tickets appear once on their Assist account view (`PACKET_P01-B_ADM-004.md`, `evidence/P01-B/`). Codex approved `9837076` (#413), merged as `aa74b00` (tree identical), Founder accepted 15 Oct (D-18). The legacy-requester roster follow-up stays under ADM-014. Records merged: #414 → `ba6fc64` (tree identical to `bb4ec31`; Codex approval pack stored). **P01-C (ADM-003 part 1) built** 15 Oct: `AdminLogin` completes the MFA challenge through the existing `verifyMfa`, honours a safe internal `?redirect=`, keeps the forbidden rule for non-platform accounts, offers no remember-device control and passes `remember_device=false` when challenged (the shared `AuthContext.login` still forwards a device token saved by the customer sign-in, which the server may accept; policy for platform roles is P01-D / D-03), and holds "Start over" while a verification is in flight (`PACKET_P01-C_ADM-003.md`, `evidence/P01-C/`). Codex approved `8c3d40d` (#415), merged as `353c200` (tree identical), Founder accepted part 1 on 15 Oct (D-19); ADM-003 stays in progress: mandatory enrolment, step-up and remembered-device policy are decided (D-03, amended) and await implementation and acceptance in P01-D; D-02 (permission policy) is a separate decision. Records merged: #416 → `3d7b235` (tree identical to `6c65ce6`; Codex approval pack stored). **P01-G (ADM-009) built** 15 Oct: a failed KPI or report read is null and named (`_unavailable`, `_coverage`, `_data_through`), never 0 or {}; a partial KPI result is not cached; integrations keep `configured` apart from `observed`, with "healthy" only when configured, observed, something observed and nothing needing attention (`unavailable` and `configured_unobserved` otherwise), webhooks' `configured` from the signing secret, and a failed slug listed as unavailable rather than dropped; the KPI and report cards show unavailable values with coverage and data-through, the integration cards the last valid observation, and subscription-health unavailable counts with coverage in its partial notice (`PACKET_P01-G_ADM-009.md`, `evidence/P01-G/`). Codex approved `6b6a0fc` (#417, after REWORK at `6af0294` and delta approval at `55df7aa`), merged as `bb832a3` (tree identical), **Founder accepted 15 Oct (D-20)** within the reviewed scope and documented limitations; the follow-up the Founder directed with D-20 (the subscription-health card states its own coverage and data-through, "unknown" when no read succeeded) was approved by Codex at `13c874c` (#418), merged as `fe19253` (tree identical) and **accepted 15 Oct (D-21): ADM-009 is complete within the reviewed scope**; a Jobs heartbeat and delivery evidence (Resend and Jobs stay `configured_unobserved`; `SCHEDULER_ENABLED` is stated intent), population exclusion from counts (D-01c), MRR normalisation (ADM-008 / D-06), the pulse route and the CSV export are deferred separately. APG-01 stays open on ADM-003 (part 2), ADM-005 and ADM-008. Note (15 Oct): `main` also carries the Codex everyday-workflow branches #404 → #405 → #406 (merged 17:02Z by merge commit, outside this build's sequence; no `docs/admin_portal` changes); this records branch and P01-E were rebased onto that `main`.
**APG-00 source baseline (historical snapshot, 13 Oct 2026):** `b4ee8ef`; production then `45e02ee` (code = `2f86de3`), staging then `b4ee8ef`.
**Latest observed deployment (13 Oct 2026):** staging (Gate D app-development, `srv-dac5ttp5efls73flnsgg`) on `main`. The capture ran on `3ae9b7f` (deploy run `38442330911`, Render `dep-db770arl550s73avtaa0`; Codex independently confirmed the workflow job). Later docs-only merges (`6a5c336`, #402) redeploy staging with no code change. Production unchanged at `45e02ee`; no promotion authorized. (Historical: the 15:14Z observation recorded earlier is superseded.)
**Document identity:** reviewed set `a5fca9ad…` = `2f5efc6`; corrected set `bfb2d49d…` = `efe7ab1` (Codex re-reviewed: READY_FOR_FOUNDER_ACCEPTANCE); rev 3 (N-01/N-02 wording plus review record) = the next commit, whose hash is in its commit message.
**Review state:** Codex re-review of `efe7ab1`: READY_FOR_FOUNDER_ACCEPTANCE. Rev 3 (`98d27c3`) applied N-01/N-02 wording only. **Founder acceptance recorded:** D-11 and D-13, "Once changes above made - founder approved", 13 Oct 2026. Not merge, release or deployment authority. Historical reviews in `APG-00_REVIEW.md`.
**Canonical records:** `APG_BACKLOG.csv`, `APG_GATE_REGISTER.csv`, `APG_DECISION_LOG.md`, `APG-00_REVIEW.md`. The dated pack is in `pack_2026-10-13/` (unchanged; `shasum -a 256 -c SHA256SUMS.txt`). Codex review copies are in `reviews/codex_2026-10-13/`.

## Codex review dispositions (R-01…R-09)

| Finding | Disposition | Where |
|---|---|---|
| R-01: P01-A protected only `account_view` at the query | **Corrected.** All four Assist user queries are inventoried (search `:129`, account `:144`, horse trainer `:196`, facility members `:227`); the projected owner lookup (`horse_ledger_grants.py:579`) is preserved. Every projection must be inclusion-only: revision 1's "allowlist and exclude USER_SECRET_FIELDS" would have been an invalid MongoDB projection, so this was fixed too. Query-level assertions QL-1…QL-6 are now the primary SR-01 proof; response/log sentinel checks are secondary | `PACKET_P01-A_ADM-002.md` rev 2 |
| R-02: fixtures both excluded and included | **Corrected.** Provenance (`fixture_id`, `fixture_provenance`, immutable) is separate from simulated `population`. Shared environments: always `synthetic`, so excluded. An isolated harness that refuses non-test databases may simulate `customer`. No production inclusion option. Fallback row specified (`FX-PLAN-1`, monthly 4999 USD). Expected totals: explicit eligible **47,490**, fallback **4,999**, headline **52,489**, past-due **9,999** separate; applying the current helper's half-to-even rounding to this proposed eligible cohort yields 52,488 cents (a controlled calculation, not an existing dashboard's output). Exclusion tests EX-1…EX-3 | `APG-00_FIXTURES.md` §2; `APG-00_ENTITY_MAP.md` §4 |
| R-03: first scenario promised grant restoration via ADM-017 | **Corrected.** The first scenario is read-only end to end. Restoration is unavailable and needs the separate grant-policy/action packet P03-GRANT (owner D-14). Pack inconsistency recorded as C-06 | `APG-00_FIXTURES.md` §1, §3; `APG_DECISION_LOG.md` D-14, C-06 |
| R-04: Today Pulse missing | **Corrected.** Row added (`routes/pulse.py:346/387`, global aggregate counts, no audit). A sweep defines the inventory boundary and lists cross-cutting non-endpoint branches. F-06-15, AC-06-27/28. Matrix now **100 rows** (94 platform-gated `/admin` + seed + 2 barn-scoped `/admin` + 3 platform-branch product routes) | matrix CSV; `APG-00_ROLES_SCOPES_ACTIONS.md` intro, §2, §4 |
| R-05: AC-06-10 contradicted the retention dry run | **Corrected.** Split into AC-06-10a (money/user/config mutations: 403), 10b (dry run: **200 today**, persists a run row and audit row; SA PA proposed, ADM-041/P01-H), 10c (apply: 403), 10d (mixed customer/platform routes follow the customer branch) | `APG-00_ROLES_SCOPES_ACTIONS.md` §4 |
| R-06: minors target removed guardian/barn access; scope wording | **Corrected.** The guardian and barn branches are preserved unchanged; any restriction applies to the platform branch only. Scope = **effective authorized barn** (`core/auth.py:116`, legacy `primary`; validated `X-Active-Barn` at `core/active_barn.py:48-63`, called at `auth.py:121-122`). A non-member header returns 403 `NOT_A_MEMBER`. Preservation/denial cases AC-06-24…26 | matrix row; F-06-14; §4 |
| R-07: test labels contradictory | **Corrected.** One canonical description: 14 mixed local checks (7 source/document, 4 unit/script, 3 in-process API on a fake DB with mocked audit capture). Not end-to-end, staging, production, MFA or durable-audit proof. Builder and Codex runs kept separate. Manifest, backlog, register and handoff now use the same wording | `APG-00_REVIEW.md` check record |
| R-08: roles | **Corrected** in the working records only. Backlog `ai_implementation_role` / `ai_review_role` (all 52 rows) and register `technical_reviewer` (all 10) now read Claude Code / Codex. Pack unchanged; progress not reset (C-07) | CSVs; decision log C-07 |
| R-09: review identity and current recommendation | **Corrected.** Codex review appended as current (REWORK) and stored with checksums. Claude reviews marked historical. The "only Founder decisions remain" assertion is marked superseded. The reviewed set is committed as `2f5efc6`; the corrected set is identified by the next commit and a document-set hash | `APG-00_REVIEW.md`; this file; commit messages |
| Codex source-precision notes | **Tracked.** The income-identity "counted once" rule needs a join/precedence rule and fixtures before publication (D-01, open). R-12 is marked memory-sourced and not release authority; R-13's breadth is marked provisional | `APG-00_ENTITY_MAP.md` §3; decision log R-12, R-13 |

## Builder completion handoff (plan Section 13 template)

```text
Gate / task / packet / section review IDs:
  APG-00 / ADM-001, ADM-006, ADM-007, ADM-010 / P00 rev 2 /
  RV-01, RV-02, RV-04, RV-05, RV-07, RV-10, RV-11, RV-08
In-scope capability; excluded or still-disabled capability:
  Design and baseline deliverables only. No application behaviour change.
  All admin capabilities unchanged. One test allowlist line added (below).
Repository, baseline SHA, integrated SHA and environment:
  rianray2012-coder/EquineSync-V5; source baseline b4ee8ef; reviewed docs
  2f5efc6; corrections = next commit on claude/admin-portal-apg-00; not
  merged; environment: source inspection plus the local check runs below.
Provider mode / app platform / relevant configuration version:
  none exercised.
Prerequisite gate records and task dependencies:
  APG-00 has no prerequisite gate; ADM-006/007 after ADM-001; ADM-010
  after ADM-001 and ADM-006 (unchanged, acyclic; confirmed by Codex).
Changed files and schema/migration impact:
  docs/admin_portal/* (corrections); docs/admin_portal/reviews/codex_2026-10-13/*
  (new); backend/tests/test_service_register_and_stead.py (one allowlist
  entry for the byte-exact Codex evidence JSON, per the established practice
  that any doc naming the mascot is allowlisted in the same change). No
  schema or migration impact.
Tests/checks passed, failed, not run or stale:
  - Two test modules (14 mixed local checks; see APG-00_REVIEW.md):
    builder run C on the corrected set is recorded in the PR description
    and the commit message.
  - Not run: application suites (not affected by prose corrections, per
    Codex); end-to-end, staging, production, MFA, durable-audit.
Rollback/compensation; known findings; unresolved decisions:
  Rollback = revert the corrections commit. Findings F-06-1…15, E-07-1…8.
  Decisions open: D-01…D-14 except where marked prepared/recorded.
What was deployed, if anything: nothing.
Recommended next dependency-ready packet:
  Codex re-review of P00 rev 2. In parallel, under the recorded narrow basis
  (D-07 confirms or withdraws it): build P01-A rev 2 on its own branch.
```

## Task acceptance status (builder's assessment; not a review result)

| Task | Acceptance criterion | Status | Evidence / gap |
|---|---|---|---|
| ADM-001 | Map source SHA to each deployed surface | Met for API + web (prod, staging). Native shells **N/A** under D-13 (accepted: web-only admin); identities unknown | Manifest §2 |
| ADM-001 | Classify each admin route present/partial/proposed | Met: 18 portal pages (13 present / 4 partial / 1 placeholder) plus the login page (partial); 100 matrix rows with a stated inventory boundary | Matrix CSV; ROLES intro |
| ADM-001 | Distinguish test/provider/live evidence | Met; check record labels local mixed checks | Manifest §2, §4; REVIEW check record |
| ADM-001 | Record unrelated working changes | Met | Manifest §3 |
| ADM-001 | One canonical handoff and isolated AI ownership | Met; roles Claude Code / Codex | this file; Manifest §6 |
| ADM-006 | Matrix covers direct API/record/export, distinguishes customer roles | Met for API and export; mixed customer/platform routes are separated (AC-06-10d, R-06 branches). Record-level scoping noted per surface | Matrix; ROLES §2, §4 |
| ADM-006 | Founder-only initial provisioning recorded | Met from decision record (R-03); live holder read not performed | ROLES §1 |
| ADM-006 | Allow and deny acceptance fixtures defined | Met: AC-06-01…28 (10 split a–d) | ROLES §4; FIXTURES §2 |
| ADM-007 | Entities distinct | Met | ENTITY §1–3 |
| ADM-007 | No duplicate account counts | Met for standalone and multi-barn people. Multi-facility organisations not supported (D-01b). Income-identity linkage unresolved (D-01) | ENTITY §3 |
| ADM-007 | Test/synthetic/internal flags defined | PROPOSED `population` (D-01c); provenance is a separate field (R-02) | ENTITY §4 |
| ADM-010 | Founder accepts scenario scope and named outcomes | **Accepted** (D-11, 13 Oct 2026) | FIXTURES §1; DECISION LOG §A2 |
| ADM-010 | Critical-action policy decisions tracked | Met (D-04, D-05, D-08, D-14) | DECISION LOG |
| ADM-010 | No fixture contains real private data | Met by rule; definitions only | FIXTURES §2 |
| ADM-010 | Reviewable packets with Founder acceptance | Met: P01-A (rev 2, full), P01-B…H, P03-GRANT | FIXTURES §3 |

## Frontend inventory summary (ADM-001)

Present (13): Dashboard, Users, Platform Roles, Facilities, Horses, Subscriptions, Billing, Support, Alerts, Reports, Audit Logs, Features, Monitoring Proof (utility, no sidebar entry). Partial (4): Approvals (100 cap, no paging), Integrations (4 fixed, configuration-derived health), Settings (read-only flags), Assist (raw JSON view). The login page, outside the 18, is also partial (no MFA challenge, ignores `?redirect=`). Placeholder (1): Permissions. There are no frontend tests for AdminLogin, AdminLayout or the mutation drawers.

## Next actions

1. **Codex:** review this records delta (D-21; the #418 merge record; N-418-01/02; the #418 approval pack; D-03 / D-06 / D-08 accepted with amendments; R-419-01 and N-419-01 applied; the #419 rework pack) and P01-E (#420) at its head; auto-merge is armed only after each review and GitHub approval.
2. **Founder:** D-03 is decided (accepted with amendments, 15 Oct); P01-D's implementation and acceptance are pending, and D-02 (permission policy) stays a separate decision. Any future test needing the operator's role is a separate decision per D-16.
3. **Claude Code:** D-08, D-06 and D-03 were accepted with amendments on 15 Oct (rows above; implementation authority only). Build in the Founder's accepted order: **P01-E** (ADM-005, D-08) → **P01-F** (ADM-008, D-06; revise the §2 fixtures first) → **P01-D** (ADM-003 part 2, D-03); each on a fresh branch from `main`, auto-merge off until Codex reviews the resulting head; unresolved route classifications stay explicit in the packet. P01-H still waits on D-02.
4. **Decisions still open, each attached to its dependent work:** D-02 → P01-H; D-01 / D-01b / D-01c → trusted metric publication; D-14 → P03-GRANT (deferred); D-04, D-05, D-09 → their later packets.

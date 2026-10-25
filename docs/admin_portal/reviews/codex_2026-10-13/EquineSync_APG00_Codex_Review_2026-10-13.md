# EquineSync APG-00 — Codex review

Reviewed 13 October 2026. **Recommendation: REWORK.** This is the assigned Codex technical review of Claude Code's APG-00 handoff. Founder acceptance remains unrecorded. The corrections below concern the design, acceptance cases and evidence records; they do not require completing APG-01 implementation before APG-00 can pass.

Claude Code remains the implementation builder and owns corrections. Codex reviewed without editing the repository, committing, deploying, querying production customer data or sending customer messages.

## Reviewed identity and evidence

- Worktree: `/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00`.
- Branch: `claude/admin-portal-apg-00`.
- Source baseline: `b4ee8ef212037ed97bfa741d1f0578bac00e7444`.
- Change: untracked `docs/admin_portal/` only. The source baseline SHA does not itself contain these documents.
- Reviewed document-set SHA-256: `a5fca9adc5d31b8a121f9f203177b079bb3d3f6a309cc005607e3a45675b7c37`. Computed from the sorted relative-path/content-hash map; individual hashes are in the companion evidence JSON. The document set was unchanged between capture and the review's final check.
- Controlling assignment: plan Revision 3.1 — Claude Code builds; Codex reviews. The builder's preserved Revision 3 pack is valid historical input and should remain unchanged.

Verified: 52 working backlog rows, ten gate rows, 99 route-matrix rows, all five archived-pack file checksums, and unchanged task dependencies/gate assignments against the preserved pack. Task dependencies are acyclic. The existing monthly, six-month, annual and half-up arithmetic examples are correct; the inclusion rules still need R-02 below.

GitHub reports successful builds for production `45e02eed032ecaa13a94bc1e5cfb943b282f6955` and staging `b4ee8ef212037ed97bfa741d1f0578bac00e7444`. The cited [production Actions run](https://github.com/rianray2012-coder/EquineSync-V5/actions/runs/38373025112), [staging Actions run](https://github.com/rianray2012-coder/EquineSync-V5/actions/runs/38379850632), and their Vercel commit-status records match the manifest. Remote branch identities also matched when checked. This verifies pipeline records, not current live admin behavior. The recorded Render deployment ID was not independently rechecked in provider logs.

Codex reproduced **14/14 passing checks** from the same two test modules in an isolated offline run, with shared `conftest` startup disabled, fake-database handler tests, no provider credentials and no real database connection. This was a deliberately different environment from the builder's local-Mongo run. It verifies the selected source/document/unit/in-process checks; it is not an end-to-end, staging, production, MFA, durable-audit or repaired-Assist test result.

## Required corrections before a new readiness recommendation

### R-01 — P2: P01-A omits user queries from its query-level protection

**Location:** [PACKET_P01-A_ADM-002.md:34](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/docs/admin_portal/PACKET_P01-A_ADM-002.md:34).

The packet applies an explicit user projection to `account_view`, but does not include the full user-document reads in Assist search, horse trainer lookup and facility-member lookup. Those paths fetch the documents before selecting output fields: [platform_assist.py:129](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/backend/core/platform_assist.py:129), [line 196](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/backend/core/platform_assist.py:196), and [line 227](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/backend/core/platform_assist.py:227).

This conflicts with the packet's SR-01 requirement to exclude secrets at the query. Output filtering and a response without sentinels do not prove that secrets were never fetched.

**Correction and review evidence:** enumerate every Assist user query, specify valid projections that omit secret fields, and test query arguments as well as response/log sentinels for account, search, horse and facility views. Preserve the already projected owner lookup. Keep ticket linkage, permission changes and audit durability in their separate packets. This is a correction to the proposed repair scope, not a new claim of a live leak through every listed path.

### R-02 — P2: Metric fixtures simultaneously require exclusion and inclusion

**Locations:** [APG-00_FIXTURES.md:28](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/docs/admin_portal/APG-00_FIXTURES.md:28), [line 65](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/docs/admin_portal/APG-00_FIXTURES.md:65), and [APG-00_ENTITY_MAP.md:80](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/docs/admin_portal/APG-00_ENTITY_MAP.md:80).

Every fixture is classified `population: synthetic` with a seed marker, and the proposed eligibility rule excludes that population. Several subscription fixtures nevertheless say they must contribute to MRR. No isolated harness or distinction between fixture provenance and simulated customer eligibility resolves the contradiction. The missing-amount row also lacks a concrete catalog plan/price and numeric expected value.

**Correction and review evidence:** separate synthetic fixture provenance from the customer eligibility being simulated inside an isolated test harness. Keep normal operational exclusion rules intact and add explicit exclusion tests. Specify plan, cycle, currency, price and numeric expectation for the fallback row; calculate the full expected totals independently. The four explicit eligible numeric examples sum to **47,490 cents** before the unspecified fallback. Do not introduce a production option that includes synthetic customers merely to make tests pass.

### R-03 — P2: The first scenario promises grant restoration outside ADM-017's scope

**Locations:** [APG-00_FIXTURES.md:15](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/docs/admin_portal/APG-00_FIXTURES.md:15) and [line 20](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/docs/admin_portal/APG-00_FIXTURES.md:20).

These passages assign restoring a revoked horse-ledger grant to APG-03 / ADM-016–017. ADM-017 covers bounded verification, invitation and session recovery; WF-6 explicitly excludes grants. ADM-016 provides action controls, not authority to restore a grant.

**Correction and review evidence:** retain the read-only diagnosis scenario and mark restoration unavailable pending a separately scoped grant-policy/action packet. Do not extend the account-recovery task implicitly. Check that the workflow, backlog and decision log now promise the same behavior.

### R-04 — P2: The platform-capability inventory misses Today Pulse

**Location:** [APG-00_ROLES_SCOPES_ACTIONS.md:5](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/docs/admin_portal/APG-00_ROLES_SCOPES_ACTIONS.md:5) and the route-matrix CSV.

`GET /api/pulse/today` is missing. Recognized platform roles enter a platform branch that returns global counts: [pulse.py:346](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/backend/routes/pulse.py:346), with queries at [line 167](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/backend/routes/pulse.py:167) and the endpoint at [line 387](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/backend/routes/pulse.py:387). The matrix already includes other product endpoints where platform roles alter behavior.

**Correction and review evidence:** add its current/proposed role and scope behavior, audit status, owner and acceptance cases, or provide an explicit justified inventory boundary. Reconcile row counts across the documents. This finding identifies incomplete coverage; it does not establish an unauthorized data exposure.

### R-05 — P2: The auditor acceptance oracle contradicts the retention dry run

**Location:** [APG-00_ROLES_SCOPES_ACTIONS.md:67](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/docs/admin_portal/APG-00_ROLES_SCOPES_ACTIONS.md:67).

AC-06-10 predicts a current 403 for every POST/PATCH/PUT by the auditor. However, `POST /api/admin/retention/run` with `apply:false` allows any platform role, which the matrix itself records. See [retention.py:71](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/backend/routes/retention.py:71). This dry run also saves a run record at [core/retention.py:488](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/backend/core/retention.py:488).

**Correction and review evidence:** separate current dry-run behavior from the proposed restriction, identify its owning policy/implementation task, and scope the acceptance cases to particular platform operations. A blanket HTTP-method rule is not a faithful baseline, especially for mixed customer/platform routes.

### R-06 — P2: The minors-route target can remove legitimate customer access

**Location:** [APG-00_ROUTE_ROLE_ACTION_MATRIX.csv:99](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/docs/admin_portal/APG-00_ROUTE_ROLE_ACTION_MATRIX.csv:99).

The current policy includes guardian, authorized barn and platform branches, but the proposed target lists only `SA PA SUP (case-linked)`. Taken literally, implementing that target would remove legitimate guardian and barn access.

**Correction and review evidence:** preserve the guardian and authorized barn branches explicitly and apply any new platform restriction only to the platform branch. Add preservation and denial cases. Synchronize F-06-14's scope in the CSV and narrative: it is the **effective authorized barn**, including an authorized active-barn selection and the legacy `primary` fallback, not unconditionally the home barn. See [core/auth.py:114](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/backend/core/auth.py:114), [active_barn.py:48](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/backend/core/active_barn.py:48), and [minor_contact_restrictions.py:163](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/backend/core/minor_contact_restrictions.py:163). The code supports “no arbitrary cross-barn selector”; it does not support the unqualified home-barn-only wording.

### R-07 — P2: Test and environment labels contradict the evidence

**Locations:** [HANDOFF.md:35](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/docs/admin_portal/HANDOFF.md:35), [APG-00_BASELINE_MANIFEST.md:47](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/docs/admin_portal/APG-00_BASELINE_MANIFEST.md:47), [APG_BACKLOG.csv:2](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/docs/admin_portal/APG_BACKLOG.csv:2), and [APG-00_REVIEW.md:25](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/docs/admin_portal/APG-00_REVIEW.md:25).

The backlog says no tests ran; the handoff/manifest call the run only document guards with no application behavior. The listed tests exercise signup/register, portal authorization and holder-list API behavior using in-process clients and fake databases, alongside source/document and script checks.

**Correction and review evidence:** use consistent descriptions of the 14 local mixed checks, with exact commands and environments. Distinguish mocked audit capture from persisted audit proof and local behavior from live workflows. Preserve the builder's result and this Codex result as separate runs. The corrected account should still state that end-to-end, staging and production admin behavior were not verified.

## Review-record corrections required with the handoff

### R-08 — Record the assigned roles without resetting work

The working backlog still says the roles are interchangeable, and the gate register names a generic AI reviewer. Update the working records to Claude Code builder / Codex reviewer, referencing Revision 3.1 and the Founder's assignment. Preserve the original pack and the historical Claude reviews as historical evidence. They are useful reviews, but they do not replace the assigned Codex review.

### R-09 — Identify the revised review packet and its current recommendation

The source SHA alone does not identify the untracked documents. Use a document commit or a complete content-hash snapshot for the next handoff. This review's companion JSON supplies a snapshot of the documents just reviewed; later edits require a new identity. Append this Codex review, mark the current recommendation REWORK, and replace assertions that “only Founder decisions remain.” Keep historical recommendations intact. A commit is one option, not a prerequisite for reviewing a properly identified uncommitted packet.

## Founder decisions and work that can continue

| Item | Codex guidance |
|---|---|
| D-11 — scope acceptance | Do not accept the current text as written. Correct R-01–R-09, then present the corrected read-only scenario and evidence for focused review and acceptance. |
| D-13 — web-only admin scope | Recommend an explicit web-browser scope for the initial Founder portal. Native build identities can remain outside that bounded acceptance, recorded as unknown. This does not mean native access is disabled, verified safe or irrelevant to regression analysis for shared code. No new native implementation is required merely to accept the design scope. |
| D-07 — urgent Assist repair | Prioritize the corrected P01-A as the plan already directs immediate secret-exposure repair. Document the narrow early-start basis, available ADM-001 source evidence and local test scope. Do not describe the entire APG-00 gate as passed or use this as merge/deployment authority. A gate exception must rely on the existing immediate-repair instruction or an explicit Founder decision, not silence. |
| D-12 — canonical documents | Preparing a reviewable document commit/PR is ordinary implementation handoff work. Keep preparation separate from merge/promotion authority. The reason “you did not specifically ask me to commit” alone should not hold up preparing a concrete reviewable change under existing build instructions. |
| Other policy choices | D-01/D-02/D-03/D-06/D-08 remain attached to the packets that actually depend on them. Do not turn them into blanket blockers to unrelated work. |

Two additional source-precision items can remain tracked without blocking the isolated Assist repair. The entity map's claim that a subscription identity and practice income identity are counted once needs an explicit join/precedence rule and representative fixtures before that metric is published; D-01 can retain it as unresolved. The memory-sourced parts of R-12 and the unsupported breadth of R-13 need authoritative references before being used as release authority or proof that an integration does not exist.

## Required next handoff

Claude Code should correct the documents and packet, record R-01–R-09 dispositions, and return the changed-file list/diff, new document identity, synchronized working CSVs, actual check results and remaining Founder decisions. Codex will review the changed scope. Preserve the verified source findings and useful work already completed. Do not rerun unrelated application suites merely to correct prose; run the applicable documentation guards and any checks affected by the corrections.

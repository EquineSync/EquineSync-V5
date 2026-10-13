# EquineSync Admin build: handoff (read first, update last)

**Active writer:** Claude Code builder session, worktree `.claude/worktrees/admin-apg00`, branch `claude/admin-portal-apg-00` (docs only).
**Current gate / task / packet:** APG-00 / ADM-001, ADM-006, ADM-007, ADM-010 / P00 (baseline and scope).
**Baseline:** `b4ee8ef` (`origin/main`, 13 Oct 2026; re-pinned from `fcf03c3` after review F2, no cited file changed). Production `45e02ee` (code = `2f86de3`). Staging `b4ee8ef`.
**Review state:** Review 1 = REWORK; Review 2 = READY_FOR_FOUNDER_ACCEPTANCE (F1, F2, F4–F8 resolved; F3 open by design pending D-13 or shell input; N1–N5 wording fixed). See `APG-00_REVIEW.md`.
**Canonical records:** `APG_BACKLOG.csv`, `APG_GATE_REGISTER.csv`, `APG_DECISION_LOG.md` in this folder. The dated pack is in `pack_2026-10-13/` (unchanged; `shasum -a 256 -c SHA256SUMS.txt` there).

## Builder completion handoff (plan Section 13 template)

```text
Gate / task / packet / section review IDs:
  APG-00 / ADM-001, ADM-006, ADM-007, ADM-010 / P00 /
  RV-01, RV-02, RV-04, RV-05, RV-07, RV-10, RV-11, RV-08
In-scope capability; excluded or still-disabled capability:
  Design and baseline deliverables only. No application code, schema,
  provider, data or deployment change. All admin capabilities unchanged.
Repository, baseline SHA, integrated SHA and environment:
  rianray2012-coder/EquineSync-V5; baseline b4ee8ef; integrated: none (docs
  not yet committed; D-12); environment: source inspection only.
Provider mode / app platform / relevant configuration version:
  none exercised.
Prerequisite gate records and task dependencies:
  APG-00 has no prerequisite gate. ADM-001 first; ADM-006 and ADM-007 used
  ADM-001's baseline; ADM-010 used ADM-001 and ADM-006.
Changed files and schema/migration impact:
  docs/admin_portal/* (new). No schema or migration impact.
Acceptance criterion -> check -> expected -> actual -> evidence:
  see "Task acceptance status" below.
Tests/checks passed, failed, not run or stale:
  - Pack integrity: shasum -c → 5/5 OK (original and repo copy).
  - Source revalidation of S2–S13 at fcf03c3 → all CONFIRMED (read-only).
  - Matrix CSV: 99 rows (94 platform-gated /admin + 5 context rows); portal subset 36 GET / 10 POST / 1 PATCH = route lock.
  - Working CSV diff vs pack: IDs identical; only APG-00 rows changed.
  - Application tests: NOT RUN (not required for a design gate; none of the
    APG-00 acceptance criteria call for runtime evidence).
  - Repository doc guards (mascot-name guard and retired-lexicon guard):
    first run FAILED on this file's own wording; wording fixed; rerun result
    recorded in APG-00_REVIEW.md (test_service_register_and_stead.py,
    test_platform_role_isolation.py; local Mongo, worktree, b4ee8ef + docs: 14/14 PASS).
Persisted state and audit proof: none (no runtime action).
Rollback/compensation; known findings; unresolved decisions:
  Rollback = delete docs/admin_portal/. Findings F-06-1…14, E-07-1…8.
  Decisions D-01…D-13 open (APG_DECISION_LOG.md §B).
What was deployed, if anything: nothing.
Recommended next dependency-ready packet:
  P01-A (ADM-002 Assist secret repair), now under D-07 or after APG-00 PASS.
```

## Task acceptance status (builder's assessment; not a review result)

| Task | Acceptance criterion | Status | Evidence / gap |
|---|---|---|---|
| ADM-001 | Map source SHA to each deployed surface | Met for API + web (prod, staging). **Native shells BLOCKED**: build→commit not recorded; Founder input or D-13 (web-only admin) | Manifest §2 |
| ADM-001 | Classify each admin route present/partial/proposed | Met: 18 portal pages (13 present / 4 partial / 1 placeholder) plus the login page (partial); 99 matrix rows (94 platform-gated `/admin` endpoints + 5 context rows); proposed APIs listed in plan §7 remain "proposed" | Matrix CSV; ROLES doc; frontend summary below |
| ADM-001 | Distinguish test/provider/live evidence | Met: evidence-limits paragraph; no live claims | Manifest §2, §4 |
| ADM-001 | Record unrelated working changes | Met | Manifest §3 |
| ADM-001 | One canonical handoff and isolated AI ownership | Met in draft; landing depends on D-12 | Manifest §6; this file |
| ADM-006 | Matrix covers direct API/record/export, distinguishes customer roles | Met for API and export (99 rows, export.csv row). **Record-level scoping is noted per surface but not exhaustively enumerated per field** (BA audit scope, alerts keys) | Matrix; ROLES §2 |
| ADM-006 | Founder-only initial provisioning recorded | Met from decision record (R-03); **live holder read not performed** | ROLES §1 |
| ADM-006 | Allow and deny acceptance fixtures defined | Met: AC-06-01…23 with fixtures | ROLES §4; FIXTURES §2 |
| ADM-007 | User/account/facility/practice/horse/subscription distinct | Met | ENTITY §1–3 |
| ADM-007 | Multi-facility and standalone customers map without duplicates | Met for standalone and multi-barn people; multi-facility organisation recorded as **not supported** (D-01b) | ENTITY §3 scenarios |
| ADM-007 | Test/synthetic/internal flags defined | Defined as PROPOSED `population` (D-01c) with derived-exclusion fallback | ENTITY §4 |
| ADM-010 | Founder accepts scenario scope and named outcomes | **Pending Founder (D-11)** | FIXTURES §1 |
| ADM-010 | Critical-action policy decisions tracked | Met (D-04, D-05, D-08) | DECISION LOG |
| ADM-010 | No fixture contains real private data | Met by rule; fixtures are definitions only (nothing created) | FIXTURES §2 |
| ADM-010 | Split into reviewable packets with Founder acceptance | Met: P01-A…H; P01-A written in full | FIXTURES §3; PACKET_P01-A |

## APG-00 checklist application (builder self-check; the independent review is recorded separately)

| RV | Check | Result |
|---|---|---|
| RV-01 | Founder problem, first read-only slice, later mutations, employee boundary restated; no hire/AI-speed assumption | Done (FIXTURES §1; no dates or speed claims) |
| RV-02 | SHA, working changes, environment, provider mode confirmed; dated findings reproduced at source level; presence vs running behaviour vs deployment distinguished | Done; running behaviour not exercised (stated) |
| RV-04 | Action-policy matrix with actor/scope/purpose; sole-operator limits reviewed | Matrix + D-05; preview/version/idempotency are ADM-016 (APG-03) |
| RV-05 | Entity dedup, exclusions; expectations independent of code | Entity scenarios + MRR fixture expected values computed independently |
| RV-07 | Reuse of policy/domain code; tenant filters; server-only secrets | Findings F-06-2/3, S3/S4 recorded; no design copies policy |
| RV-10 | Decisions with authority vs needing a decision; blocks only dependent work | DECISION LOG A/B |
| RV-11 | Source pointers followed; historical observations kept as dated evidence; no secrets in evidence | Done; no secret values copied |
| RV-08 | Raw evidence before conclusion; dependencies; no conflicting writers; clear handoff | One writer; reviewer session separate |

## Frontend inventory summary (ADM-001)

Present (13): Dashboard, Users, Platform Roles, Facilities, Horses, Subscriptions, Billing, Support, Alerts, Reports, Audit Logs, Features, Monitoring Proof (utility, no sidebar entry). Partial (4): Approvals (100 cap, no paging), Integrations (4 fixed, configuration-derived health), Settings (read-only flags), Assist (raw JSON view). The login page, outside the 18, is also partial (no MFA challenge, ignores `?redirect=`). Placeholder (1): Permissions. There are no frontend tests for AdminLogin, AdminLayout or the mutation drawers.

## Next actions

1. Technical review complete (Review 2 READY_FOR_FOUNDER_ACCEPTANCE); gate closure now depends only on Founder decisions D-11 and D-13 (or shell input) and recorded acceptance.
2. Founder: D-07 (start P01-A), D-11 (accept APG-00 scope), D-13 (web-only admin surface, or supply shell build→commit), D-12 (land the records); then D-01/D-02/D-03/D-06/D-08 before their APG-01 packets.
3. On D-07 = yes: open worktree `claude/admin-portal-p01a` and build P01-A.

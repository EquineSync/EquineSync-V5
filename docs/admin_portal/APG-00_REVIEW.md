# APG-00 technical review record

Any AI review here is technical review only. **It is not a second human approver, not Founder acceptance and not release authorization.**

**Assigned roles (from 13 Oct 2026):** Claude Code is the builder; Codex is the reviewer. This follows the Founder's assignment in the builder session on 13 Oct 2026, which Codex cites as plan Revision 3.1. The Revision 3.1 text was not given to the builder and is not in this repository; the preserved Revision 3 pack is unchanged. Reviews 1 and 2 below were Claude Code self-review sessions, made before the assignment. They are kept as **historical** evidence and do not replace the assigned Codex review.

## Current recommendation: READY_FOR_FOUNDER_ACCEPTANCE (Codex re-review, 13 Oct 2026)

| Item | Value |
|---|---|
| Reviewer | Codex (assigned reviewer); no repository changes, approvals, merges or comments |
| Reviewed identity | commit `efe7ab1bd098b4b1f4deabd58bedeb79a2a13819` (PR #399); correction diff `2f5efc6..efe7ab1`; application baseline `b4ee8ef`; corrected document set (24 files) SHA-256 `bfb2d49d85d29b07bf64c380199f2dd982dd6f46efdbe691f2a76351bfb8fe4f`, recomputed by Codex from committed contents |
| Recommendation | **READY_FOR_FOUNDER_ACCEPTANCE**. R-01…R-09 are resolved (R-07 substantively). Two non-blocking wording notes: N-01 and N-02 |
| Codex check run | 14 passed, 0 failed (isolated offline, shared `conftest` disabled, fake DB, no credentials); separate from builder run C |
| Other Codex checks | pack 5/5; stored Codex review 5/5; evidence JSON byte-identical; IDs/criteria/dependencies/gates unchanged; matrix 100 unique rows; the one test change is an exact allowlist addition; six PR checks green at `efe7ab1` (a green known-failure gate does not mean every backend test passed) |
| Limits | No end-to-end, staging, production, MFA, durable-audit or repaired-Assist behaviour verified. Not Founder acceptance, GitHub approval, merge or deployment authority |
| Stored copies | `reviews/codex_rereview_efe7ab1_2026-10-13/` (review, evidence JSON, checks XML, follow-up; Codex's own `SHA256SUMS.txt`, 4/4 OK) |

### Revision 3 (this record update): N-01, N-02 and impact

| Note | Change | Impact assessment |
|---|---|---|
| N-01 | FIXTURES §2 and HANDOFF: 52,488 is now described as "applying the current helper's half-to-even rounding to this proposed eligible cohort", a controlled calculation, not an existing dashboard's output | Wording only. No number, rule, fixture, acceptance case or dependency changed |
| N-02 | `verified_environment` on ADM-001/006/007/010 and APG-00: "No deployed runtime environment exercised; local test environments and runs recorded in APG-00_REVIEW.md." | Wording only, consistent with the canonical check record |
| Records | This section; the re-review pack is stored; technical-review fields updated; HANDOFF state updated | Review-record update; no design content changed |

Per Codex, these notes do not reopen the resolved design findings. The rev 3 commit message records the new document-set hash. The checks rerun on rev 3 are the two focused modules (the guards scan these docs), recorded in the commit message.

## Historical: Codex review 1, REWORK (13 Oct 2026)

| Item | Value |
|---|---|
| Reviewer | Codex (assigned reviewer); no repository edits, commits, deployments, production data or messages |
| Reviewed identity | source baseline `b4ee8ef`; document set SHA-256 `a5fca9adc5d31b8a121f9f203177b079bb3d3f6a309cc005607e3a45675b7c37` (18 files). The builder recomputed it with Codex's method and got the same value, and committed exactly that set as `2f5efc6` |
| Recommendation | **REWORK**: findings R-01…R-09 |
| Codex check run | 14/14 PASS of the same two modules, run in isolation and offline (shared `conftest` app startup disabled, fake-database handler tests, no provider credentials, no real database), 2026-10-13T12:01:50Z |
| Stored copies | `reviews/codex_2026-10-13/` (review, evidence JSON, check logs, follow-up; `SHA256SUMS.txt`) |

Dispositions of R-01…R-09 are in `HANDOFF.md` ("Codex review dispositions"). *Superseded by the re-review above, which resolved them.*

## Check record (canonical description of the 14 checks; R-07)

The two modules hold **14 mixed local checks**:

| Kind | Count | Tests |
|---|---|---|
| Source/document scans | 7 | register R2/Atlas/Supabase; retention table and SLAs; RF14 register pointers; supersession note; no mascot component in the repository; no route sets/accepts/copies `platform_role` (scan of `backend/routes` and the bootstrap script); retired-lexicon scan |
| Unit / script tests | 4 | accession record byte-exact (`tmp_path`); accession CLI subprocess; bootstrap script refuses an unknown role (subprocess, before any DB access); section-map constants plus frontend source mirrors |
| In-process API behaviour (FastAPI `TestClient`, **fake database**) | 3 | public sign-up ignores `platform_role` (signup/register, `_FakeDB`); Barn Admin refused by the portal with a denial audit; holders page for SA and AUD, refused for other roles |

**What they are not.** The denial and read audits in these tests are captured by **monkeypatching** `core.audit.record` / `record_denial`. That is *mocked audit capture, not persisted-audit proof*. None of the checks is an end-to-end, staging, production, MFA, durable-audit or repaired-Assist test. **Deployed admin workflows were not verified.**

| Run | Environment | Command | Result |
|---|---|---|---|
| Builder run A | worktree at `fcf03c3` + docs; shared `conftest` app startup against local `mongod` 27017, `DB_NAME=equinesync_test` | `python -m pytest backend/tests/test_service_register_and_stead.py backend/tests/test_platform_role_isolation.py -q -p no:cacheprovider` | 12 passed, 2 FAILED (guards matched HANDOFF wording) |
| Builder run B | worktree at `b4ee8ef` + docs (set `a5fca9ad`), same environment | same, with `-rA` | 14 passed (2026-10-13T10:07:31Z) |
| Codex run | isolated offline, no shared `conftest` startup, fake DB, no credentials | per `reviews/codex_2026-10-13/…_Evidence_….json` | 14 passed (2026-10-13T12:01:50Z) |
| Builder run C | corrected set `efe7ab1` (`bfb2d49d…`); same environment as run B | same, with `-rA` | 14 passed (2026-10-13T12:32:10Z; commit message of `efe7ab1`) |
| Codex re-review run | `efe7ab1`; isolated offline, no shared `conftest` startup, fake DB, no credentials | per `reviews/codex_rereview_efe7ab1_2026-10-13/…_Evidence_….json` | 14 passed, 0 failed |
| Builder run D | rev 3 wording/record set; same environment as run B | same | recorded in the rev 3 commit message |

## Historical: Claude Code self-review sessions (before the reviewer assignment)


### Review 1 (historical): 13 Oct 2026

- Reviewer: a fresh Claude Code review session (read-only), using the plan's Section 13 reviewer prompt and RV-01/02/04/05/07/08/10/11.
- Reviewed: the uncommitted `docs/admin_portal/*` on worktree `claude/admin-portal-apg-00` at base `fcf03c3`.
- Process note from the reviewer: it ran one `git fetch --dry-run` (no refs changed). No tests, app, production or external service was used.
- **Recommendation: REWORK.**

| Finding | Severity | Resolution (builder, same day) | Status |
|---|---|---|---|
| F1: HANDOFF cited this file before it existed; test statements inconsistent across HANDOFF, manifest and register | blocking | This file created with raw results (below); manifest §4, HANDOFF and register `test_status` aligned: application tests not run; doc-guard tests run | Resolved; awaiting re-review |
| F2: baseline moved (`origin/main` `b4ee8ef`); cutover row 73 statement stale | should-fix | Re-pinned to `b4ee8ef`; drift files listed; every cited path checked unchanged with `git diff --quiet fcf03c3 b4ee8ef`; row 73 statement corrected; staging re-mapped to `b4ee8ef` (run `38379850632`, Vercel `aoan5cae5…`) | Resolved; awaiting re-review |
| F3: native shells not mapped (no conditional pass) | blocking for PASS | Shell row marked **BLOCKED (owner Founder)** with the exact needed input; alternative decision D-13 (admin surface is web-only, which makes the row N/A) | **Open (Founder input or D-13)** |
| F4: personal email addresses in ROLES and DECISION LOG | should-fix | Replaced with role descriptors; remaining matches are wildcard patterns only | Resolved |
| F5: matrix inclusion inconsistent; 4 routes missing | minor | 4 rows added (2 barn-scoped `/admin` routes, 2 platform-gated routes outside `/admin`); count wording corrected (99 rows = 94 platform-gated `/admin` + seed + 2 barn-scoped + 2 outside `/admin`); new finding F-06-14 (platform read of minors' contact restrictions) | Resolved |
| F6: SR-05 omitted | should-fix | Added as R-06b; D-01c now names SR-04 and SR-05 | Resolved |
| F7: no exact .5 rounding fixture | minor | `FX-S-HALF` added (74991/6 = 12498.5 → half-up 12499; current `round()` gives 12498) | Resolved |
| F8: wrong derivation citation; unused random-id generator unmentioned | minor | Corrected to `account_context.py:87-94` / `account_memberships.py:64-76`; generator at `:53-61` noted | Resolved |

### Raw check results for builder run B (historical)

**Two test modules (14 mixed checks; see the canonical check record above).** Worktree `admin-apg00`, HEAD `b4ee8ef212037ed97bfa741d1f0578bac00e7444` plus uncommitted `docs/admin_portal/`. Local `mongod` on 27017; `DB_NAME=equinesync_test`. Run at 2026-10-13T10:07:31Z.
Command: `python -m pytest backend/tests/test_service_register_and_stead.py backend/tests/test_platform_role_isolation.py -q -p no:cacheprovider -rA`

```text
PASSED test_service_register_and_stead.py::test_register_records_r2_atlas_and_supabase_as_approved_but_unused
PASSED test_service_register_and_stead.py::test_register_carries_the_decided_retention_table_and_slas
PASSED test_service_register_and_stead.py::test_rf14_reads_the_register_and_the_decision_docs_point_to_it
PASSED test_service_register_and_stead.py::test_stead_note_records_supersession_until_an_accession_exists
PASSED test_service_register_and_stead.py::test_repository_holds_no_stead_component
PASSED test_service_register_and_stead.py::test_accession_record_is_byte_exact_and_stable
PASSED test_service_register_and_stead.py::test_accession_cli_writes_the_record_and_touches_nothing_else
PASSED test_platform_role_isolation.py::test_public_sign_up_ignores_a_platform_role_in_the_request
PASSED test_platform_role_isolation.py::test_no_route_sets_accepts_or_copies_platform_role
PASSED test_platform_role_isolation.py::test_bootstrap_script_refuses_an_unknown_role_before_touching_the_database
PASSED test_platform_role_isolation.py::test_a_barn_admin_without_a_platform_role_is_refused_by_the_portal_with_an_audit_denial
PASSED test_platform_role_isolation.py::test_the_holders_page_lists_platform_roles_for_super_admin_and_the_auditor
PASSED test_platform_role_isolation.py::test_section_maps_and_sidebar_carry_the_page_for_super_admin_and_the_auditor
PASSED test_platform_role_isolation.py::test_program_admin_is_retired_and_clients_never_see_a_bare_admin
14 passed, 4 warnings in 6.58s
```

The first run (at `fcf03c3` + docs) **failed 2 of 14**: both guards matched `HANDOFF.md`, whose wording named the two guarded terms. The wording was fixed and the run is now green.

**Incidental observation (not evidence of production behaviour).** The same local run logged `ERROR core.audit … audit.record failed (fail-open) action=auth.marketplace_signup`, and the test still passed. This is a local instance of finding S12 (audit fail-open), relevant to ADM-005. Its cause in the test environment was not investigated.

**Other checks:** pack `shasum -a 256 -c` gave 5/5 OK. The matrix CSV parses to 99 rows with 12 fields each. Working backlog/register IDs are identical to the pack, and only APG-00 rows changed.

### Review 2 (historical): 13 Oct 2026 (same Claude session, resumed; read-only, no network)

**Recommendation: READY_FOR_FOUNDER_ACCEPTANCE.** F1, F2 and F4–F8 are RESOLVED, each verified against the files with line references. F3 is OPEN-BY-DESIGN: it is correctly represented as BLOCKED with D-13 as the alternative. The reviewer did not re-run the doc-guard tests; the 14/14 above is the builder's run. No deliverable claims a PASS, acceptance, release authorization or deployment.

New wording items from the Review 1 edits, all fixed by the builder the same day:

| Item | Fix |
|---|---|
| N1: HANDOFF still said "95 endpoints" | now 99 rows (94 + 5) |
| N2: HANDOFF ranges F-06-1…13 and D-01…D-12 | now F-06-1…14 and D-01…D-13 |
| N3: decision log C-01 named `fcf03c3` as the superseding baseline | now `b4ee8ef` (first pinned at `fcf03c3`) |
| N4: manifest said production differs from `main` only in docs | corrected: `main` at `b4ee8ef` is ahead of production by #398 (F-37-1 code); production code = `2f86de3` |
| N5: P01-A branch point | now "at or after `b4ee8ef`" |

The reviewer also verified that F-06-14's open question is answered by `core/minor_contact_restrictions.py:163-167`: the list is limited to the caller's own barn and never includes the reason. F-06-14 is downgraded to Low.

*Superseded:* Review 2 concluded that "gate closure depends only on Founder decisions". The assigned Codex review (above) found R-01…R-09, so that conclusion no longer holds. It is kept here unaltered in substance as a historical record.

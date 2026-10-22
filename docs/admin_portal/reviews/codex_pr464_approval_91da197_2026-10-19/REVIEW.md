# Codex delta review — PR #464 at `91da197`

**Technical verdict: APPROVED at `91da197ae608532c4c6506bb83b94a8ec9462aa8`. Merge readiness: CI HOLD. Keep auto-merge off for now.**

19 October 2026. R-464-01 is resolved; no blocking source finding remains. This is an exact-head technical review of the corrected records, with the previously examined runtime correction verified unchanged. It is not a statement that CI is green or permission to merge through a failed check.

## Identity and scope

| Item | Verified value |
|---|---|
| PR | https://github.com/rianray2012-coder/EquineSync-V5/pull/464 |
| Reviewed head | `91da197ae608532c4c6506bb83b94a8ec9462aa8` |
| Prior REWORK head | `8b340900acf3f64c087393edf41cb282207ceffd` |
| Base and current main at snapshot | `5bccfb62364ec4c9e3d41bde605de7b0a491707a` |
| Reviewed tree | `7b56ee8516d4b0d9f922521e8f199c464e343a0f` |
| Delta | Two authored records files and 26 stored review-pack members; 28 paths total |
| GitHub snapshot | `2026-10-19T14:26:25.833655+00:00`; OPEN, MERGEABLE, BLOCKED, REVIEW_REQUIRED; auto-merge null |

## R-464-01 — resolved

`HANDOFF.md:5` dates the obsolete ADM-008 outstanding clause as historical and gives the current D-23 state. Line 93 now consistently states P01-E part 1 accepted under D-22, ADM-005 in progress, P01-F / ADM-008 complete within D-23's reviewed scope, with ADM-003 part 2 and ADM-005 remaining.

The APG-01 register row changes only `technical_review_status`, `founder_acceptance_status` and `evidence_reference`. It now includes the E/F reviewed and merged identities, D-22 / D-23 packet acceptances and matching evidence directories. ADM-008 remains in `task_ids`; gate state remains IN_PROGRESS, gate test status NOT_RUN, gate technical review not started, gate Founder acceptance NOT_RECORDED and release authorization NOT_RECORDED. No other gate row changes.

D-22 and D-23, the backlog, packet statuses and fixture references agree. The E2 / E3–E6 / H follow-ups remain open; pre-P01-F / webhook rows unknown until operator resync, no backfill, ADM-054, D-06(7)'s publication gate and F-P01F-1 / F-P01F-2 remain explicit. This repair does not broaden either acceptance or close ADM-005.

## Verification

| Check | Result |
|---|---|
| Current-head service-register/doc, route-lock and brand-spelling tests | **25 passed, 0 failed, 0 skipped**; four deprecation warnings |
| Current-source `AppShell.aiEntry.test.jsx`, serial local run | **8 passed** |
| New stored REWORK pack | **25/25 checksums**; all **26 members** byte-identical to resident original |
| Exact-head extraction | All 28 delta files match Git blobs |
| Runtime, tests and existing packet evidence vs prior reviewed head | Byte-unchanged |
| Earlier review archives | 987 existing files unchanged |
| Register and backlog | 10 gates, 54 unique tasks, complete gate membership; BOM and CRLF preserved |
| Authored whitespace | Clean with CRLF allowance; archived review files excluded |

The prior review's 121 focused backend tests, 64 discount controls and 588-input differential remain historical evidence for the unchanged runtime/test bytes; they were not rerun or counted as fresh tests here. The prior runtime correction was approved in substance and had no requested repair. No full local backend/frontend suite or build, live API, Stripe, staging or production operation was run in this delta review. The local focused frontend run used existing local dependencies and differs from GitHub's runner environment.

## CI hold — resolve operationally on the same head

At the captured snapshot, the [frontend component job](https://github.com/rianray2012-coder/EquineSync-V5/actions/runs/39266462578/job/118107912647) is **failed**: 2010 tests passed and one failed. `groom reaches AI Drafts from the actual sidebar and page search` at `frontend/src/components/AppShell.aiEntry.test.jsx:28` timed out waiting for `global-search-unavailable`.

Frontend and workflow trees are identical at base, prior head and this head. Previous-head GitHub CI passed all 2011 tests, and this exact source's focused file passed 8/8 locally. A real 180 ms debounce and the default async wait make timing sensitivity plausible, but **the root cause and flakiness are not established**. A local pass does not clear the failed GitHub result.

The required-check query returned backend collectability (pass), backend non-regression (pending) and frontend build (pass). The component check was not returned by that required-check query; this report does not mislabel it as a confirmed branch-protection requirement. It is nevertheless an unresolved failed check, and the review's merge guidance is to wait for it to pass. Vercel checks passed.

1. Rerun the failed frontend component job for unchanged head `91da197ae608532c4c6506bb83b94a8ec9462aa8`. Retain the result; do not push a speculative source change or suppress the failed test.
2. Wait for the pending required backend non-regression gate and confirm all required checks plus the component rerun pass. If the component job fails again, investigate the async wait before arming; if a source fix is needed, return the new head for review.
3. Recheck head, base/main, mergeability and checks. If these identities remain unchanged and the checks are green, the builder may arm squash auto-merge pinned to the full reviewed SHA; the Founder's GitHub approval comes last. A green rerun on the same source does not itself require another source review. A new commit or changed integration base does.
4. After merge, verify the merged tree equals the reviewed head and record the actual merge SHA.

No GitHub job rerun, review, comment, approval, merge, or other mutation was performed by this review. Store this pack with the next substantive records touch, not a pack-only commit on this approved head.

## Limits

Technical approval does not supply a new Founder acceptance, ADM-005 completion, APG-01 closure, policy enforcement, metric publication, customer-data resync/backfill authority, staging verification or production authorization. The failed CI check remains an operational hold, not a new defect asserted against this records delta.

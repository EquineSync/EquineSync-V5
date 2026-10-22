# G3 handoff: two independently reviewed Admin CI repairs

21 October 2026. Sole implementer: Codex in the existing Admin chat `01a13459-a768-7ac1-8f1c-ebbd84283dbc`, under G3's named-writer amendment. Separate acknowledgments and preflight receipts are included.

| Lease | Draft PR | Immutable head | Parent | Independent review |
|---|---|---|---|---|
| CI-CLOCK-01 | [#477](https://github.com/rianray2012-coder/EquineSync-V5/pull/477) | `045fea2cf8798a12058a50b920b9630504f234ab` | `65b550e8affae2f99d3e55cdf04797b611efa783` | APPROVED, `/root/clock_exact_commit_review` |
| CI-ADMIN-AUDIT-01 | [#478](https://github.com/rianray2012-coder/EquineSync-V5/pull/478) | `37505118a9ff5f75ae371958cf7556226c41ba5d` | `65b550e8affae2f99d3e55cdf04797b611efa783` | APPROVED, `/root/audit_exact_commit_review` |

Both reviews preceded normal pushes. Both PRs are drafts with auto-merge off. No merge, production/staging operation, release, credentials change or PR465 mutation was performed. No competing Claude implementation was resumed.

## Changes and validation

CI-CLOCK-01 adds seven lines to `backend/tests/test_recurring_revenue_p01f.py`. The actual producer is called through a local wrapper defaulting to `NOW_TS`. All 183 original test assertions and fixed expiry expressions remain. Four selected pytest tests pass. An independently repeated source-body probe reproduces the baseline failure after expiry, passes the candidate through simulated 2035, and verifies actual discount behavior one second before, exactly at, and one second after expiry, both unwrapped and through an explicit timestamp passed to the candidate wrapper.

CI-ADMIN-AUDIT-01 changes only `backend/tests/test_barn_platform_fee.py`. `_capture_audit(monkeypatch)` still returns the list, but the proxy is local to the admin billing router and forwards every other audit API. All 26 original test bodies and 170 original test assertions remain. The full module passes 32 cases, including 1/1/2/3 router counts, synthetic completed jobs using real global `record` and `job_pass` with a separate memory sink, refund/checkout isolation, teardown and missing/duplicate/unexpected record rejection. No action-name filter is used. The actual earlier CI third row remains unidentified.

The local runner excludes shared conftest because its automatic fixture starts the application lifespan. It blocks network and child processes; the recorded runs made zero attempts. This is bounded local validation, not full CI. See `LOCAL_VALIDATION.md` and each independent-review folder.

## Fresh CI

- #477: [CI run 39610046712](https://github.com/rianray2012-coder/EquineSync-V5/actions/runs/39610046712).
- #478: [CI run 39610154120](https://github.com/rianray2012-coder/EquineSync-V5/actions/runs/39610154120).

Fresh CI completed after publication; exact job and test outcomes are recorded in `CI_FINAL_STATUS.json`. #477 passed all four CI jobs (5,437 backend tests passed; no failures or skips). #478 passed all 32 audit-module tests and the other three CI jobs; its backend gate failed solely on the unchanged clock test (5,442 passed, one failed, no skips). That failure is addressed by the separate reviewed #477 commit; it is not waived. G3 must compose the fixes and obtain review plus fresh required CI on the resulting head. Each PR deliberately contains only its own lease, so failures belonging to the other repair or other shared-base work must not be relabeled as regressions or patched under these leases. G3 owns candidate composition and the required CI on the eventual combined candidate. No test skips, expected-failure markers, CI settings or baselines were changed.

## PR465 integration boundary

PR465 remained at `fb344340175c2f987115dddb86da1e33148dd17d`; both target files on the existing builder worktree matched that commit after the repairs. `PR465_preservation_snapshot.json` and `PR465_target_overlap.diff` record the check.

Preserve the P01-D `proven_verdict` imports and privileged-session fixtures. The clock integration replaces PR465's future-expiry helper workaround with the reviewed source-local fixture clock; restore the fixed expiry expressions and remove the unused helper, without duplicating the wrapper. Audit overlap is limited to the P01-D import and platform actor fixture. This report does not approve PR465 or grant P01-D acceptance. Any composed head needs its own integration review and fresh CI under G3.

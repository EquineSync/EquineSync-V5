**Codex delta review: REWORK — PR #408 at d37759b — 14 October 2026**

Reviewed [PR #408](https://github.com/rianray2012-coder/EquineSync-V5/pull/408), exact head `d37759b5eccf21593235074e68789be7ebe0858b`, against previously reviewed `f473cd31ed4118f4595926e958f4c4d75d6ee8a5`. PR base remains `39b4cf02106f9c4c3f9329d0b62382c6678dc679`.

**Two narrowly scoped corrections remain before technical approval. R-V01 and R-V04 are resolved.** R-V02 and R-V03 are substantially improved but retain the cases below. Keep auto-merge off and do not use this version for the Founder staging run.

| Finding | Disposition |
|---|---|
| R-V01: identity and mutation scope | Resolved. Failed login validation stops portal probes; wrong-owner and preexisting returned tokens are neither used for logout nor revoked. Direct updates include expected user, marker and hash. |
| R-V02: session identity comparison | Ordinary count-offset and absent-token cases resolved. Still open because the identity reads silently truncate at 1,000 rows. |
| R-V03: interrupted or uncertain login | Deferred login, bounded cancellation and narrow reconciliation verified. Still open because a lost/abandoned response can lose its uncertainty and recovery instruction when no row is immediately visible. |
| R-V04: raw exception output | Resolved. Setup, login, probe, logout, cleanup-read, revocation, after-state, recovery and real h11 errors produce controlled phase/type diagnostics without the exception text. A separate optional defensive-escaping note appears below. |

**R-V02 remaining — P2: never treat a truncated identity set as complete.**

Location: [apg_staging_operator_verify.py:208](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/backend/scripts/apg_staging_operator_verify.py:208), especially `to_list(length=1000)` at line 211; test fake at `backend/tests/test_apg_staging_operator_verify.py:76–81`.

`_find_all` reads at most 1,000 matching documents and never checks whether more exist. `_active_hashes` therefore supplies incomplete sets to the before/after comparison. The test cursor's `to_list` ignores its `length` argument, so the existing tests do not model this boundary.

Reproduction with the actual verifier and a fake cursor corrected to honor `length`: create 1,000 baseline active sessions; during a portal probe create one additional unmarked session. The run's own marked session is cleaned up. The final database has **1,001 active sessions**, but the summary reports **1,000**, `new_active_sessions: 0`, and **exit 0 / passed true**. The new concurrent session is omitted from both the read and the check. This is an injected high-cardinality case, not a claim about the staging account's current session count.

Required correction: exhaust the cursor through iteration/pagination, or use a bounded completeness check and explicitly fail/refuse when the limit is exceeded. Never report a complete identity comparison from a partial result. Apply the same completeness discipline to the shared reader's attribution/recovery callers; do not broaden which sessions may be revoked.

Acceptance tests: make the cursor fake honor requested page length; exercise at least 1,000 baseline sessions plus one new session. The result must detect the new row or explicitly refuse the incomplete inventory, never PASS. Preserve the concurrent session. Cover an exact-boundary result and an over-limit result so an empty/partial page is not mistaken for completion. A small, explicit refusal on excessive cardinality is an acceptable fix; unlimited resource consumption is not required.

**R-V03 remaining — P2: retain uncertain login state even when the first reconciliation sees zero rows.**

Locations: [apg_staging_operator_verify.py:394](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/backend/scripts/apg_staging_operator_verify.py:394) and [line 425](/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00/backend/scripts/apg_staging_operator_verify.py:425).

The login exception path records `login_response_lost`, but cleanup overwrites it with `no attributable session found` if its query sees no rows. `_after` emits recovery instructions only for new active rows or state `unknown`/`login_response_lost`. With no visible row yet, the uncertainty condition is lost and no recovery command is printed.

Reproduction: deliver real SIGINT during fake login, allow bounded deferral to expire, and simulate the server completing its insert **0.2 seconds after the client's cleanup snapshot**. The verifier exits **130**, with `DeferralExpired` and a failed session check, but emits **no recovery command**. The marked row subsequently exists and remains active. Explicit recovery using that run ID successfully revokes it. A separate lost-response/no-row-yet exception case exits 1 with the same missing guidance. These are correctly nonzero outcomes, not false passes.

Required correction: keep the uncertain-login outcome separate from observed cleanup results. An abandoned or unrecoverable response must retain an explicit unknown/uncertain condition and the exact run-specific recovery instruction, even when immediate reads see zero rows. A zero-row snapshot does not prove the server cannot finish later. Do not require automatic deletion of a row that cannot be safely attributed, and do not add logout-all.

Acceptance tests: cover both transport failure and deferral expiry with zero rows visible during cleanup; assert nonzero/130, retained uncertainty and a recovery command. Add a delayed insert after the snapshot, then show that named-run recovery revokes that row while preserving other sessions. Keep the already passing case where an issued row is visible during cleanup and is revoked immediately.

Recovery remains limited to the named marker and expected user. If a marker was never stored, zero matching rows cannot settle the original untracked-session uncertainty. Preserve that distinction in recovery guidance; do not widen revocation to unrelated rows. There is no requirement to make an unknowable transport outcome appear confirmed.

**Validation and preserved scope**

- Independent focused suite: **101 passed**, four warnings, 19.56 seconds. This is 54 verifier tests plus 47 existing tests, using normal conftest and an isolated local synthetic MongoDB database. External application providers/background senders/dotenv were disabled; the temporary database was removed afterward.
- Independent lint passes with `python -m flake8 --extend-ignore=E501 backend/scripts/apg_staging_operator_verify.py backend/tests/test_apg_staging_operator_verify.py`. Use `--extend-ignore`, which preserves Flake8's default exclusions; `--ignore=E501` alone replaces them and produces W503/W504 style messages. `git diff --check` passes.
- **15 real-signal subprocess scenarios** ran with local fake services and no harness timeouts. SIGINT/TERM/HUP during login and portal work, repeated signals during cleanup, preflight interruption and a first cleanup signal behave correctly. The production 20-second login deferral was exercised once: 20.015 seconds, followed by narrow reconciliation and exit 130. Other deferral probes use a shortened timer. The late-insert case above is the remaining lifecycle defect; recovery-mode exit semantics are noted below. Do not describe all 15 cases as passing the desired contract.
- Nine independent session/recovery scenarios confirm the resolved scope controls and reproduce the two remaining cases. Nine phase-specific exception probes confirm R-V04; four additional dynamic-field probes assess the secondary scrub barrier.
- The application sign-in source stores User-Agent on refresh rows, as required for attribution. Recovery touches only the expected user plus requested run marker and preserves ordinary sessions, other users and other runs.
- The approved capture script remains byte-identical to `e21aed4`. All **13 stored checksum entries** verify; all **14 newly stored review-pack files** match the original ZIP byte-for-byte; all **98 earlier review files** are unchanged. No guard exceptions were added in this delta.
- Scope is the two verifier/test files plus the exact stored prior review pack. The checkout remains clean. At review readback GitHub reports OPEN, REVIEW_REQUIRED, all six checks successful and auto-merge disabled. The dismissed GitHub approval has not been restored by this technical review.

**Nonblocking notes; these do not reopen R-V01 or R-V04**

1. At lines 135–140/474, `scrub` runs after JSON serialization. A synthetic dynamic field already containing `repr(secret)`, JSON-escaped secret text, or a unicode-escaped form can acquire another escaping layer and evade the second barrier. Raw values redact correctly, and raw exception text is already discarded. Scrubbing structured string values before serialization or narrowing the escaped-form claim would make the documentation precise. The actual-main reproduction is included; no normal server response or real disclosure is alleged.
2. A signal during `--recover-run` is noted and the cleanup completes, but lines 534–535 return 0/recovered; line 54 says any signal means 130. Either narrow that statement to verification mode or align recovery's exit semantics. The reproduced recovery still revoked its intended row and preserved other sessions.

The review did not execute the staging verifier, access the vault, alter a role, change GitHub settings, post a review, merge, deploy, or verify Directive 38 provider logs. The synthetic tests do not establish a staging incident, browser-flow result, current demotion, production promotion, MFA policy or APG-01 closure. Accepted P01-A / ADM-002 and #407 remain unchanged.

Return the corrected exact head with the two targeted regressions and focused suite. Keep review-record storage separate from any claim of staging execution; no new Founder decision is required for these local corrections.

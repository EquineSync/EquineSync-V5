# Codex technical approval: PR #401 at e21aed4 — 13 October 2026

**Decision: APPROVED for the reviewed scope. No blocking findings remain.** R-D02c and R-S01 are resolved; the previously accepted R-D01 and R-D02a/b/d/e fixes remain intact. The revision-4 staging script and its offline dry run satisfy this technical review. The review hold on proceeding through the existing authorized merge and staging-test process is lifted.

Reviewed [PR #401](https://github.com/rianray2012-coder/EquineSync-V5/pull/401) at `e21aed4713e487fb20984214952c57a6521f4f62`, base `67c341e2a49bb42592b1aaa273777c43be0e8917`, including the delta from `5d7958ac10b9c09dbd5982395c4084d53a60d35a`. This is technical approval of the records and bounded staging tooling at that revision. GitHub's required checks/approval still apply. It is not evidence that staging has passed, packet acceptance, APG-01 closure or production authority. Codex did not merge, change PR settings, deploy or execute against a remote datastore.

**Why the remaining findings are closed**

| Finding | Verified correction |
|---|---|
| R-D02c: uncertain inserts | Attempts are recorded before the write; failed acknowledgements are marked uncertain and reconciled by invocation-specific IDs. Applied-then-raise probes now remove the affected fixtures and preserve unrelated data. Failed reconciliation/readback records unknown residue and recovery identifiers, and fails the run. |
| R-D02c: interrupted evidence | Cancelling MFA saves an interrupted manifest after fixture cleanup and closes clients; exit remains nonzero. |
| R-S01: refresh sessions | The script reads each received refresh token's exact hash, verifies revoked/absent state, and performs a narrowly scoped fallback revocation plus readback if logout did not take effect. Failed or unknown verification cannot pass. Unrelated operator sessions are preserved. |
| Smaller lifecycle fixes | Render transport failure produces a sanitized pre-mutation refusal manifest. HTTP-client construction failure closes the already-created database client and writes a failure manifest. |

Relevant source: `backend/scripts/apg_p01a_staging_specimens.py:325–451` (attempt tracking, reconciliation, cleanup and interruption), `:460–505` (session verification and pass criteria), `:558–623` (binding errors and resource lifecycle). The hash matches `backend/auth_security.py:21–22`, and the fallback update matches the existing revocation helper at `:73–75`.

**Independent validation**

- **63 tests passed**, four existing FastAPI lifecycle deprecation warnings, in **66.68 seconds** at unchanged `e21aed4`. The five modules cover document/role guards, Assist, P01-A query projections and all 33 script tests. Normal repository conftest; Python 3.11; isolated local MongoDB database, cleaned afterward; external providers, background senders and dotenv disabled.
- Flake8 passed for the script and its test module. The actual CLI dry run exited 0, printed its plan, made no connection and created no evidence file. Placeholder service/database inputs were used, with no `--check-binding` or `--apply`; this is not a live destination check.
- Nine independent cleanup/lifecycle probe groups passed their assertions, including accepted insert with failed acknowledgement, reconciliation failure, failed delete, collision refusal, binding refusal, MFA cancellation and resource failures.
- Nine session scenarios passed their expected assertions: normal/MFA success, HTTP 500 and HTTP 200 without revocation, unavailable readback, failed or ineffective direct update, transport-error fallback, absent session row and missing returned refresh token. Passing runs left no active run-issued operator refresh row; every case preserved the unrelated operator session. Tokens and hashes were absent from the tested retained manifests.
- Ten evaluator cases remained correct: the complete API shape passes, while leaking, incomplete, incorrectly identified and incorrectly shaped responses fail. The independent probes use injected stand-ins; the maintained test suite separately exercises the actual local Assist router. These are not live authentication, provider or staging tests. Builder-reported mutation checks were not relabeled as reviewer executions.
- Stored evidence preservation: the newly copied 13 reviewer files match their original bytes and checksums; all 54 manifest entries verify; all 47 preexisting historical pack/review files are unchanged. Backlog/gate counts remain 52/10.

All reported GitHub checks/statuses were successful at capture.

PR #401 remained OPEN and REVIEW_REQUIRED, with auto-merge disabled, when captured. The companion evidence JSON retains the exact GitHub snapshot. Apply the standing merge method only after the required checks/approval permit it, and preserve the reviewed source identity in the handoff.

**One nonblocking records note**

Several current pointers still lag revision 4: `HANDOFF.md:5,92` says plan 3 / 24 script tests; `P01-A_REVIEW.md:37` says plan 3; `APG_BACKLOG.csv:3` refers to plan 3 in status and plan 2 in verification. Update current pointers when recording this approval: plan revision 4, 33 script tests / 63 focused checks. Keep historical review results attributed to their original heads. These label corrections do not justify another implementation rework cycle. Any additional runtime change needs its own review; it is not covered by this approval.

**Next step under existing authority**

The builder can complete the authorized merge process and collect the bounded staging specimens using the reviewed script once the required access is available. The script must establish the real Render service/database binding before writes, then capture the four Assist views and denial cases, session/fixture cleanup results, and the documented audit-readback limits. Attach the actual deployment identity and runtime sender-log check. Bring that evidence back to Codex for review before marking the staging result verified.

No new blanket Founder approval is needed for the already authorized staging scope. If a vault, controlled login or human MFA step is unavailable, request only that specific assistance without placing secrets in chat. ADM-002 remains In progress and APG-01 remains open until all required packet evidence, dependent work and acceptance are complete. The earlier merged P01-A fix remains unchanged.

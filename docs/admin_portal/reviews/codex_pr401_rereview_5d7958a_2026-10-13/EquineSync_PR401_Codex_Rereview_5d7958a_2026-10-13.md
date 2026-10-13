# Codex re-review of PR #401 at 5d7958a — 13 October 2026

**Recommendation: REWORK.** Four of the five previous executable-script findings are resolved in source. Two remaining issues need correction before `--apply`: cleanup can overlook a write whose acknowledgement failed, and session revocation can be reported as successful without taking effect. Keep auto-merge off. The merged P01-A security fix's technical approval remains unchanged.

Reviewed [PR #401](https://github.com/rianray2012-coder/EquineSync-V5/pull/401) at `5d7958ac10b9c09dbd5982395c4084d53a60d35a`, base `67c341e2a49bb42592b1aaa273777c43be0e8917`, with the correction delta from `cf8374326a5ef2f1918389fae56186e164d2bc76`. This review covers the new staging tooling, tests and records. Reproductions below use offline fakes, not staging incidents.

**Disposition of the previous findings**

| Finding | Disposition at this head |
|---|---|
| R-D01, minor-status policy | Remains resolved in the P01-I instructions; implementation is still a separate packet. |
| R-D02a, destination binding | Resolved in source: Render service host/database checks precede database construction. Wrong or missing binding refuses without database mutation. No live staging identity was retrieved by this review. |
| R-D02b, collision refusal | Resolved: the existing-row case returns before mutation/cleanup and preserves the row. |
| R-D02c, failure cleanup/evidence | Partially resolved: independent cleanup and ordinary failure manifests work; uncertain inserts and interruption evidence still need handling. |
| R-D02d, search envelope | Resolved: parses actual `items` envelope; positive tests exercise the actual Assist router. |
| R-D02e, raw-response validation | Resolved for the requested cases: evaluates before sanitizing, detects numeric/nested forbidden fields and sentinels, checks identities/support content and redacted notes. |

**R-D02c — Reconcile uncertain inserts before reporting cleanup (P2, required).**

At `backend/scripts/apg_p01a_staging_specimens.py:329–330`, the script records ownership only after `insert_one()` returns. An insert may reach MongoDB before its acknowledgement fails. In that case, the row is omitted from `owned`, and lines 399–401 report zero residual without checking it.

The offline applied-then-raise probe left **one user row**, with `owned.users=[]` and `cleanup.residual.users=0`; no delete was attempted. The CLI correctly returned 1 and saved a failure manifest, but the manifest incorrectly reported no residue. The existing partial-insert test raises before adding the document, so it cannot expose this defect. MongoDB explicitly documents that a write-concern timeout does not undo an already successful modification. [MongoDB write-concern documentation](https://www.mongodb.com/docs/manual/reference/write-concern/)

Track attempted, confirmed and uncertain inserts separately. Preserve an invocation-specific document identity before sending each insert, then reconcile uncertain results and clean only demonstrably owned rows. If verification is unavailable, report unknown residue and the exact safe recovery identifiers; never infer zero from a missing acknowledgement. Keep collision refusal read-only. Add an applied-then-raise test and a failed-reconciliation test that preserve unrelated rows.

Complete the same evidence lifecycle for operator cancellation: an independent fake-only probe cancelled the MFA prompt with `KeyboardInterrupt`. Cleanup removed all seven seeded rows and both clients closed, but the exception bypassed the final manifest write (`:381,539–545`). Record the interrupted outcome and cleanup result before exiting nonzero. This is an interruption-evidence defect, not an observed leak or leftover row in that particular probe. No requirement to recover automatically from an uncatchable process kill is implied.

**R-S01 — Verify this run's refresh-session cleanup (P2, required).**

`backend/scripts/apg_p01a_staging_specimens.py:386–393` ignores logout response status and records only an attempt count. `run_passed()` can therefore return true after a rejected logout. Further, the current `/auth/logout` route catches a database revocation exception and still returns `{ok: true}` (`backend/routes/auth.py:928–938`). Checking HTTP 200 alone cannot prove that the refresh token was revoked.

Offline orchestration probes reproduced passing checks/run status for failed logout outcomes while the operator's fake refresh session remained active. The fixture-user refresh rows are separately deleted; the real operator's row is deliberately outside that broad cleanup. The plan's statement that those sessions are revoked (`P01-A_STAGING_SPECIMEN_PLAN.md:42`) consequently overstates the evidence.

Inspect logout responses and verify the exact refresh-token rows created by this run are revoked or absent, using narrowly scoped readback. The revocation helper hashes the received token before matching its stored row (`backend/auth_security.py:73–75`); keep tokens/hashes out of retained evidence. Record per-session attempted/confirmed/failed/unknown outcomes and fail the run on failed or unverifiable required cleanup. Do not use logout-all or touch the operator's other sessions. Add tests for a non-2xx logout and for HTTP 200 with no revocation, plus success and preservation of an unrelated operator session. This concerns refresh-token revocation; it does not require changing the product's access-token invalidation policy.

**Small lifecycle and record corrections to include**

- Render transport errors escape the binding handler at script lines 493–504: the fake timeout made no database connection or write, but produced no manifest. Catch and record this ordinary pre-mutation failure safely.
- HTTP-client construction at line 524 precedes the resource-closing `try`; a fake constructor failure left the already-created database client unclosed. Move resource acquisition inside an appropriate finalizer. No datastore write occurred in that reproduction.
- `APG_BACKLOG.csv:3` still says specimens are pending the Founder's go; the accepted staging authority remains valid. `P01-A_REVIEW.md:37` still calls the current plan revision 2. Align these cells with the corrected handoff and revision 3.

These small notes do not independently reopen product scope or create new approval gates. The two required findings above are the merge/execution blockers.

**What the review independently verified**

- **54 tests passed**, four existing FastAPI lifecycle deprecation warnings, in 24.94 seconds, at unchanged `5d7958a`. The five focused modules include document/role guards, Assist, P01-A projection coverage and all 24 script tests. Normal repository conftest; Python 3.11; isolated local MongoDB database, cleaned afterward; external providers/background senders/dotenv disabled.
- Flake8 passed for the script and its tests. The CLI dry run exited 0, printed its plan, made no connection and created no evidence file. Placeholder service/database inputs were used; binding was not checked. The builder's phrase “no output” should be read as no evidence-file write: the dry run intentionally prints a plan.
- The packaged diagnostic probes verify both the remaining defects and the corrected collision/binding/independent-cleanup behavior. They use fake Mongo/HTTP/Render objects; the authenticated Assist response shapes come from the local router where stated. No staging or production apply was run.
- All GitHub checks/statuses were successful at capture; PR #401 remained OPEN, REVIEW_REQUIRED and BLOCKED, with auto-merge off. Existing passing tests do not cover away these fault-injection results.
- Artifact preservation: the newly stored 11 review files match their checksums and original output bytes; all 36 stored reviewer artifacts match their originals, all 41 manifest entries verify, and all 35 preexisting historical pack/review files remain unchanged across this delta.

The plan now correctly records existing staging authority, the historical nature of the earlier database-access block, normal operator audit attribution, limited API audit readback and source-based digest exclusion. Live binding/access checks, staging specimens, runtime sender logs and packet acceptance remain pending. The Render environment endpoint only supplies variables set directly on the service, so missing variables inherited from groups must continue to fail closed rather than fall back to an unverified URI. [Render environment-variable API](https://api-docs.render.com/reference/get-env-vars-for-service)

Return a small correction commit and updated tests/dry-run output for review. A broad rewrite is unnecessary. ADM-002 remains In progress and APG-01 remains open. Codex changed no repository source, remote datastore, PR setting, merge or deployment.

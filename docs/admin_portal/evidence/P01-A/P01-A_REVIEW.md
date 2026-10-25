# P01-A review and status record

Builder: Claude Code. Reviewer: Codex. Any AI review is technical only: it is not Founder acceptance, a GitHub approval, or merge/deployment authority. A record kept by the builder does not accept anything on the Founder's behalf.

## Current technical recommendation: READY_FOR_FOUNDER_MERGE_DECISION (Codex, 13 Oct 2026)

| Item | Value |
|---|---|
| Reviewed heads | P01-A code `a17054eb5d8de910dc829673ba9d214268973406`; PR #400 with evidence `fbbed3193b294139af6ff78e2719957ee29e4fdb`; APG records PR #399 `15cd5b0eef4c95fb9862cabe348ac6bfb8849464`; base `b4ee8ef` |
| Recommendation | READY_FOR_FOUNDER_MERGE_DECISION for #400; no blocking defect introduced. **Not** full P01-A acceptance: staging evidence is still required |
| Codex runs | 139 passed, 23 live-only deselected (11 modules: P01-A, Assist, admin/identity/role regressions, doc guards). Reviewer mutation (an in-memory reload restoring the account/member whole-row reads): 3 expected failures (QL-2, QL-4, real-server), 8 passes. APG-00 modules at `15cd5b0`: 14 passed. GitHub: six successful checks on each reviewed head |
| Non-blocking notes | N-P01A-01 (stale "whole user row" wording in `docs/EQUINESYNC_ADMIN.md`) and N-P01A-02 (profile writer/key inventory) |
| Tracked finding | F-P01A-1 (horse-view minor-owner flag and audit classification) |
| Stored copies | `docs/admin_portal/reviews/codex_p01a_fbbed31_2026-10-13/`: report, evidence JSON, logs, JUnit, runner and mutation source. Codex `SHA256SUMS.txt` 11/11 OK. The stored mutation source is for reproduction only; **never run it against a deployed or customer datastore** |

## Dispositions

| Item | Disposition | Where |
|---|---|---|
| N-P01A-01 | Applied. The account row describes the explicit support fields, and "What never crosses" describes the query projections plus the recursive strip, with the `profile` limitation stated | `docs/EQUINESYNC_ADMIN.md` |
| N-P01A-02 | Applied. Writer inventory (sign-up `auth.py:586` is the only production writer; `profile: Optional[dict]` accepts arbitrary keys), key sources, and the top-level location of current auth secrets. `profile` is not described as a closed schema, and scrubbing is not treated as query proof | `P01-A_PROFILE_INVENTORY.md` |
| F-P01A-1 | Named follow-up packet **P01-I**. Owner: Claude Code builds, Codex reviews. Required before APG-01 closes and before ADM-011 or any broader sensitive-read completion claim. Tests: projection-respecting minor-owner fixture, response and audit flags, adult control, unknown status, continued secret exclusion, real-MongoDB variant. Not bundled into the reviewed P01-A code | `../../PACKET_P01-I_F-P01A-1.md` |

## Merge and deployment record (observed facts)

| Event | Detail |
|---|---|
| Founder decision | "Founder approves" (13 Oct 2026, builder session), the merge decision Codex's recommendation called for. Then: "Moving forward set PRs to auto merge as commits or squashes so they aren't completed incorrectly", and "update branch of 399 and set for auto merge as commit or squash which ever is needed" |
| GitHub approvals observed before merge | #399 APPROVED and CLEAN at `15cd5b0`; #400 APPROVED and CLEAN at `fbbed31` (both by the Founder's reviewer account), all six checks SUCCESS on each |
| #400 merged | A direct CLI merge was refused by the session's permission classifier; per the Founder's instruction, squash auto-merge was armed, pinned to `fbbed31`, and GitHub completed it at once as `b7d39b10e5650a5d69654d133330b50313c4f509` (single parent `b4ee8ef`). **`git diff fbbed31 b7d39b1` is empty**: main's tree equals the reviewed head |
| Staging deploy | Deploy workflow run `38418556935` (push to main), job "Deploy Gate D app-development" success; Render deploy `dep-db74fvgm7kps73c0fpg0`; Vercel built `b7d39b1` (deployment `54kS2zXLoa4RWFxbuQY2B9wAsvBU`). This is a pipeline record, **not** staging verification |
| #399 | Updated by merging main into the branch (`4f4e925`; the button was not used). Approval retained; squash auto-merge pinned to `4f4e925`; GitHub merged it after CI (six checks pass) as `67c341e2a49bb42592b1aaa273777c43be0e8917` at 15:12:47Z. **`git diff 4f4e925 67c341e` is empty** |
| Production | Not promoted; no promotion is authorized by this work |

## Status

- **ADM-002:** **Complete for its original Assist secret-exposure fix.** Founder accepted P01-A on 14 Oct 2026 within the reviewed scope and documented evidence limitations (D-15; record below). Code `b7d39b1`; staging tooling `3ae9b7f`; staging capture 13 Oct 18:23Z; evidence approved by Codex at `de7124c`. The sender evidence stays bounded as recorded: not proof that no mail was attempted. **P01-I / F-P01A-1 stays open**, owner and acceptance criteria unchanged; required before APG-01 closes and before ADM-011 or the broader sensitive-read workflow is considered complete.
- **APG-01:** open (P01-I and the other APG-01 tasks remain).

## Codex delta review of the records follow-up #401: REWORK (13 Oct 2026)

| Item | Value |
|---|---|
| Reviewed | #401 at `d67a060883995b9fa5398e7bf3f8c4ad8ba109da` (base `67c341e`); tests at predecessor `256b047` (14 passed); the rebase differs only in two status lines |
| Recommendation | **REWORK** on the new instructions (R-D01, R-D02). P01-A's code review and the accepted APG-00 design stand |
| Stored copy | `reviews/codex_pr401_delta_d67a060_2026-10-13/` (Codex `SHA256SUMS.txt` 5/5 OK) |

| Finding | Disposition (builder, same day) |
|---|---|
| R-D01: P01-I expected explicit `unknown` minor status to be false | Corrected. MI-4 is split: explicit `unknown` → true; absent, null or empty → false; `under_13` → true; adult → false. Response and audit both checked. The classifier is preserved, and any policy change is a separate decision. If the owner projection is extended, QL-5 and the real-server expected projection change narrowly (add `minor_status` only) |
| R-D02: staging plan not an execution contract | Corrected in plan revision 2 plus the bounded script `backend/scripts/apg_p01a_staging_specimens.py`, with 8 unit tests (no network or DB). Sentinel targets never sign in (integer `session_version`). Login actors (customer, Barn Admin) have valid per-run passwords and no sentinels. The operator is an existing staging login; no fixture gets a platform role. The full marker set is on every row, with a run id. The run-specific search must return the fixture (canary; an empty result fails). Host and database binding with production refusal; collision refusal; `finally` cleanup of this run's rows only; audit rows retained; app-created rows counted, not deleted; sender paths assessed with code references, timing windows and a log grep |
| Authorization note | Corrected. The packet already authorizes staging test runs and the fixture policy permits synthetic staging data. The only concrete need is the Founder running the script with vault-held staging access, an existing staging platform login and their MFA |
| Record cells | Corrected. HANDOFF separates the historical snapshot from the latest deployment; ADM-002 drops "pending merge"; APG-01 is IN_PROGRESS; D-12 records its outcome with source; the open-decision summary keeps D-01/D-01b/D-01c with their dependent work |
| #401 auto-merge | **Disarmed** before the corrections, so it cannot merge ahead of Codex's review of the corrected head. Re-armed (squash, pinned) only after that review |

## Codex re-review of #401 at `cf83743`: REWORK (13 Oct 2026)

| Item | Value |
|---|---|
| Reviewed | `cf8374326a5ef2f1918389fae56186e164d2bc76` (base `67c341e`); 38 tests passed; flake8 clean; CLI dry run exit 0. Offline probes reproduced five script defects |
| Recommendation | **REWORK**; keep auto-merge off; no `--apply`. R-D01 resolved. P01-A's merged code approval and APG-00 stand |
| Stored copy | `reviews/codex_pr401_rereview_cf83743_2026-10-13/` (Codex `SHA256SUMS.txt` 11/11 OK), including the evaluator and security probe programs. They are diagnostic references only; never run them against a real datastore |

| Finding | Disposition |
|---|---|
| R-D02a destination binding | The staging service's Render config is authoritative: service URL = API origin; its `MONGO_URL` hosts and `DB_NAME` define the destination; a local URI and `--db-name` must match. Missing identity or a mismatch gives a refusal manifest, exit 2, and no database connection opened. Tests: `test_binding_accepts_only_the_staging_services_own_destination` (including Codex's `customer_data` / production-cluster probe) and `test_mismatched_or_unknown_destination_performs_zero_inserts_and_zero_deletes` |
| R-D02b collision | The read-only preflight returns before any write; ownership is tracked per actual insert. Test: an existing row with the same run markers survives, with zero mutations |
| R-D02c cleanup / evidence | Per-collection independent cleanup with removed and residual counts (or `unknown`); primary, cleanup and session errors kept apart; clients closed in an outer finalizer; evidence path validated before any connection; a sanitized manifest on every path; non-zero exit. Tests: partial insert, failed sign-in, failed capture through `main`, one failed delete |
| R-D02d search envelope | `body.items` parsed; empty, missing, bare-list and malformed results fail. Positive responses come from the real admin-portal router over the run's fixture rows |
| R-D02e raw evaluation | Evaluated in memory before sanitization; forbidden keys at any depth (including numeric `session_version`, `token`, `hash`); sentinel values under any key; identities, support collections and redacted notes. Ten mutation cases plus a leaked-token case and an innocent-key sentinel case. A builder mutation (evaluating sanitized bodies) fails the innocent-key test |
| Record statements | Refresh-token sessions are recorded, and only this run's sessions are revoked (via `/auth/logout`). Audit rows carry the real operator's attribution; evidence stores action names only; the readback is labelled API-visible, not durable proof. The sender rationale is now source-based (`owner_id` selection) and timing windows are no longer claimed; the runtime log grep is pending. HANDOFF distinguishes script review, access prerequisites and evidence collection. The database-access block is cited as a 21 Sep observation, not re-established |

## Codex re-review of #401 at `5d7958a`: REWORK (13 Oct 2026)

| Item | Value |
|---|---|
| Reviewed | `5d7958ac10b9c09dbd5982395c4084d53a60d35a`; 54 passed; flake8 clean; dry run exit 0 (prints its plan; no evidence file, no connection) |
| Resolved at that head | R-D01, R-D02a, R-D02b, R-D02d, R-D02e |
| Remaining | R-D02c (uncertain inserts; interruption evidence), R-S01 (refresh-session cleanup), plus lifecycle and record notes |
| Stored copy | `reviews/codex_pr401_rereview_5d7958a_2026-10-13/` (Codex `SHA256SUMS.txt` 13/13 OK), including the interruption, security and session probe programs. Diagnostic only; never run them against a real datastore |

| Finding | Disposition (rework 3) |
|---|---|
| R-D02c uncertain inserts | Each id is recorded as attempted before the write, then confirmed, or uncertain when the insert raised. Uncertain ids are reconciled with a scoped count (present, absent or unknown) before cleanup is reported. Unknown residue is reported as `unknown`, with a recovery filter, and never as zero. The collision refusal is still zero-mutation. Tests: applied-then-raise (row reconciled and removed; unrelated row kept) and failed reconciliation (residual `unknown`; unrelated row kept) |
| R-D02c interruption | `KeyboardInterrupt`, cancellation and `SystemExit` inside orchestration produce outcome `interrupted` after cleanup and session verification; `main` also records an interrupt outside orchestration. Exit non-zero. Test: operator cancels MFA through `main` → `interrupted` manifest, zero residue, exit 1 |
| R-S01 sessions | Logout HTTP status recorded. That run's refresh-token row is read back by SHA-256 hash (in memory, never stored) and must be revoked or absent. If logout did not take effect, exactly that row is revoked and re-read. Each session is confirmed, failed or unknown, and a failed or unknown session fails the run. No logout-all; the operator's other sessions are untouched. Tests: success with an unrelated session intact; HTTP 500 and HTTP 200-without-revocation (both caught, then directly revoked and confirmed); unconfirmable revocation fails the run; no token or hash in the sanitized output |
| Render transport failure | Caught as a sanitized `refused_binding` manifest (key redacted), exit 2, no database or HTTP construction. Test included |
| Resource lifecycle | Database and HTTP clients are constructed inside the closing `try`. Test: HTTP construction failure closes the database client and writes a manifest |
| Record notes | `APG_BACKLOG.csv` ADM-002 status no longer says "Founder's go"; this record's status line names plan revision 3+; plan revision 4 states attempted-versus-verified cleanup, the dry run's printed output, and pending runtime logs and staging evidence |
| Builder mutation check | Disabling uncertain-insert reconciliation fails the applied-then-raise test; trusting logout without readback fails the three session tests |

## Codex technical approval of #401 at `e21aed4`: APPROVED (13 Oct 2026). Current

| Item | Value |
|---|---|
| Reviewed | `e21aed4713e487fb20984214952c57a6521f4f62` (base `67c341e`, delta from `5d7958a`) |
| Decision | **APPROVED for the reviewed scope**: R-D02c and R-S01 resolved; R-D01 and R-D02a/b/d/e still resolved. Technical approval only: not staging passed, packet acceptance, APG-01 closure or production authority |
| Codex runs | 63 passed (all 33 script tests); flake8 clean; dry run exit 0 (placeholder, no binding, not a live destination check); 9 cleanup/lifecycle probe groups; 9 session scenarios; 10 evaluator cases |
| Reviewed file hashes | `backend/scripts/apg_p01a_staging_specimens.py` sha256 `81204f49e5210b113f4bb053c2920aa401286bd2bc8c9c3fdaa9ca96cc302b4e`; `backend/tests/test_apg_p01a_staging_specimens_script.py` sha256 `96000662b14295f1c762b48b04c74cbc0f78496d054be09b7140612b361367e1` |
| Stored copy | `reviews/codex_pr401_approval_e21aed4_2026-10-13/` (Codex `SHA256SUMS.txt` 12/12 OK) |
| Founder | "Founder approves above actions" (13 Oct 2026): merge #401 under the standing method; run the bounded staging capture when access is available; return the evidence to Codex |
| Records-only delta after approval | current pointers updated to plan revision 4 / 33 script tests / 63 focused checks (HANDOFF, this file, ADM-002 row); approval stored. **No runtime change.** |

## Codex review of PR #402 at `7d125f6`: functional specimens pass; REWORK limited to R-E01 (13 Oct 2026)

| Item | Value |
|---|---|
| Reviewed | `7d125f6ff0125ed9b95658e88e111ee04fa8082d` (base `3ae9b7f`) |
| Result | Functional staging specimens **pass technical review within stated limits**: the 13 saved checks recompute identically; sessions and cleanup are consistent; script identity is confirmed; 14 guard tests passed; 71 checksum entries verified. **REWORK limited to R-E01**: the absolute "no mail activity / no mail attempted" wording. Nonblocking: N-E01 (stale pointers), N-E02 ("no such account" should read 401 with cause not established), N-E03 (helper roles) |
| Merge timing | #402 was approved on GitHub and squash auto-merged as `6a5c336` (19:09:15Z) **before** this review arrived, so the uncorrected wording reached `main`. The tree equals the reviewed `7d125f6`. The corrections land in the follow-up PR |
| Stored copy | `reviews/codex_pr402_7d125f6_2026-10-13/` (Codex `SHA256SUMS.txt` 15/15 OK) |
| Dispositions | R-E01: bounded wording in the specimen record, HANDOFF and ADM-002; sanitized connector receipt `P01-A_STAGING_LOG_RECEIPT_2026-10-13.md` (retrieved 19:10:07–19:10:18Z; 5 queries, all `hasMore: false`). N-E01: current pointers updated (historical entries kept). N-E02: both 401s recorded with cause not established. N-E03: helper roles separated (capture launcher vs provisioning, Render lookup, superseded log helper; archiving is not reuse approval). The three manifests are byte-for-byte unchanged |

## Codex approval of #403 at `de7124c`: APPROVED (13 Oct 2026). Current

| Item | Value |
|---|---|
| Reviewed | `de7124c54b4c968863e46661467e4edadaae3783` |
| Decision | **APPROVED** records delta: R-E01, N-E02 and N-E03 resolved; N-E01 substantively resolved (two pointer labels fixed in the records-only commit that follows). No blocking findings. P01-A is ready for the Founder's packet-acceptance decision within the reviewed scope |
| Codex checks | 14 guard tests passed; 86 stored checksum entries verified; script, runtime code, tests and the three staging manifests unchanged |
| Log receipt | Accepted as bounded, builder-retrieved evidence; must not be restated as proof that no mail was attempted |
| Stored copy | `reviews/codex_pr403_approval_de7124c_2026-10-13/` (Codex `SHA256SUMS.txt` 13/13 OK) |
| Not implied | Founder packet acceptance, APG-01 closure, production authority, or any decision about the staging operator `UAT_PLATFORM_LOGIN_GATE_D` (support_admin, no MFA; D-03 open) |

## #403 merge and Founder packet acceptance (14 Oct 2026). Current

| Item | Value |
|---|---|
| #403 merge | Squash auto-merge pinned to the final head `d9ee66e` (Founder: "Use squash auto-merge at d9ee66e"); GitHub merged it as `2614072`. `git diff d9ee66e 2614072` is empty: main's tree equals the approved head |
| Founder decision | "Founder accepts P01-A within the reviewed scope and documented evidence limitations" (14 Oct 2026, builder session). Recorded as D-15 in `APG_DECISION_LOG.md` |
| Effect | ADM-002 complete for its original Assist secret-exposure fix. The original evidence, the three manifests and the bounded mail conclusion are unchanged |
| Still open | P01-I / F-P01A-1 (`PACKET_P01-I_F-P01A-1.md`, owner and acceptance criteria unchanged): required before APG-01 closes and before ADM-011 or the broader sensitive-read workflow is considered complete |
| Not implied | APG-01 closure, production promotion, MFA policy (D-03), or the staging-operator decision |

## Staging operator demoted and verified; verifier #408 (14 Oct 2026). Current

| Item | Value |
|---|---|
| Founder decision | D-16 (13 Oct 2026): demote `UAT_PLATFORM_LOGIN_GATE_D` on Gate D app-development only, keep the account and vault item, verify and record |
| Demotion | 13 Oct, Founder ran the helper: `support_admin` → none through the audited bootstrap (`admin.platform_role.bootstrap`); sessions ended (`admin.staging_operator.sessions_ended`); the helper's own 403 check did not run (newline bug) |
| Verifier | `backend/scripts/apg_staging_operator_verify.py`, PR #408. Codex: REWORK at `f473cd3` (R-V01 to R-V04), REWORK at `d37759b` (R-V02/R-V03 remaining cases), **APPROVED at `c654f05`**. Squash auto-merge pinned to `c654f05`; merged as `a0abf68`, `git diff c654f05 a0abf68` empty. Packs: `reviews/codex_pr408_rework_f473cd3_2026-10-14/`, `reviews/codex_pr408_delta_rework_d37759b_2026-10-14/`, `reviews/codex_pr408_approval_c654f05_2026-10-14/` (13/13, 14/14 and 13/13 checksums OK) |
| Verification | 14 Oct 13:59:21Z to 13:59:24Z, Founder ran the launcher at `a0abf68`: all 18 checks PASS, exit 0; no platform role before or after; `/api/admin/portal/me` 403, `/api/admin/portal/assist/search` 403; sign-out 200, session confirmed revoked; 0 new active sessions. Record `STAGING_OPERATOR_DEMOTION_2026-10-14.md`, summary `STAGING_OPERATOR_DEMOTION_VERIFY_329a0c37_2026-10-14.json` |
| Directive 38B | Received 14 Oct, filed unchanged as `DIRECTIVE_38_COWORK_RECORD_2026-10-14.md`: the server's application log shows exactly one login 200, the two portal 403s and one logout 200 for the run; Cowork reported no matching `/api/admin/portal/...` 200 lines in a user-ID full-text search on the service from 13 Oct 18:23:38Z through 14 Oct 20:54Z, a bounded search result (interpretation note in `STAGING_OPERATOR_DEMOTION_2026-10-14.md`, Part B). Agrees with the script's summary; says nothing about audit-row persistence |
| #409 records | Codex: REWORK at `cba8d8c` (R-409-01: audit writes attempted, not verified), **APPROVED at `f6bffef`**. Squash auto-merge pinned to `f6bffef` after the Founder's GitHub approval; merged as `907e9af`, `git diff f6bffef 907e9af` empty. Packs: `reviews/codex_pr409_rework_cba8d8c_2026-10-14/` (9/9), `reviews/codex_pr409_approval_f6bffef_2026-10-14/` (7/7) |
| #410 records | Codex: REWORK at `89551b4` (R-410-01: bound the negative-log claim), **APPROVED at `a3a5777`**. Squash auto-merge pinned to `a3a5777` after the Founder's GitHub approval; merged as `f226afe`, single parent `907e9af`, `git diff a3a5777 f226afe` empty. Packs: `reviews/codex_pr410_rework_89551b4_2026-10-14/` (8/8), `reviews/codex_pr410_approval_a3a5777_2026-10-14/` (7/7) |
| P01-I | **Complete.** Built 14 Oct 2026: `minor_status` added to `horse_owner_user`'s inclusion projection; classification policy unchanged; MI-1..MI-6 tests plus the P01-A QL-5 and real-server pins updated to add only that field. Codex **APPROVED at `97e7f54`** (#411); squash auto-merge pinned to `97e7f54` after the Founder's GitHub approval; merged as `4b5af4c`, single parent `f226afe`, `git diff 97e7f54 4b5af4c` empty. Founder accepted 14 Oct 2026 (D-17). Pack: `reviews/codex_pr411_approval_97e7f54_2026-10-14/`. Record: `evidence/P01-I/P01-I_BUILD_RECORD_2026-10-14.md` |
| Not implied | MFA policy (D-03), any role restoration, APG-01 closure, production promotion |

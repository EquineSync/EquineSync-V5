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

- **ADM-002:** In progress. The code is merged and on staging. **Staging specimens are pending** (plan revision 2 and the bounded script await Codex's review and the dry run), and so is Founder acceptance of the packet.
- **APG-01:** open.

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

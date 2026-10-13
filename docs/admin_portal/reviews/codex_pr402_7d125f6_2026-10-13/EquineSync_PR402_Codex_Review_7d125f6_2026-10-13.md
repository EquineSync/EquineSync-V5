# Codex review of PR #402 at 7d125f6 — 13 October 2026

**Decision: REWORK, limited to evidence records (R-E01). The functional staging specimens pass this technical review within the limits below. No new application, fixture-cleanup or session-revocation defect was found.** Correct the email-evidence claim before treating this PR as approved. No new staging capture or change to the approved script is requested.

Reviewed [PR #402](https://github.com/rianray2012-coder/EquineSync-V5/pull/402) at `7d125f6ff0125ed9b95658e88e111ee04fa8082d`, base `3ae9b7fb6ebce7379b716e457d71d2632d1735d2`. The delta is 13 documentation/evidence files, including historical helper copies. Codex kept the repository and remote services read-only; local guard tests used an isolated synthetic database. This is technical review, not GitHub approval, Founder packet acceptance, APG-01 closure or production authority.

**R-E01 — bound the sender conclusion to the evidence (P2)**

At `docs/admin_portal/evidence/P01-A/P01-A_STAGING_SPECIMENS_2026-10-13.md:51,66`, “no mail activity at all” and “No mail was attempted to the fixtures” exceed what is retained. The PR contains a builder-written query table, not sanitized connector results. The positive control supports retrieval of the seven Assist requests; it does not establish that every possible sender attempt would emit one of the searched strings. Zero fixture notification rows also does not independently prove zero provider attempts. This is an evidence-accuracy finding, not evidence that any mail was sent.

Use: “The builder reports zero matching fixture-domain and sender log lines in the queried service/window, with seven Assist requests as a positive control; the manifest counts zero notifications for fixture users.” If retaining an independently reviewable log-check completion claim, append a sanitized connector result receipt: service, UTC windows, exact filters, retrieval time, returned counts/completeness, and only the relevant request paths/statuses and synthetic identifiers. Remove IPs, credentials and private attribution. If the original results are unavailable, label the log check builder-reported and independently unverified; do not invent a receipt or require another fixture run. A truthful pending limitation resolves the inaccurate-claim finding, but does not turn pending provider evidence into a pass.

Keep all three original manifests byte-for-byte. Their `runtime_log_grep: pending (operator)` was true when each was written. A later timestamped addendum should link any subsequent log result. Apply the same bounded language in HANDOFF and ADM-002's status. The approved plan asks for the Render log grep and deployment identity in the evidence record; this review does not expand that into an email-provider audit.

The path-to-text search correction is technically sound: Render's structured path filter applies to HTTP request logs, while application log content is searched as text; wildcard text matching is supported. That establishes query semantics, not the historical query output. [Render logging documentation](https://render.com/docs/logging).

**Accepted evidence and independent checks**

| Item | Result and limit |
|---|---|
| Script identity | SHA-256 `81204f49e5210b113f4bb053c2920aa401286bd2bc8c9c3fdaa9ca96cc302b4e` matches approved `e21aed4`, execution checkout `ce19d32`, merged main `3ae9b7f` and reviewed `7d125f6`. `ce19d32` and `3ae9b7f` have identical trees. |
| Successful run | `3561e743`, 18:23:31–18:23:38Z. All 13 saved checks recompute identically from retained sanitized responses. Four Assist views return 200; seeded identities, expected support shapes and redacted notes match; missing reason returns 422, customer and Barn Admin return 403. |
| Secret exclusion | Approved script records checks on raw responses before sanitizing. Stored responses contain no forbidden paths or sentinel-removal markers. Codex did not possess raw wire bodies or recapture them; this is saved execution evidence plus source validation. `mfa_enabled` is a permitted boolean, not secret MFA material. |
| Sessions/cleanup | Three sessions record confirmed logout/readback. Seven fixtures plus two fixture refresh rows removed; zero residue in the four seeded collections. This does not mean the standing operator or retained audit records were deleted. |
| Failed runs | Both record operator 401, seven confirmed inserts and seven removals, zero fixture residue and no received sessions. They remain failed runs, with their original manifests preserved. |
| Audit/support limits | Four audit action names are retained, not actor/target records or durable-audit proof. Several account support collections are empty; this establishes shape, not all populated support workflows. P01-I and the other planned packets remain separate. |
| Local tests | **14 passed**, four existing FastAPI lifecycle warnings, **14.91 seconds**, at unchanged `7d125f6`. The two guard modules ran with normal conftest, isolated local MongoDB, external providers/background senders/dotenv disabled. |
| Artifact preservation | All **71 checksum entries** verify; all **74 preexisting pack/review files** remain unchanged. All five helper checksums and syntax checks pass. Source review covered their invocation paths; helpers were not executed. |
| Deployment | GitHub [workflow 38442330911](https://github.com/rianray2012-coder/EquineSync-V5/actions/runs/38442330911) independently confirms a successful Gate D job at `3ae9b7f`, completed 17:55:47Z; production job skipped. Specific Render/Vercel IDs and unchanged instance start time remain builder-recorded observations. |

The earlier 63-test script approval remains historical evidence at `e21aed4`; those 63 tests were not rerun in this documentation-only review. The new 14-test run and offline manifest analysis are in this pack.

**Nonblocking record corrections to include in the same edit**

- **N-E01:** `APG_BACKLOG.csv:3` still describes “no deployed runtime exercised” and only the older verified build. Record the staging evidence at `3ae9b7f`, its review scope and outstanding sender limitation. `HANDOFF.md:7` calls the 15:14 deployment latest; `:92–93` still instruct merging #401 and capturing staging. `P01-A_REVIEW.md:37` says specimens are pending; capture is complete. Update current pointers and next steps without rewriting historical reviews or manifests.
- **N-E02:** specimen line 20 says “no such account” while saying its cause was not verified. Record “operator sign-in returned 401; underlying cause not established.” Authentication rejection alone cannot distinguish account absence from bad credentials.
- **N-E03:** describe helper roles accurately. The capture helper launches the approved script; the provisioning helpers also create a user/audit row, use 1Password, and invoke role promotion. Their archived presence and this source inspection are not blanket approval to reuse them as general provisioning tools. Keep the failed log helper explicitly superseded.

**Standing operator and next step**

The record explicitly quotes Founder authority to create the staging operator. Codex does not infer unauthorized provisioning from the earlier missing login. The account remains `support_admin` without MFA, separately disclosed from fixture/session cleanup. Its retain/demote decision remains with the Founder; this review neither changes it nor makes that decision a new condition for the already completed P01-A capture. D-03/MFA remains open.

Return the small records delta to Codex after R-E01 and the accompanying corrections. Preserve the accepted script and specimens. Keep ADM-002 In progress and APG-01 open; Founder packet acceptance and P01-I remain outstanding. At the captured GitHub snapshot, #402 is OPEN, REVIEW_REQUIRED and BLOCKED with squash auto-merge armed. Codex changed no PR settings and did not submit a GitHub approval. Do not treat this review as approval to let the current uncorrected evidence claims merge.

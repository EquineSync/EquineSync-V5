# Codex re-review of PR #401 — 13 October 2026

**Recommendation: REWORK at `cf8374326a5ef2f1918389fae56186e164d2bc76`. Keep auto-merge off and do not run the staging script with `--apply` yet.** R-D01 is resolved. R-D02 has improved fixture definitions, but its new executable script has five defects that must be corrected before execution. This does not reverse the merged P01-A security fix's earlier technical approval or APG-00's accepted design.

Reviewed [PR #401](https://github.com/rianray2012-coder/EquineSync-V5/pull/401), based on `67c341e2a49bb42592b1aaa273777c43be0e8917`, with the correction delta from `d67a060883995b9fa5398e7bf3f8c4ad8ba109da`. This revision now includes executable staging tooling and tests as well as records. Findings below concern that new tooling; none establishes a live secret leak or an actual unintended datastore write.

**Resolved and preserved**

- R-D01: P01-I now preserves explicit unknown=true; missing/null/empty=false; under-13=true, with response and audit expectations. It requires narrow updates to QL-5 and the real-server projection assertion if the owner projection changes. This closes the instruction defect; P01-I itself remains unimplemented.
- R-D02's actor separation and full fixture markers are correct. Sentinel users never authenticate; two valid synthetic actors are separate; the platform operator is an existing login. The login and MFA request/response contracts match the current routes.
- The accepted staging-test authority is now cited correctly. Baseline versus later deployment records, APG-01 progress and the D-12 merge record are substantially reconciled. The newly stored prior delta-review files match their originals, 5/5.

**R-D02a — Bind the MongoDB destination before any insert (P2).**

`backend/scripts/apg_p01a_staging_specimens.py:78–88,196–214` validates the API hostname, repeats the database name and checks a database-name denylist, but does not establish that the independent MongoDB URI addresses staging. The offline validator accepted the staging API with database `customer_data` and synthetic URI `mongodb+srv://production-cluster.example.invalid/`. No connection was attempted; this is not the real production identity.

All four collections are seeded before the HTTP canary is evaluated at line 251. Consequently, a canary failure cannot prevent an initial write to a misconfigured destination. Establish the expected staging cluster/database independently from trusted deployment configuration or an equivalent verifiable staging-only binding. Compare before mutation and fail closed on mismatch or missing identity. Do not put URI credentials into logs or evidence. Keep the canary as additional proof of API/database agreement after seeding. Add a test that a mismatched or unknown destination performs zero inserts and zero deletes.

**R-D02b — Collision refusal must not delete an existing fixture (P2).**

`backend/scripts/apg_p01a_staging_specimens.py:207–214,259–263` puts collision rejection inside a `try` whose unconditional `finally` deletes every planned ID with matching markers. The `created_ids()` function lists planned rows; it does not record successful creation.

An offline fake began with one pre-existing user carrying the same run ID and provenance. The preflight raised `Refused` without executing any insert, but cleanup deleted that user. Random IDs reduce collision probability; they do not make this refusal path correct. Keep rejection read-only and track ownership of successfully inserted documents, including partial inserts, rather than adopting any row that matches a planned ID. Test refusal against existing rows and assert no write/delete calls. The current test at `backend/tests/test_apg_p01a_staging_specimens_script.py:84–89` only checks a filter dictionary and misses this behavior.

**R-D02c — Finish best-effort cleanup and preserve evidence on failure (P2).**

`backend/scripts/apg_p01a_staging_specimens.py:259–269` stops cleanup at the first failed delete; later collections and `client.close()` are skipped. `main()` writes evidence only after `_apply()` returns (`:297–298`), so insertion, authentication or network exceptions also bypass the evidence file.

The offline partial-seed/cleanup-failure reproduction left four inserted users, attempted only users cleanup, did not close the client and surfaced the cleanup error instead of the original seed failure. A separate capture failure successfully cleaned all seeded rows but still returned no evidence for the operator to inspect.

Attempt cleanup independently for every owned collection, close the client in an outer finalizer, preserve primary and cleanup errors separately, and record removed and residual counts or an explicit inability to verify them. Persist a sanitized run manifest and final/partial outcome on controlled failure paths, with a nonzero exit status. Validate the evidence destination before mutation. Test failed insert, failed login/capture and one failed cleanup operation through the actual orchestration. Do not promise successful removal merely because a `finally` block exists.

**R-D02d — Parse the actual search response envelope (P2).**

`backend/scripts/apg_p01a_staging_specimens.py:174–176` iterates the search body as a list. The route returns an object containing `decision`, `items`, `count` and `limit` (`backend/routes/admin_portal/assist.py:42`). Iterating its keys produces `ids=[]`, so even a successful response containing the exact fixture fails the canary. The new test's `_good_results()` invents a list at `backend/tests/test_apg_p01a_staging_specimens_script.py:101` and conceals the defect.

Validate the object and `items` list, then check the expected ID. Test against the real route envelope, along with empty, missing and malformed results. Include a successful mocked orchestration run so the capture and evaluator use the same actual API contract.

**R-D02e — Evaluate raw responses and prove the required content (P2).**

`backend/scripts/apg_p01a_staging_specimens.py:249–251` sanitizes response bodies before evaluating them. The checks at `:177–183` look for sentinel text and seven account keys, without rejecting forbidden fields or verifying the other required support content.

With the independent search-envelope bug deliberately bypassed to isolate these checks, offline probes showed:

- A leaked `user.session_version: 0` passes all nine checks. That integer is deliberately seeded at line 115 and was one of the original prohibited P01-A fields; searching only for sentinel strings cannot detect it.
- A raw `token: "SENTINEL-..."` fails the sentinel check, but passes after `redact()` masks the value.
- Missing account `memberships`, `horses` and `support_tickets`, plus empty horse and facility bodies, pass. The test helper already accepts these incomplete shapes.

Check raw responses in memory first, reject prohibited authentication/session fields recursively, validate the expected entity identities and required support shapes, and verify redacted `profile.notes` as required by `PACKET_P01-A_ADM-002.md:98–103`. Only then sanitize evidence for storage; failure evidence must not copy real tokens or secrets. Add negative tests for typed forbidden fields, nested leaks, missing data and incorrect identities, and a positive case shaped like the real endpoints. These response checks complement the existing query-projection proof and do not replace it.

**Correct these remaining execution-record statements with the rework**

- The staging plan's line 59 says sign-in writes audit rows only. Successful sign-in also creates refresh-token records (`backend/routes/auth.py:790–801`; `backend/auth_security.py:35–50`), including a session for the real operator. Record their disposition explicitly; if revoking them, scope revocation to the sessions created by this run. Never revoke all operator sessions as fixture cleanup.
- The plan's line 70 and script line 266 claim audits reference fixture IDs only. Normal audit attribution includes the real operator's ID/email/IP/user agent (`backend/core/audit.py:114–144`). Preserve authentic audit records and sanitize outward evidence appropriately. The script performs no audit readback; its fixed “retained” string is not durable-audit proof. Obtain scoped readback when collecting that evidence, or label it unverified.
- The plan's line 61 uses narrow digest windows as a sender safeguard. The configured jobs can start during the whole target hour, and those hours are configurable (`backend/core/lifespan.py:563–570,592–600`). For these exact fixtures, the stronger source fact is that digest builders select `owner_id`, while the seeded horse only has `primary_owner_id`, and no relevant task/event payload is seeded (`backend/owner_digest.py:212–216,549–553`). Correct the rationale rather than claiming this review reproduced a send. Runtime log checks remain pending.
- `HANDOFF.md:5` still says specimens await the Founder's go, contradicting the corrected authority section. Distinguish pending script review, actual access prerequisites and evidence collection. The builder's reported direct-database access block was not independently established in this review; if it persists, identify the concrete cause and ask only for the needed vault/MFA/login assistance. No new blanket staging approval is needed.

**Independent verification and limits**

- The five focused test modules passed: **38 passed, four existing FastAPI lifecycle deprecation warnings**, on the unchanged `cf83743` head. The run used Python 3.11, the normal repository conftest, an isolated local MongoDB database and disabled external providers/background senders/dotenv. The test database was cleaned afterward. Log, JUnit XML and sanitized execution metadata are included.
- Flake8 with `--max-line-length=120` passed on the new script and its test file. The actual CLI dry run exited 0 without connecting or creating its evidence file. Its URI/database were intentionally fake; this validates dry-run behavior, not staging configuration.
- Two included reproduction programs use pure evaluation or fully fake Mongo/HTTP objects. Their recorded failures are offline findings, not staging incidents. The evaluator mutations bypass the separate list-shape defect explicitly to isolate false-positive checks. They are diagnostic probes, not a claim that the repository test suite failed.
- GitHub's six reported checks/statuses were successful when captured. PR #401 remained OPEN, REVIEW_REQUIRED and BLOCKED, with auto-merge disabled. Green CI does not exercise away the reproductions above.
- No repository source, PR setting, merge, deployment or remote datastore was changed by Codex. Authenticated staging specimens, durable audit evidence, provider logs and live cleanup remain unverified. No `--apply` was run by the reviewer against staging or production.

Return a corrected commit and dry-run output for review. Preserve the merged P01-A fix and keep ADM-002 In progress / APG-01 open until their required evidence and acceptance are complete. Review of this head does not accept any unreviewed implementation of P01-I or another packet.

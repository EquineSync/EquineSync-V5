**Codex technical review: REWORK — PR #409 at cba8d8c — 14 October 2026**

The stored functional verification evidence passes review. One new sentence overstates audit persistence and needs a records-only correction. No verifier change, staging rerun, new provider query or new Founder decision is required to resolve this finding.

Reviewed [PR #409](https://github.com/rianray2012-coder/EquineSync-V5/pull/409), exact head `cba8d8c64e0e1b368dc5e9a9563b8d44cc699944`, against base `a0abf682216e2c956e20347930dabd22c6a20e75`. All 23 changed files are under `docs/admin_portal/`; application code, verifier code and tests are unchanged. The checkout was clean at the reviewed head.

**R-409-01 — P2: distinguish attempted audit writes from verified persistence**

Location: `docs/admin_portal/evidence/P01-A/STAGING_OPERATOR_DEMOTION_2026-10-14.md:30`.

The sentence describing sign-in and sign-out says “each with its audit row.” Both routes call the audit writer (`backend/routes/auth.py:790–801` and `928–938`), but `backend/core/audit.py:163–173` explicitly fails open: insertion errors are caught and logged without failing the authentication response. This run's 18 checks verify authentication, authorization, session attribution and refresh-session cleanup; they do not query persisted authentication audit rows. A 200 response and a passing verifier summary therefore do not establish that those audit rows exist.

Replace the relevant sentence with:

> It makes bounded authentication writes: one sign-in and the sign-out of exactly that session. Both authentication routes attempt audit writes; this verifier run did not check whether those audit rows persisted.

This correction is sufficient. Do not add database queries or rerun staging to support a stronger claim. Cowork's pending HTTP application-log check is a separate evidence source and should remain pending until its receipt arrives.

**Nonblocking precision notes**

- At line 44, prefer “The run left no new active refresh session of its own” to “The run left no session of its own behind.” The evidence confirms refresh-row revocation and the absence of new active refresh rows; logout does not immediately invalidate its already-issued access JWT. This is wording guidance, not a request to change logout behavior or use logout-all.
- The archived `demote.sh` already strips the password newline at line 41. Describe it as the retained helper snapshot, including that correction, rather than the exact bytes used for the earlier failed login. Keep the 13 October verification failure in the historical record.

**Evidence that passes**

- The saved summary for run `329a0c37707c4235aac8fdf1fa168154`, 13:59:21Z–13:59:24Z, contains all 18 required check names exactly once, all PASS. Evaluating it with the approved verifier's `passed()` function returns true. The recorded role, two API 403s, logout status, attributed refresh-row revocation, zero new active refresh sessions and no interrupt are consistent.
- The JSON is a formatted transcription of the Founder-pasted summary, with a provenance note. It is not a fresh Codex observation of staging or an independently retrieved provider receipt.
- Approved verifier head `c654f054f84d56193026885110ba5ef74646bb45` and merged `a0abf682216e2c956e20347930dabd22c6a20e75` have identical trees: `e8009d3a890a1b58e950c333d6c9794446e01571`.
- Stored #408 approval pack: 13/13 checksum entries and 14/14 comparisons to the original ZIP pass. Helper index: 8/8 checksums pass; the five earlier helpers, 127 earlier review files and three original staging manifests remain unchanged.
- 14 documentation and role-isolation guard tests pass, with four warnings, using the normal test configuration and an isolated local synthetic database. External providers, background senders and dotenv loading were disabled. Temporary database cleanup completed. `git diff --check` passes. Unchanged verifier tests were not rerun for this records-only review.
- A bounded scan of added records found no unexpected credential or personal-data exposure. This is not a universal secret-scanner guarantee.

GitHub at the review snapshot reports OPEN, REVIEW_REQUIRED, auto-merge disabled and all six checks/statuses successful. Keep auto-merge off until the corrected head is reviewed. Technical review and GitHub approval remain separate.

Cowork Directive 38B remains pending. The two API denials establish neither a browser-flow pass nor every admin route's behavior. D-03 and P01-I remain open; APG-01 remains open. P01-A acceptance and ADM-002 completion are unchanged. Codex did not access staging or vault credentials, alter roles or remote sessions, post a GitHub review, merge, deploy or change merge settings.

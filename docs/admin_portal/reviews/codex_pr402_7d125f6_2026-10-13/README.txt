Codex review of PR402 at 7d125f6, 13 October 2026.
Read the review Markdown and Claude follow-up first.
Decision: REWORK_RECORDS_ONLY. Functional staging specimens accepted within stated limits.
Evidence JSON preserves GitHub snapshots, source hashes and artifact preservation checks.
Original staging evidence is copied byte-for-byte, including pending markers and claims under review.
manifest_consistency.py only imports approved source and evaluates saved artifacts; it does not contact staging.
Guard execution used run_checks_original.py imported with WORK overridden to work/pr402_review_7d125f6,
then run('guards', APG, ['backend/tests/test_service_register_and_stead.py', 'backend/tests/test_platform_role_isolation.py']).
That test runner uses an isolated local MongoDB database and deletes that database afterward.
Do not point reproduction tooling at a deployed datastore or execute archived provisioning/capture helpers.
SHA256SUMS.txt covers every payload file except itself.

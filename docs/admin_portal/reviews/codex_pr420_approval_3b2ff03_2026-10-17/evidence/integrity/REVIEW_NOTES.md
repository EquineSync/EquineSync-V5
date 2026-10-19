# PR #420 3b2ff03: integrity and records review

Exact head `3b2ff03c14963f80d48e3d438d509074e1698cde`; prior reviewed head `f90678981fa43d7e9f7bde7a743207aa8a21e813`; review base `a97a1c0`. This worker owns integrity/records, while root and the runtime workers assess D11 behavior. No source/repository edits, cloud ZIP rehydration or provider actions were performed.

## Source identity and preservation

The new head has exactly one parent, the full f906789 SHA, and adds one commit: no rebase. The nine authored changed files in the supplied snapshot match their exact Git blobs. The merge base with a97a1c0 is a97a1c0. See `source_identity.json`.

`backend/core/audit_policy.py` is byte-identical to f906789, preserving all earlier classification corrections and the named unresolved routes. The #435 ManualPaymentNotApplied class, no-effect exception handler, rejected-receipt projection, and hook rejected-payment flow, execute guard, and REVIEW_REQUIRED disabled condition are preserved byte-for-byte. The authority-fake file is unchanged this round. See `main435_preservation.json`.

The backlog delta changes only ADM-005 and only the three expected cells: status, technical_review_status, verification_status. All 52 rows and headers remain present. See `backlog_cell_diff.json`.

## Archived review integrity

The new `reviews/codex_pr420_delta5_rework_f906789_2026-10-17/` contains exactly 64 files: 63 checksummed files plus SHA256SUMS. All 63 checksums verify. Membership and every byte match the resident original `/tmp/equinesync-pr420-f906789/review_pack`; REVIEW.md also matches the resident delivered markdown. No missing, extra or altered file was found.

This comparison uses the resident original and its delivery-verification receipt. It is not a fresh read of the iCloud output ZIP. See `pack_integrity.json`.

## Test claims and branding

The actual source contains 47 named test functions, nine marked requires_mongo; AD-43 exists, requires _require_mongo, and uses the real admin editor router over the local-Mongo domain/receipt/proof harness. It explicitly exercises readable-but-absent and unreadable-then-absent schedules while a synthetic audit-store insert is paused. It asserts unknown status during the pause, one outcome row after release, matching identity and true/success on the POST, GET and replay, no additional audit read, and one proof/receipt. This is source evidence; root independently executes the backend suite. The audit store remains synthetic, so the test is not live or durable production audit-store evidence. See `test_source_inventory.json`.

The branding implementation and test file are unchanged. Independent execution confirms **14/14 tests pass**, and the active source scan checks **737 files with zero violations**. See `brand_suite.txt` and `brand_scan.txt`.

## Nonblocking wording for the next substantive records touch

Two older labels should be reconciled with the accurate current handoff and build-record test count:

- `docs/admin_portal/PACKET_P01-E_ADM-005.md:387` still labels the acceptance cases as 35. The source now contains 47 cases and the build record correctly says 47.
- `docs/admin_portal/evidence/P01-E/P01-E_BUILD_RECORD_2026-10-15.md:93` says all four frontend files are byte-identical to b7d1026. That sentence described an earlier review point; it is no longer true after the #435 hook rebase and this round's hook/test wording changes. Label the old build/identity comparison explicitly as historical and record newer validation separately. Do not replace an old measured build result with a claim that a new build ran.

Neither wording issue invalidates the exact-head identity or the supplied current result claims. No standalone records commit is needed solely for these notes.

The records still keep ADM-005 incomplete pending classification of 77 unresolved routes, and do not grant Founder packet acceptance, APG-01 closure, policy decisions or staging/production authority. The builder's full-suite counts and ProfileMenu flake diagnosis remain builder-reported unless root independently verifies them.

No blocking finding was identified in this worker's assigned integrity/records scope.

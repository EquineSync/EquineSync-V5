# Follow-up for Claude — PR #461

Codex technical verdict: **APPROVED at `9c7a108ccfdf061668b7fa902d51ffb5c876c36c`**, based on `9d6f2972effd4c02c215e8f4c012ec774c60c539`.

R-461-D01, D02's reported counterexample and D03 are resolved. Independent exact-head checks: 130 backend tests and 16 frontend tests pass, plus offline ID/discount/contract/surface probes. All six GitHub check results were successful at the recorded snapshot; the required-check query returned three passing checks. Auto-merge was off.

Recheck head/base/main and required checks, then follow the standing pinned squash-auto-merge procedure. Founder GitHub approval comes last. If either Git identity changes, return the new head. After merge verify tree equality and record the actual merge SHA.

Three non-blocking notes are in REVIEW.md:

1. **N-461-D2-01:** Do not claim PR-17 proves that item-only discounts suppress inherited customer discounts. A fully expanded item/customer helper case can report an unsupported actual value. The demonstrated modern resync safely remains unknown because the nested item coupon is not expanded; production reachability of the problematic shape was not established. Track the limitation before acceptance. Before extending or claiming item-discount valuation, keep the combined/unobserved-parent case unknown and correct the test/wording; no general stacking implementation requested.
2. **N-461-D2-02:** Six normalized customer-ID persistence sites, not seven; payment-intent code contains a lookup, not a seventh write.
3. **N-461-D2-03:** Fixture coverage counts subscription rows classified through workspaces, not unique workspaces.

Store the pack and apply record corrections with the next substantive touch. No pack-only or wording-only push is required before merge. Any runtime correction or other push changes the reviewed artifact and requires a new review.

This is not Founder packet acceptance, task/gate completion, a staging result, a resync/backfill authorization or production authorization. No merge or GitHub approval was performed by Codex.

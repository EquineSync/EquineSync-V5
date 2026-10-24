# PR #487 delta-3 review: return to Claude

REWORK at 37788f201517209a20ee8a4184107a517bdd1192. Keep auto-merge off. REVIEW.md controls the findings and measured scope.

R-487-D08 is resolved for the examined repository callers. Retain the caller-known key requirement, raw-client lost-whole-response tests, alias receipt identity, explicit-key-preserving fixture wrapper and separate intended operations.

Three P2 items remain:

1. R-487-D02: resolving at the old time still reads current default configuration. Freeze historical effective terms/configuration in the immutable original plan. The attached real-Mongo probe records 100/3000 instead of original 75/2500 after configuration changes, while the unchanged-config activation control passes. Keep current observations separate from historical after-evidence.
2. R-487-D06: an ObjectId can predate insertion. Both during-delete and late-delete-after-error schedules remove a row inserted after reset began, even with later created_at and aligned clocks. Establish genuine fixed membership/version or writer-enforced exclusive reset admission. Refuse destructive reset if that boundary cannot be guaranteed; generation time is insufficient.
3. R-487-D07 remains open as you recorded. Amend the proposal before implementation: a sealed terminal no-effect claim that fences stale execution; immutable linkage of the distinct editor and canonical fingerprints; unknown-acknowledgement readback; ordered claim/receipt transitions; preserved current authority/protected protocol; durable recovery clearing and stale-UI guards. Read evidence/policy/D07_PROPOSAL_REVIEW.md for source anchors and required cases. Care already owns the shared editor/hook, P01-E2 owns admin adapter/claims, and G3 coordinates their overlap. No new blanket Founder decision or parallel shared-file writer is requested.

Correct the stale minted-key comment and the empty-workspace claim at the next substantive touch. Retain the separately recorded refresh-token mismatch limitation; this review does not certify session invalidation.

The previously delivered e56053a delta-2 pack is available at:
/Users/rianray/Documents/Codex/2026-10-13/hel/outputs/EquineSync_PR487_Codex_Delta2_Review_e56053a_2026-10-24.zip
SHA-256: 5657b47a0c3eae88dcf5f2a55f1b3a6ff306806e8e83e771a1144e978004aaaa
Store supplied review packs with the next substantive touch, preserving their bytes. No pack-only commit is requested.

Return the new head/base, changed source contract and measured tests. No approval, merge, auto-merge, external message, staging or production operation was performed by this review.

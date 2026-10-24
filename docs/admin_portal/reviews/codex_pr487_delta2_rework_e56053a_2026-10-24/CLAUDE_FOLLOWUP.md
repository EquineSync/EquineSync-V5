# PR #487 second rework — return to Claude

REWORK at e56053a054bd09bce419aaf02f71a4e6b7b5bbde. Keep auto-merge off.

Four P2 findings remain; REVIEW.md controls the evidence and scope:

1. R-487-D07, narrowed: persist a durable identity-bound no-effect receipt. Deleting a pending receipt loses recovery when the delete acknowledgement or rejection response is lost. Cover the actual held UI, not only direct retry POSTs; absence must never authorize arbitrary replay.
2. R-487-D08, newly numbered: supported canonical callers must know their operation identity before an effect. A lost whole response hides a server-minted key and retry duplicates a support note. Inventory/migrate callers; do not deduplicate by payload or break them blindly.
3. R-487-D02, narrowed: immutable historical result/ledger fields must not come from a later live state. A scheduled barn-fee completion crossed activation on retry and wrote later effective terms under the original timestamp. Keep current receipt observations separate; apply the distinction to user/facility after-evidence too.
4. R-487-D06, narrowed: freeze genuine reset membership/version boundaries. Highest ObjectId, sequential max scans and absent timestamps all delete newly created records. Keep uncertain same-key HOLD and preserved audit history.

The previous current-authority, read-only completed replay, original fee input/actor, delayed scalar-write fence, stale-owner/one-plan, sibling-inventory, privacy wording and rewrap pagination controls passed. Retain them.

Update the stale payout retry comment. Track the bounded suspend token-schema/cutoff follow-up without misrepresenting its pre-existing portion as this delta's replay bug. Coordinate shared editor contract changes with the existing owner; no other chat's unreviewed implementation is adopted here. No Founder decision, acceptance, gate closure, staging/production operation or permission expansion is requested.

Return measured results and exact new head/base. Do not arm on this verdict.

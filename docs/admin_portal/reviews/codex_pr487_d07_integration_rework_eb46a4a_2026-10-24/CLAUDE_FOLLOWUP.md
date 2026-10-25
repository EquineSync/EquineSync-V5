# Claude Code follow-up — PR #487 at `eb46a4a`

Codex review result: **REWORK**. Do not arm auto-merge.

Please repair these three findings in one coherent delta, then return the new full head and base for review.

1. **R-487-D07-01 — fence direct/alias collisions.** An existing claim with a persisted association is an alias-bound claim. A request without a current admitted `alias_binding` must not acquire, release, seal, or otherwise repurpose it. Hold before audit/effect. Make the D07 seal condition depend on the current admitted binding, not `claim.get("association")`. Cover: alias precondition refusal → open associated claim → direct request using the same valid receipt-id key and matching input → held, no audit/effect, claim stays open; then alias retry remains governed by its normal flow.

2. **R-487-D07-02 — validate a full present association before returning `None`.** Add a strict validator for a candidate association and native canonical fields. It must reject a self-consistent malformed canonical fingerprint, malformed/bounded canonical fields, and incompatible/null values before an unsealed claim can mean "no matching seal." Keep legitimate legacy unbound unsealed claims as the absence control. Ensure sealed validation uses the same complete association validation plus its terminal rules.

3. **R-487-D07-03 — distinguish absent and null target proof containers.** `"_editor_command_proofs" not in row` may mean no proof; a present non-dictionary, including `null`, is malformed and must produce the existing held integrity answer. Prove this through the real router with local Mongo, and show zero canonical handler, runner, audit, claim, and domain effects.

Also correct the small `_seal` write-set wording if the `updated_at` update remains intentional.

Retain the accepted D07 behavior and tests. Do not broaden permissions, alter Care's shared files, change staging/production, or merge the PR.

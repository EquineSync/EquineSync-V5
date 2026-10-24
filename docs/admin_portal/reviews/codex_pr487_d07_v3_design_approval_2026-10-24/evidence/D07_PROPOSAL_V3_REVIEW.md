# D07 proposal v3 — bounded design review

Reviewed 24 October 2026. Input: `/Users/rianray/.codex/attachments/b7d03c6c-f631-4ab2-9faf-f9a08e342c67/Pasted text.txt`, compared with the received v2 and `D07_PROPOSAL_V2_REVIEW.md` from the 10216db review. Static proposal comparison only; no new source, runtime, service or CI audit.

**Verdict: the two sequencing clarifications are addressed, and all six prior concepts are preserved. No actual contradiction or additional design blocker was identified within this bounded comparison.**

## Sequencing dispositions

1. **Seal before release — resolved in the proposal.** Lines 23 and 29–33 place the bound-alias branch inside the canonical runner, under its original lease and before OPEN release or exception escape. The alias receives only the confirmed witness; it cannot reacquire a released claim and infer non-effect. Direct keyed requests retain their OPEN/retry behavior.
2. **Atomic ownership invalidation and terminal guards — resolved in the proposal.** Lines 25 and 30–32 require an exact non-null lease, RUNNING state and absent effect marker, atomically write the terminal binding and clear ownership, verify terminal state/binding/cleared ownership by readback, forbid later transitions (including sibling settlement and release/cleanup), and bypass generic release/settlement. An unconfirmed seal produces no witness.

## Six concepts retained

| Concept | v3 anchors |
|---|---|
| Durable, fenced terminal no-effect; OPEN or absent proof is insufficient | 12–33 |
| Distinct editor/canonical fingerprints with immutable server-built binding | 35–42 |
| Unknown acknowledgements require exact positive readback | 43–45, with ownership readback at 25/31 |
| Seal before receipt CAS; completed receipts protected; contradictions held; GET has no domain effect; missing receipts stay unknown | 46–53 |
| Current authority first, protected protocol exclusive, admin opt-in default off | 54–57 |
| Persist private recovery state before releasing UI; preserve context/attempt guards | 58–65 |

The positive-proof completion sentence at line 50 is bounded by the explicit contradictory-proof hold at line 51; it does not authorize completing a sealed-no-effect contradiction.

Existing Care/P01-E2 ownership and coordinator serialization remain unchanged (6–10, 84–85). The requested evidence now expressly includes direct-key compatibility and sealing under the original lease (81–82).

This disposition is approval of the proposed semantics only. It does not close runtime R-487-D07, approve PR #487, or establish the implementation. Care's concrete callable/witness-schema agreement remains the next coordination step expressly requested by the proposal, followed by implementation and the listed evidence. No additional Founder decision is introduced.

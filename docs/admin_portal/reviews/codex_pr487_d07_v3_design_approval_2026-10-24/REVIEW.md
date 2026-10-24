# D07 proposal v3 — design approval

**DESIGN APPROVED for implementation coordination.** Proposal v3 resolves both sequencing clarifications from the review of PR #487 at `10216db`. No further blocking semantic amendment is requested within this proposal's scope.

24 October 2026. This approval applies to the received proposal bytes, SHA-256:

`6bd7ad9d9df9c8a803324c625074605cc83be453513d7fd74526dfa738d9226e`

It is a design approval, not approval of PR #487 or an implementation. **R-487-D07 remains open until the integrated code and required evidence are reviewed. Keep auto-merge off.** The dispositions of D02, D06 and D08 at the previously reviewed `10216db` are unchanged; this turn does not recheck live GitHub state or approve a later code head.

## What v3 resolves

| Prior clarification | v3 section 1a |
|---|---|
| Seal before the runner releases ownership | The alias-specific canonical runner branch attempts and confirms the seal while it owns the lease, before OPEN release or exception escape. The alias receives only a confirmed typed witness and never reacquires a released claim to infer non-effect. Direct-key refusal/retry stays unchanged. |
| Invalidate ownership atomically and protect terminal state | The seal requires the exact non-null lease, RUNNING state and no effect marker. The same write creates the immutable terminal binding and clears the lease and expiry. Readback confirms terminal identity and cleared ownership; takeover, effect, settlement and cleanup cannot reopen it. Generic release/settlement cleanup is bypassed. |

The six earlier concepts remain intact: durable terminal non-effect evidence; distinct explicitly bound fingerprints; unknown-acknowledgement readback; ordered receipt transition with completion/contradiction safeguards; current-authority and protected-protocol boundaries; and recovery-state persistence plus stale-response checks before UI release. An unconfirmed outcome remains held. The proposal preserves the future evidence cases, including stale/released ownership, direct-key compatibility and unchanged legacy/protected registrations.

## Next work under the existing assignments

1. **Care and P01-E2 agree the concrete callable and witness schema** within this approved contract. Care owns shared editor/receipt/hook symbols; P01-E2 owns canonical claims, binding and the admin alias.
2. **G3 serializes the shared changes.** Keep the shared capability default-off; enable it only for the intended admin registrations when their integration is ready. Retire the interim receipt deletion with that integration.
3. **Implement and run the proposal's evidence matrix**, then return the exact integrated head/base and measured results for Codex review. The shared implementation alone does not close D07.

No new Founder policy decision or writer assignment is requested. This review does not record agreement on behalf of Care or G3, and sends no message to another chat.

## Evidence boundary

This was a static comparison of the received v3, the preserved v2 and the preceding review's two clarifications. The prior delta-4 review pack verified **52/52 checksums**, and its v2 review note matches the resident note byte-for-byte. No runtime test, source edit, service operation, GitHub approval/merge change, staging action or production action was performed. The attached pack preserves the received proposal and comparison evidence.

This design approval establishes no Founder acceptance, ADM-005 completion, APG-01 closure or release authorization. Store the approval with the next substantive implementation/records touch; no pack-only commit is requested.

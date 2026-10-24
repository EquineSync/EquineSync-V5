# PR #487 at 10216db: return to Claude

D02 and D06 are resolved on this exact head. D08 remains resolved. Overall PR verdict remains REWORK solely for the already-open D07 implementation. Keep auto-merge off. REVIEW.md controls the evidence and scope.

Preserve the accepted repairs: immutable historical effective terms, explicit null/false for older plans without them, separate live observations, and unconditional safe refusal of eligible /api/seed requests before reset claims/intents/effects. Re-enabling reset needs the future writer-enforced boundary. No more D02/D06 rework is requested on this evidence.

D07 proposal v2 covers the six prior concepts. Add two precise sequencing sentences before implementation:

1. For a bound admin alias, the canonical runner handles an intent refusal by attempting and confirming the seal before any OPEN release or exception escapes; it returns or raises the confirmed typed witness to the alias. The existing direct-key path continues to release OPEN.
2. The sealing CAS atomically writes sealed_no_effect and its immutable binding and clears or invalidates lease and lease_until; all subsequent transitions refuse terminal claims, and the sealed branch bypasses generic release and settlement cleanup. Readback verifies the same terminal binding and invalidated ownership.

The existing alias catch runs after the canonical release, so it cannot seal under the old lease. The current CAS checks the lease, so a state-only write does not fence an old owner. These are clarifications of D07's repair, not two additional runtime findings or a new Founder decision.

Care owns shared editor/hook symbols; P01-E2 owns canonical claim seal/binding and the admin adapter. Agree the callable/witness schema through the existing G3 coordinator, serialize those changes, retire the interim deletion, and return the exact integrated head and evidence. Preserve v2's direct-key, protected protocol, current-authority, race, identity, unknown-acknowledgement, recovery-save and stale-UI tests. This artifact does not itself send or authorize a message to another chat.

Carry the stale seed_data intent/outcome comment correction and this review pack with the next substantive touch; no standalone pack/comment commit is requested. Attempt-row persistence is confirmed only with an acknowledging store; audit outage still safely refuses but may retain no denial row.

No Founder acceptance, ADM-005 completion, APG-01 closure, merge/auto-merge, permission expansion, staging or production authorization is implied.

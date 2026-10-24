# PR #487 — review of canonical ACK correction 1

24 October 2026. **Narrow REWORK of the written canonical contract. D07-ACK-02 is resolved in the document. D07-ACK-01's validation order is corrected, but its binding definition needs one final clarification.** This is not a review of new implementation code. Care's released default-off shared work can continue; the unchanged shared contract needs no amendment or Founder decision.

Reviewed received correction SHA-256: `29276d41108470b8e537a213a282d315ff3b0cea8513a4f9fe11405a00d9c05d`. It replaces items 3 and 4 of the original ACK (`9f229a58b5991acb077de923043d65735520be528d221352cfedd6eb0935a707`) and explicitly leaves the other items standing. Care's amendment remains `42e0e09fc56e1fada36aa9978e6432196a9efdb56ff9b949925357d2c3e622ba`. Exact received bytes are preserved in this pack.

## Dispositions

| Item | Result at document level |
|---|---|
| D07-ACK-01: validate before reporting no seal | The intended behavior is corrected: recognized state, canonical identity/mapping and any present binding are checked before None; valid legacy absence of a binding is preserved; null/malformed/mismatched bindings, duplicates and read failures hold. One binding-versus-witness contradiction below prevents full closure. |
| D07-ACK-02: unconfirmed alias admission | Resolved. Lines 34–53 require a hold before the canonical handler/runner, prohibit claim acquisition, canonical intent, effects and direct fallback, and preserve genuine direct requests and both ContextVar tokens' finally cleanup. Lines 64–67 retain healthy-backend zero-invocation/effect controls and all eleven aliases. |
| Prior test and integration obligations | Retained as plans. No tests were collected or run for this document review; no implementation has been approved. |

## Remaining D07-ACK-01 clarification — binding is not the terminal witness

**Locations:** `evidence/Received_Correction_1.txt:26–29`; `evidence/Shared_Contract_Amendment.md:81–105`; `evidence/Original_Canonical_ACK.txt:31–32,93–95`.

Correction line 26 requires a present binding to be the closed object of Care section 3. That object includes `reason="intent_refused"` and the exact persisted `sealed_at`. Line 29 then requires that binding to exist immutably when an unsealed alias claim is created, with the seal only rechecking it. The original ACK still says the reason and timestamp are created at sealing, and item 6 still says the seal writes the binding.

These commitments cannot all hold literally. At claim creation there is no confirmed refusal or seal timestamp to copy. A literal implementation would have to invent premature terminal fields, reject a valid running claim for missing fields, or mutate the supposedly immutable object later. The positive/nonsealed control therefore still lacks one consistent concrete representation.

This is a narrow clarification of the canonical internal representation, not a request to change Care's public witness schema or to redesign the protocol.

### Concrete repair

Define the stored immutable **association binding** separately from the **terminal witness**:

1. The binding consists of the section-3 association fields only: `receipt_id`, `proof_key`, `request_id`, `adapter`, `action`, `actor_id`, `barn_id`, `editor_fingerprint`, `context`, `base_version`, `claim_id`, `action_id`, `canonical_action`, `resource_type`, `resource_id`, `canonical_fingerprint`. It is a closed object; retain each field's strict type, bound, equality and missing-versus-null rules. It contains no `schema`, `reason` or `sealed_at`.
2. Alias admission supplies the immutable editor association from the acknowledged stored receipt. The canonical runner adds its own identity and fingerprint when it creates the claim. An unsealed claim can then carry a complete valid association without claiming a refusal or a seal. Legitimate legacy unsealed claims without binding remain valid absence controls.
3. A successful seal compares the already-stored association under the required running lease and no-effect preconditions, persists `reason` and `sealed_at` with the terminal state and cleared ownership, and leaves the association unchanged. Correct the superseded item-6 sentence explicitly rather than saying every other item is unchanged.
4. Only after the full sealed-claim validation and exact readback does the callback assemble Care's unchanged closed witness: fixed `schema`, the association fields, and the exact persisted seal `reason` and `sealed_at`. No invented timestamp, normalized timestamp or missing-to-null conversion. No witness before a confirmed seal.

An equally precise internal representation is possible, but it must make the creation-time and seal-time fields explicit and preserve the unchanged witness contract. The above is a concrete minimal option the builder can adopt without a new policy decision.

### Evidence to retain for the implementation review

Alongside the already planned controls, demonstrate that a newly created running alias claim has a valid immutable association but no seal reason/timestamp; its reader returns None only after applicable validation. Then show that a seal leaves that association unchanged, stores terminal evidence once, and exports the exact complete witness from persisted fields. Lost-acknowledgement readback must use the stored timestamp. Continue malformed/present-binding, legacy/no-binding, contradictory positive-proof, terminal-fence and all-eleven-alias tests. These remain planned obligations, not passing tests.

## Boundaries and current published state

Read-only GitHub checks during this review confirm PR #487 is still `10216db42a0766d5659138f9d2b2bbbb2f2ec9ce`, on current main `e19b538c7907c6d3d770d3162ea94e00f8db482b`. The PR is open, mergeable but blocked/review-required, auto-merge is off, and the six reported checks succeeded. Those results cover the published pre-implementation head, not this proposed contract or future D07 changes. The timestamped status receipt is included.

Care's default-off local implementation continues under its existing G3 release. The existing Claude writer retains canonical/alias ownership. Shared source must be qualified and actually merged to main (through predecessor qualification or a separately reviewed transplant) before Claude consumes it. No unpublished source copy or second writer is authorized by this review.

**D07 remains open.** Return the small wording clarification, then the exact integrated source head/base and execution evidence under the existing order. No product source, decision register, PR approval/merge setting, service or deployment was changed. No message was sent to another chat. Received files and the prior sealed review pack were not edited; the prior pack's 12 checksums and the unchanged Care contract hash were verified.

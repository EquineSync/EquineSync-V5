# Independent review of canonical ACK correction 1

2026-10-24. Written-contract review only. No source edits, services, tests, GitHub changes, implementation approval, or external messaging. References below are one-based physical lines.

## Reviewed inputs

- Correction: `/Users/rianray/.codex/attachments/fb90cea8-d7d3-4068-bd38-d32ab6d5a2bf/Pasted text.txt`; SHA-256 `29276d41108470b8e537a213a282d315ff3b0cea8513a4f9fe11405a00d9c05d`.
- Prior findings: `/private/tmp/equinesync-pr487-d07-ack-review/review_pack/REVIEW.md`; SHA-256 `a13cded4e5a1ada0cf9a0df1622ab7ce7b22ada89876a724bf4266338b6d522c`.
- Care contract: `/Users/rianray/LocalDev/EquineSync-family-execution-20261019/Task6_G3/Assignment_Execution_20261024/D07_Contract_Intake/Care_Sealed_Packet/Shared_Contract_Amendment.md`; independently recomputed SHA-256 remains `42e0e09fc56e1fada36aa9978e6432196a9efdb56ff9b949925357d2c3e622ba`.
- Original ACK, previously reviewed: `/Users/rianray/LocalDev/EquineSync-family-execution-20261019/Task6_G3/Assignment_Execution_20261024/D07_Contract_Intake/Canonical_ACK_20261024/Received_Canonical_ACK.txt`.

## Disposition

**D07-ACK-02 is resolved at the written-contract level. D07-ACK-01's original validation-order issue is addressed, but the corrected item is not ready to close because it introduces an inconsistent binding lifecycle.** Nothing here establishes implementation correctness or D07 closure.

### D07-ACK-02 — written correction sufficient

Correction lines 34–41 require receipt admission before any canonical handler/runner call and enumerate unread, missing, nonpending, malformed, mismatched and unconfirmed cases. Lines 42–49 explicitly hold those cases without canonical dispatch, claim acquisition, intent, effect, retry, fabricated witness, or direct fallback. Lines 51–53 preserve token-specific cleanup and actual standalone direct-key OPEN/refusal/retry behavior. Planned tests at lines 64–67 explicitly use a healthy backend and instrument zero canonical calls, covering the previous evidence gap.

These commitments meet prior REVIEW lines 32–34 and Care line 107. The planned tests remain uncollected/unrun (correction line 55); this is written-contract resolution only.

### D07-ACK-01 — original bypass corrected; one new contradiction remains

Correction lines 17–27 put recognized state, identity, mapping and any present binding validation before `None`; explicit null bindings fail. Lines 18 and 29 preserve legitimate pre-integration/direct no-binding rows. Lines 58–60 add the requested controls and invalid-evidence cases. This answers the original bypass described in prior REVIEW lines 11–24.

However, **correction line 26 requires every present binding to be the complete closed Care section-3 object, while line 29 requires that binding to be recorded immutably at alias claim creation and merely rechecked at seal time.** Care's closed witness includes `reason="intent_refused"` and the exact persisted, timezone-explicit `sealed_at` text (Care lines 83 and 102–103); the timestamp cannot be regenerated or normalized. A newly running alias claim has not yet undergone the refusal/seal whose evidence those fields represent.

The alternatives under the current wording are inconsistent:

- Omitting or nulling `reason`/`sealed_at` at creation violates the required closed witness schema. The corrected callback then treats an otherwise legitimate unsealed alias as malformed; with positive evidence, correction line 31 and Care table line 53 hold instead of completing.
- Filling them provisionally fabricates seal evidence before its terminal event, and cannot represent the actual later seal timestamp under the retained field-source commitment (original ACK line 32).
- Adding/changing them at seal time contradicts line 29's immutable same-binding requirement.

There is also an explicit retained-clause conflict: correction line 8 says every other ACK item stands, but original ACK item 6, line 94 still says the seal CAS writes the full binding together with reason and sealed_at. Line 29 instead says the seal rechecks the same binding rather than writing a new one. This must be reconciled in the written canonical commitment before implementation.

### Narrow remedy; no Care schema amendment needed

Clarify the private stored association separately from the exported strict witness, or retain the original seal-time binding write. Either option must state which immutable association fields exist before sealing, when terminal reason/time first become durable, and how the final full witness is assembled and validated only after a confirmed seal. Pre-seal immutable identity must not pretend to be a completed seal witness. Align retained original ACK item 6 with that exact choice.

A concrete canonical-private representation is the 16 association fields from Care section 3, excluding `schema`, `reason` and `sealed_at`: `receipt_id`, `proof_key`, `request_id`, `adapter`, `action`, `actor_id`, `barn_id`, `editor_fingerprint`, `context`, `base_version`, `claim_id`, `action_id`, `canonical_action`, `resource_type`, `resource_id`, `canonical_fingerprint`. Validate this closed association with the same applicable types and exact sources. Compose the final witness only from that immutable association, the fixed schema literal, and the confirmed persisted seal reason/time; independently validate the complete unchanged Care witness before exporting it. This requires explicit replacement of correction lines 26–29 and alignment of retained original ACK item 6, not a shared contract amendment.

The previous correction did **not** require every newly created unsealed claim to acquire a full witness binding. Valid unsealed/no-binding rows must continue to return `None` after applicable native validation; a present malformed/mismatched binding must still hold. Preserve standalone direct-key behavior and legitimate historical unsealed rows with no binding.

### Focused future qualification

1. Read a newly created running alias claim before a seal and prove its valid applicable association yields `None`, with no invented terminal seal fields.
2. Let that admitted alias succeed normally: valid positive proof plus valid absence of seal must complete, without a binding-format false hold.
3. On genuine intent refusal, prove the seal first records its actual reason/time and that confirmed readback exports the complete Care witness with exact persisted timestamp and unchanged association.
4. Keep malformed/null/mismatched present-binding and sealed missing-binding hold cases, legacy unsealed/no-binding `None`, and true-direct retry controls.

All qualification scenarios are **Not run**. This is one narrow canonical binding-lifecycle correction; it does not reopen the accepted shared schema, observer table, terminal fences, public shape, hook contract, facility-disable seam, or ownership/order.

# D07 canonical implementation clarifications

24 October 2026. For the existing Claude P01-E2 writer and its retained Codex reviewer. This is an engineering clarification of Care's already accepted strict contract; no Founder policy choice is reopened. The received canonical ACK is retained unchanged as `Received_Canonical_ACK.txt`, SHA256 `9f229a58b5991acb077de923043d65735520be528d221352cfedd6eb0935a707`.

The ACK accepts Care amendment `42e0e09fc56e1fada36aa9978e6432196a9efdb56ff9b949925357d2c3e622ba` without field changes and supplies the previously missing source mapping, unique lookup, canonical test paths, facility-disable seam and strict positive observer. Those are sufficient to continue the default-off shared implementation. Two details in the canonical-side description must be made consistent with that unchanged contract before opt-in or integrated approval.

## D07-ACK-01: distinguish a valid unsealed claim from malformed evidence

ACK item 3 returns `None` for any single claim whose state is not `sealed_no_effect`, before its sealed-only validation. Care section 1 requires malformed, mismatched or unavailable evidence to hold. A malformed candidate cannot become authoritative absence merely because its state differs.

Validate the unique candidate's applicable identity, self-consistency, action/resource mapping and recognized state before returning `None`. A legitimate unsealed claim may have no alias binding and establish absence of a seal; if a binding is present, validate its type and association even on an unsealed row. Unknown/malformed state or present malformed/mismatched binding raises `CommandEvidenceUnavailable`. Zero candidates remains authoritative absence; duplicate candidates and failed reads remain held. Do not invent a requirement for valid direct-key claims to contain an alias binding.

Add explicit negative cases for unsealed candidates with malformed state, wrong mapping/identity and present malformed/mismatched binding, alongside valid unsealed/no-binding and no-candidate cases. All are Not run until executed against the actual candidate.

## D07-ACK-02: an unbound alias must stop before the canonical call

ACK item 4 says a missing/unacknowledged/mismatched stored receipt sets no binding and allows the canonical runner to behave as a direct caller. This can permit a healthy canonical operation to execute when the required alias association was not established. The unchanged Care contract requires acknowledged stored-row binding before entering the canonical alias path.

In the alias adapter, hold before calling the canonical route/runner when the stored-row read fails or the row is missing, not pending, mismatched, malformed or otherwise unconfirmed. Do not silently fall back to direct-key behavior. No claim acquisition, audit intent, domain effect, retry grant or fabricated witness follows from this branch. The existing truly direct keyed request path retains its OPEN/refusal/retry behavior. Continue resetting both ContextVars with their own tokens in `finally` whenever they were set.

Add cases with a healthy canonical backend proving no canonical runner/effect invocation after each binding-admission failure, plus cancellation/nested-context cleanup and unchanged legitimate direct-key behavior. All are Not run until executed.

## Integration requirements retained

- Care owns the default-off shared wrapper/hook and its two new test files; no admin opt-in in the shared PR.
- The existing Claude writer owns canonical seal/fences, both observers, stored binding, all eleven alias opt-ins, facility disable conversion and its canonical/alias tests. No second canonical writer is assigned.
- Facility disable conversion must preserve its validation, critical class, step-up, already-disabled conflict, changed-fields audit and response semantics, with the explicit direct-caller Idempotency-Key requirement tested.
- Preserve separate fingerprints, no coercion, exact readback after uncertain writes, both evidence observers before terminal publication and immutable terminal fences.
- Shared source must merge through its own reviewed PR first. The existing Claude branch then consumes that published main change; unpublished shared source is not copied into PR #487.
- Return the exact integrated head/base, immutable source/test evidence and a confirmation that these two clarifications are implemented. D07 remains open and auto-merge remains off.

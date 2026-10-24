# Independent D07 ACK reconciliation

Date: 2026-10-24

Scope: read-only comparison of the received canonical ACK against Care's offered shared contract. This note identifies two proposed-contract discrepancies. It does not assert defects in implemented code, validate current PR/GitHub state, accept an implementation, close D07, authorize a source lease, or reopen unrelated agreed semantics. No source was edited, no services or tests were run, and no GitHub or external messaging actions were taken.

## Exact sources reviewed

1. `/Users/rianray/LocalDev/EquineSync-family-execution-20261019/Task6_G3/Assignment_Execution_20261024/D07_Contract_Intake/Canonical_ACK_20261024/Received_Canonical_ACK.txt`
   - SHA-256, independently recomputed: `9f229a58b5991acb077de923043d65735520be528d221352cfedd6eb0935a707`.
2. `/Users/rianray/LocalDev/EquineSync-family-execution-20261019/Task6_G3/Assignment_Execution_20261024/D07_Contract_Intake/Care_Sealed_Packet/Shared_Contract_Amendment.md`
   - SHA-256, independently recomputed: `42e0e09fc56e1fada36aa9978e6432196a9efdb56ff9b949925357d2c3e622ba`.

Line references below are one-based physical lines of these exact files. The received ACK itself says it is written agreement on its author's side, not implementation or D07 closure (ACK line 4); Care's document remains a contract proposal (Care line 3).

## D07-ACK-01 — Validate the single candidate before classifying absence

**Disposition: supported, with an explicit legacy/unsealed boundary.**

### Precise discrepancy

- ACK section 3, lines 53–60: bounded lookup and duplicate refusal are suitable, but line 59 returns `None` for one row whose state is anything other than `sealed_no_effect`.
- ACK lines 61–66: self-consistency, canonical mapping, and binding validation are introduced only for a sealed row. The unconditional state branch therefore precedes those checks. ACK line 66's promise that a present malformed/mismatched/off-type binding raises does not fix that earlier bypass as written.
- Care section 1, lines 37–41: `None` means successful authoritative absence; unread, ambiguous, malformed, or mismatched evidence must hold. The recognized-seal/invalid-binding sentence is an explicit minimum, not permission to classify all malformed nonsealed candidates as absence.
- Care's observation table, lines 47–53: malformed/unavailable evidence must prevent either terminal transition. A valid positive proof plus successfully absent seal may take the completion path, making the difference between `None` and unavailable material.
- Care section 3, lines 105–107: canonical validation and unique selection remain P01-E2-owned. This does not require converting every historical unsealed row into the new sealed witness schema.

### Consequence if adopted literally

A malformed or mismatched single candidate can be reported as authoritative absence merely because its state is nonsealed, missing, off-type, or unrecognized. That weakens the shared observer's hold rule: alongside positive evidence, it could permit completion where the contract calls for holding unavailable evidence. With no positive evidence, it still misclassifies the observation even though the receipt remains unresolved. This is a contract-path consequence, not an observed implementation failure.

### Narrow correction

Preserve the existing read-error, zero-candidate, and duplicate-candidate outcomes. For exactly one candidate, validate the candidate's applicable native identity, canonical field shape, recognized state, self-consistency and receipt/allowlist association before choosing `None` versus witness. Validate any present binding against its intended schema and exact stored receipt association, without coercion, regardless of whether the candidate is sealed.

Then apply the state-specific result:

- A legitimate, valid nonsealed canonical row returns `None`; that result says only that no matching sealed witness is confirmed.
- A legitimate legacy/unsealed row may have **no binding**. Absence alone must not be turned into an error, and sealed-only reason/timestamp/lease-clearing constraints must not be imposed on an otherwise valid nonsealed row.
- A present malformed, mismatched, or off-type binding raises `CommandEvidenceUnavailable`, including on a nonsealed row.
- Missing/off-type/unrecognized state, failed native identity/self-consistency, or mismatched canonical association raises `CommandEvidenceUnavailable` rather than falling through to `None`.
- A sealed candidate additionally requires the complete strict sealed witness and terminal invariants, including a valid binding; a missing binding on a sealed row holds.

The exact native validation should follow the accepted canonical representation and state rules; this correction introduces no new canonical state, field representation, lookup index, or legacy binding migration.

Suggested replacement for the broad line-59/line-61 split:

> One candidate: validate its applicable native identity, recognized state, canonical association and any present binding first. Malformed or mismatched evidence raises CommandEvidenceUnavailable. A valid nonsealed candidate returns None; a legitimate legacy/unsealed candidate is not required to possess a binding. A sealed candidate must additionally pass every strict sealed-witness invariant, including its complete binding, before returning the witness.

### Required qualification tests, not run

1. Exactly one legitimate nonsealed row, with no binding, returns `None`; include a representative admitted legacy row. Verify that sealed-only fields are not required of it.
2. Exactly one nonsealed row with a valid applicable binding returns `None`.
3. Exactly one nonsealed row with each of malformed, off-type, and receipt-mismatched present binding raises `CommandEvidenceUnavailable`.
4. Exactly one candidate with missing/off-type/unknown state, failed self-consistency, or wrong actor/action/resource-type mapping raises instead of returning `None`.
5. A valid sealed row returns the strict witness; a sealed row with missing/invalid binding or a failed terminal invariant holds.
6. Preserve zero-row `None`, failed-read unavailable, and two-row ambiguity refusal, including mixed sealed/nonsealed candidates.
7. At the shared observation boundary, valid positive proof plus an invalid nonsealed candidate holds and performs no terminal CAS or public success/retry release. Positive proof plus a legitimate valid nonsealed/no-binding row retains the existing completion path subject to the agreed completion checks.

ACK line 119 already lists broad callback cases, but it needs the explicit nonsealed invalid-evidence and no-binding legacy distinctions above.

## D07-ACK-02 — Stop an unbound alias before canonical dispatch

**Disposition: supported; retain a separately invoked direct-key path.**

### Precise discrepancy

- ACK section 4, lines 70–73 correctly requires retrieving and validating the acknowledged pending receipt before constructing the binding.
- ACK line 77 then says a missing, unacknowledged, or mismatched row sets no binding and allows the canonical runner to proceed without the alias seal branch, releasing OPEN on refusal as for a direct caller.
- Care section 3, line 107 explicitly says that absent/unconfirmed receipt binding never reaches the canonical alias path. It separately preserves direct keyed OPEN/refusal behavior.
- ACK lines 93 and 105 make binding presence the seal-branch condition and describe direct requests as having no binding. That alone cannot distinguish an actual standalone direct call from an alias whose prerequisite failed.

### Consequence if adopted literally

Failure to establish an alias's prerequisite is silently converted into direct-call semantics. The canonical runner can be entered without the required receipt association; ACK line 77 specifies a refusal fallback but does not prevent acquisition or the healthy-intent/effect path. Holding the editor receipt and withholding retry after refusal does not restore the missing dispatch precondition. This is an inconsistency in the proposed control flow, not evidence that current source behaves this way.

### Narrow correction

At the alias execute boundary, require a successful acknowledged stored-row lookup and every agreed receipt/binding validation before making the canonical call. If the lookup fails, acknowledgement cannot be confirmed, the row is absent/nonpending, or the row/required binding fields fail validation, raise the agreed evidence-unavailable/held outcome **before canonical dispatch**. Do not invoke canonical acquisition, intent, effect, release, settlement, or the direct OPEN fallback for that alias attempt. The wrapper may already have attempted to insert the receipt; this correction does not claim the entire request performed no writes.

Construct/freeze the binding from the exact stored row only after validation. Install the alias key and binding for the call together and retain the already agreed token-specific `finally` reset on every exit. A failed nested alias must not accidentally reuse an outer binding. No new ContextVar design is requested here; only the precondition and existing lifetime rules must be explicit.

Standalone direct requests remain separately admitted through the direct route with no alias context/binding. Their intent refusal may release OPEN and their same-key retry may run after audit recovery, exactly as ACK line 105 provides. Do not globally require every direct request or historical unsealed claim to have an editor receipt binding.

Suggested replacement for ACK line 77:

> If the alias cannot confirm the exact acknowledged pending receipt and construct its valid immutable binding, it raises CommandEvidenceUnavailable and remains held before invoking the canonical route/runner. It never downgrades to the direct-key path. Standalone direct keyed requests retain their separate OPEN/refusal and retry behavior. Alias key/binding tokens are reset in finally for every dispatched call.

### Required qualification tests, not run

1. Alias stored-row lookup returns missing, raises/read acknowledgement is unknown, returns nonpending, or disagrees with an identity/context/base field: each holds before canonical dispatch.
2. Include malformed/off-type required binding inputs, especially the stored fingerprint; no normalized-command fingerprint replacement is allowed.
3. Spy/assert no canonical route/runner invocation, claim acquisition, intent evaluation, effect marker, domain effect, release, or settlement for each failed-binding alias case. No retry grant or success is exposed. This assertion is limited to canonical work after the alias boundary, not the wrapper's prior receipt write.
4. A valid stored-row binding dispatches normally and retains the agreed success/refusal/lost-acknowledgement behavior.
5. Existing cancellation, exception, nested and sequential ContextVar tests verify token restoration; specifically a failed nested alias cannot dispatch with its parent's binding or leak context to a later standalone direct call.
6. A genuine standalone direct keyed request, with no alias context/binding, still releases OPEN after intent refusal and retries with the same key once audit is healthy. The correction must not turn that case into a binding-required failure or an alias seal.

ACK's planned direct test at line 117 and binding-related cases at lines 130–131 are useful but do not expressly prove the pre-dispatch hold and healthy-audit no-effect case for a missing binding.

## Reconciliation boundary

Both items should be returned as narrow ACK wording/control-flow corrections before treating the canonical/shared agreement as complete. The existing unique-selection strategy, accepted witness representation, observer ordering, seal/readback/fences, compact/public response, hook behavior, facility-disable seam, ownership/order, direct-key semantics and no-binding legacy/unsealed allowance need no broader reopening from this review.

All listed tests are required future qualification scenarios and are **Not run** here. The authoritative output of this task is this independent contract-reconciliation note.

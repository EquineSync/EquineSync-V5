# Care D07 shared contract: accept with concrete amendments

2026-10-24. **Care accepts the v3 design and offers the following amended sections 1, 3 and 4 for P01-E2 agreement through G3.** This is a contract proposal, not joint agreement, implementation acceptance, a source lease, or D07 closure. No Founder policy decision is needed. PR487 auto-merge remains off; this lane did not query or change it.

## Exact authority and source

- Received callable draft: `2dcf4743eb7938c206eac12512393fe1b09575c61acafcdd68d03b9c1bc443d2`.
- Exact approved-proposal v3 attachment, independently read: `6bd7ad9d9df9c8a803324c625074605cc83be453513d7fd74526dfa738d9226e`. Its resident Markdown rendition has a different hash `f969e973dcdc4fc7bc1660f96e05392f571aa93da606b2f33f9e01d39517b83b`; it is not relabeled as the approved bytes. Approval status is G3's reported decision; approval-file bytes were not read here.
- G3 concrete review, incorporated in full: `070b948a51fc683ac8b4462a33904c0a04028031ec11ccecee42149cfca759f3`, D07-C01–06.
- Read-only local composition: `1dd0790db7e17fdaf436ac0b3d561a0cb1a6f47c`, tree `261b44ddb3968bad2917ffc58b39cf7578425466`. This is not a claim about GitHub main.
- Shared wrapper SHA `d84589a9a1a6c9520862525329f4a55efcc70b85c496a0ba386ca86ecf623b6a`, blob `5390ae0a1cad7b599593d0d5f3201363462dcd7e`; hook SHA `4b19700f8593cf714d7454279f8e6519dc5521ae7d2349023a78f65a70145ca9`, blob `83967b143aa2affa2208545922445d29837099fd`. Both match the accepted Care candidates exactly. Source copies and complete pins are retained in this packet.

## 1. Shared callable and state contract

Proposed public server signatures (not yet implemented):

```python
class CommandNotApplied(Exception):
    def __init__(self, witness: dict): ...

class CommandEvidenceUnavailable(Exception):
    """Server-only: evidence cannot be confirmed; never a retry grant."""

def register_editor_command(router, *, ..., protected_receipt_handler=None,
                            receipt_handler=None, not_applied=None): ...

# P01-E2-owned callback; one exact async signature, no arity guessing:
async def confirmed_not_applied(db, user, receipt_row: dict) -> dict | None: ...
```

`CommandNotApplied` retains a detached immutable snapshot of its witness, so later mutation of the constructor argument or a returned property cannot change the comparison. It is server-only and never serialized. The wrapper passes a detached exact stored-row snapshot to callbacks; callback mutation cannot change the wrapper's expected identity. No callback, schema or authority is selected by request input.

`not_applied=None` preserves every existing registration. A non-None non-callable is a registration error. An opted-in registration also requires callable `reconcile`; an omitted positive-proof reader is not evidence of absence. Combining the opt-in with **either** `protected_receipt_handler` **or** `receipt_handler` raises `ValueError` before route registration. The new branch is for the agreed admin legacy registrations only; their opt-in stays P01-E2-owned. Complete-response protocols, original-scope transport, financial/lesson exceptions, default projections and legacy audit behavior retain their separate contracts.

`confirmed_not_applied` performs reads only. Existing `authorize` precedes it on initial POST, same-request POST and receipt GET. `user` is the current authorized reader; it must not replace the original actor/barn stored on the receipt. Existing fingerprint mismatch and unknown-receipt behavior remain intact. A deleted receipt remains 404; no reconstruction, deletion, replay, claim acquisition or domain mutation occurs during recovery.

Its outcomes are distinct:

1. A strict witness means the unique canonical claim is confirmed terminal `sealed_no_effect`, with exact immutable binding, `intent_refused`, no effect marker and invalidated lease ownership. Canonical field validation belongs to P01-E2; the wrapper independently checks every editor field against its stored row.
2. `None` means a successful authoritative lookup established **no matching sealed witness**. It is not proof that no domain effect occurred.
3. Unread, failed, ambiguous, malformed or mismatched evidence raises `CommandEvidenceUnavailable`. Other unexpected exceptions also hold. A recognized seal with an invalid binding must never become `None`. Preserve the existing `reconcile(user, context, row)` signature. For the opted-in interpretation, it returns `None` only after a successful authoritative lookup found no positive proof; a positive result is a mapping with `state="completed"` and a nonempty `result` accepted by the existing bounded projection validator. Other returned states/shapes or an unread/failed lookup hold rather than count as absence. P01-E2 must confirm its existing observer has these semantics or adapt it in its own alias file; no shared arity guessing or permissive no-op observer.

### Observe before finalizing

For opted-in registrations, split the current `recover` observation from terminal receipt writes. The current implementation writes completed immediately at wrapper lines 747–753; copying that order is not acceptable.

| Confirmed positive evidence | Confirmed seal | Decision before any terminal CAS |
|---|---|---|
| yes | yes | Held integrity review; no terminal transition |
| yes | no, with successful seal lookup | Existing completion path |
| no, with successful proof lookup | yes | Exact rejection CAS/readback |
| no | no | Remain unresolved; never execute again |
| either lookup unavailable/malformed | any | Held unknown; no terminal transition |

The immediate typed-refusal path checks read-only positive evidence too, re-reads the canonical seal, and requires the detached returned witness to equal the exception witness after independent validation. The exception alone is insufficient. The fresh execute-success path treats the valid result as positive evidence and checks for a conflicting seal before completing or exposing success. Success plus seal is integrity review, not retryable rejection. A pending recovery uses `reconcile` only as a read-only observer before either CAS.

Completed rows are never rewritten by D07: a newly observed seal suppresses public success and holds integrity review. For a stored D07 rejected row, revalidate the canonical seal/full association and observe positive evidence before exposing retry; unconfirmed or contradictory evidence holds without changing the terminal row. Other rejection codes retain their original handling. The ordinary audit-status refresh may proceed only after the opted-in contradiction checks succeed; D07 does not change its result semantics.

`integrity_review` is a **held response reason**, not a new receipt lifecycle state or a generic permission to write a marker. Use HTTP409 `detail.code="editor_receipt_pending"`, `detail.reason="integrity_review"` and a fixed safe message. No success or retry grant, witness, claim payload or canonical resource data is disclosed.

### Exact terminal transition and lost acknowledgements

The rejection CAS matches the stored physical `_id`, `state="pending"`, `fingerprint` and exact editor association (actor, barn, request, adapter, action, context and base version). Expected values come from the immutable stored-row snapshot, not current form data. It sets only state, fixed rejection code, compact proof, literal `retry_with_new_request=True` and a generated `rejected_at` value. It never overwrites completed/rejected, removes the receipt or changes its original identity/fingerprint.

After a normal return **or a raised/uncertain write**, attempt exact readback. Accept only a row with the same full editor association and fingerprint, `state="rejected"`, exact code, literal retry flag, exact compact proof, and valid rejected timestamp. A concurrent identical rejection is idempotent and may retain its earlier valid timestamp; do not insist it equals this caller's newly generated time. A concurrent completed row beside the confirmed seal is held as integrity review. Missing, still pending, changed binding, another rejection or failed readback stays held; do not claim the durable row is unchanged or still pending merely because the write raised. No automatic repeat CAS after an uncertain write; a later authorized recovery may observe again.

The completion CAS also requires the exact original association and pending state, with readback checked before exposure. A concurrent D07 rejection beside positive evidence is held as integrity review; do not overwrite it. Check the relevant opposite evidence on terminal readback before public release. These checks detect observed contradictions; they do not prove cross-collection exclusion. P01-E2 must still prove its sealed state cannot be taken, released, settled or crossed by a stale effect owner.

### Hook behavior

This is a new **legacy-envelope** branch after the unchanged request_id/adapter/action echo checks, gated to `!domainProtocol`. It recognizes only the exact public rejection shape below, with literal `true`; malformed/extra fields or a domain-protocol response hold. No fabricated P0 echo fields or change to the domain result validator.

Before saving and again after awaiting it, require captured operational/subject context, exact `pendingRef.current === attempt`, and the same `attemptGeneration`. Capture that generation for the request/check, not freshly from a replacement attempt inside a later response. Reject stale or cross-attempt results even when actor, subject and request strings look the same.

The baseline is the actual `execute(..., version)` argument for a fresh attempt, or the retained/restored recovery `baseVersion` for receipt GET. Associate it in memory with that exact attempt and generation when the attempt is assigned/restored; do not fall back to a later rendered baseVersion. Use the existing saved recovery baseVersion across reload, without expanding the persisted pending-attempt schema. Missing/unusable association holds. Snapshot the appropriate retained form and baseline for the current attempt; do not restore an old response's form into a newer form/context. Preserve `{...recoveryMetadata, form, baseVersion: attemptedBaseline, pendingCreate: null}` successfully before clearing the same pending attempt. No success callback, accepted-action cache entry, source-review sentinel or form reset.

Only then clear pending, record the resulting cleared generation, invoke `onRejected` once, and recheck current context/cleared generation after any callback or await before showing the fixed message. A reentrant callback may create a replacement attempt; never overwrite its state or message. Callback failure must not turn a confirmed rejection into success or run an effect. A failed/unknown recovery save or changed context/attempt/generation never clears a replacement pending attempt or publishes a new-request-ready message. The next deliberate submit receives a new request id; it is not sent automatically.

These response-side guards do not alone prove that an older in-flight private save cannot overwrite newer recovery storage. Implementation qualification must verify the existing protected-save API's ordering/context behavior with the admitted fixture; no new recovery storage ownership or guarantee is inferred here. If its concrete semantics cannot preserve the required attempt across a stale save, report the exact additional seam before changing any unlisted file.

## 3. Concrete witness schema offered to P01-E2

Closed strict JSON object: exactly the keys in this table, no coercion, arrays, dates as objects, arbitrary metadata or raw payload. Total UTF-8 JSON <=8192 bytes. Strings are checked without normalization; limits are character counts. Missing and explicit null remain distinct.

| Field | Exact type/bound and source |
|---|---|
| schema | literal `admin_action_not_applied/v1` |
| receipt_id, proof_key | lowercase64hex; both exactly stored receipt `_id` |
| request_id | existing `[A-Za-z0-9_-]{6,128}` and exact stored value |
| adapter, action | nonblank string1–128; exact stored fields |
| actor_id, barn_id | nonblank string1–256; exact stored fields |
| editor_fingerprint | lowercase64hex; exact stored fingerprint, never recomputed |
| context | exact object `{adapter,subject_id,record_id,source_version}` |
| context.adapter | exact stored context adapter, also equal top-level adapter |
| context.subject_id, context.record_id | string<=256 or explicit null; exact stored values, no missing-to-null conversion |
| context.source_version | string1–128; exact stored value |
| base_version | string1–256; exact stored value |
| claim_id, action_id | nonblank string1–256; exact canonical stored fields |
| canonical_action, resource_type | nonblank string1–128; exact canonical fields |
| resource_id | nonblank string1–256, or explicit null only when the canonical field is explicitly null |
| canonical_fingerprint | lowercase64hex; exact canonical fingerprint, independent of editor fingerprint |
| reason | literal `intent_refused` |
| sealed_at | string1–64, ISO8601 with explicit timezone; exact persisted text, not regenerated or normalized |

The context deliberately includes the adapter already stored by the shared wrapper (line779). This is a concrete amendment to the draft's three-field sketch, not a new permission scope. The canonical callback validates its native claim ID type and all canonical fields before exporting this closed string representation; no generic `str()` coercion or hash-derived replacement ID. **P01-E2 must ACK that these exact bounds/nullability/representations fit its canonical source or return a concrete field amendment before implementation.** No administrative source body was inspected by Care for this agreement.

P01-E2 also ACKs unique canonical selection. `find_one({proof_key: receipt_id})` alone is insufficient. Its implementation must use an established unique identity or bounded ambiguity detection and fail closed on duplicate candidates; no new live index is inferred. The alias retrieves and validates the exact acknowledged stored editor row rather than recomputing the editor fingerprint. Its ContextVar token is reset in `finally`; absent/unconfirmed receipt binding never reaches the canonical alias path. Canonical seal exceptions must still perform exact readback and must bypass generic OPEN release/settlement even when confirmation fails. Direct keyed requests keep their separate OPEN/refusal behavior.

## 4. Stored compact proof and public shape

`no_effect_proof` is exactly `{schema,claim_id,action_id,reason,sealed_at}`, copied from the validated witness using the same types/bounds, <=2048 UTF-8 bytes. This is reference metadata (schema, reason and timestamp are not IDs), not an authority grant or a substitute for the full association validation above. No full witness, context, form or canonical payload is added to the shared receipt. No proof field is rendered.

The opted-in public rejection is exactly:

```json
{
  "state": "rejected",
  "request_id": "<original request_id>",
  "adapter": "<original adapter>",
  "action": "<original action>",
  "rejection_code": "command_not_applied",
  "retry_with_new_request": true,
  "message": "Nothing was saved by this action. Submit it again."
}
```

`receipt_view` must expose this only through the validated opted-in path; any optional internal presentation flag defaults off. It never derives permission to retry from `rejection_code` alone. All existing non-opted and complete-response envelopes remain unchanged.

## Ownership and order

Care ACKs sole shared authorship of the proposed future delta:

1. `backend/core/editor_commands.py`: exception, strict witness validation, opt-in registration/recovery/CAS/presentation only.
2. New `backend/tests/test_editor_command_not_applied.py`: synthetic shared-contract cases.
3. `frontend/src/hooks/useRegisteredEditor.js`: isolated legacy D07 branch and exact attempt/baseline bookkeeping.
4. New `frontend/src/hooks/useRegisteredEditor.notApplied.test.jsx`: focused hook cases.

These new test paths are proposed, not a new file reservation. Existing domain-receipt, registered-editor, manual-payment, hook, original-scope and audit tests are regression inputs and remain unedited. No input_recovery, authority, stylesheet, provider, audit or schema/index edit is proposed.

P01-E2 remains sole writer of `backend/core/admin_action_claims.py` and `backend/core/admin_editor_commands.py`, its canonical/alias tests and its existing evidence pack. Care does not reserve those paths or certify their current implementation. P01-E2's concrete test filenames should be supplied in its existing delta-4 packet rather than invented here. Care's W1 seven-path candidate has no file overlap; its uncommitted source is preserved unchanged. Care serializes any later shared edits with its own editor/hook candidates. G3 owns cross-lane collision refresh, exact lease, composition and release.

Next: P01-E2 ACK/amend canonical field representation, unique selection, stored-row/ContextVar binding and the callback through G3; G3 accepts the four-path shared delta/test plan; Care implements/reviews default-off shared behavior; P01-E2 adopts it and retires `_release_refused` in the same canonical change. No admin opt-in occurs from this packet. Original family acceptance cases remain Not run.

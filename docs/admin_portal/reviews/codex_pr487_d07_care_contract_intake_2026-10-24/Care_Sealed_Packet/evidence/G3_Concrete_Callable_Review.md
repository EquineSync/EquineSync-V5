# D07 concrete callable integration review

**Amend the concrete draft within the accepted v3 design. No new Founder product choice is needed.** Reviewed 2026-10-24T10:44:41.605158+00:00 against shared source at `1dd0790db7e17fdaf436ac0b3d561a0cb1a6f47c`. Care retains the shared editor/hook; Claude retains P01-E2 canonical claims/alias; G3 serializes integration. No source was edited and no tests/runtime were run.

Draft: `2dcf4743eb7938c206eac12512393fe1b09575c61acafcdd68d03b9c1bc443d2`. Exact resident v3 proposal: `6bd7ad9d9df9c8a803324c625074605cc83be453513d7fd74526dfa738d9226e`.

## D07-C01: One callback signature

The shared registration calls async not_applied(db,user,receipt_row), while confirmed_not_applied is offered as (db,receipt_row) and passed directly. That is an arity mismatch.

**Required amendment:** Standardize async confirmed_not_applied(db,user,receipt_row), or explicitly provide the three-argument adapter. Current user is supplied after existing authorize and is not substituted for the original receipt actor. Define exact bounded witness types/keys and compare the context projection intentionally: stored context currently contains adapter as well as subject_id,record_id,source_version.

Source: Draft sections1 and2.

## D07-C02: Observe both kinds of evidence before either terminal write

Current recover writes completed as part of reconciliation. Running that first and only then checking the seal can complete a known contradiction. The draft immediate CommandNotApplied branch also has no positive-proof check before pending→rejected.

**Required amendment:** For opted-in registrations, split read-only proof observation from receipt finalization. Observe positive proof and the exact no-effect witness before selecting a terminal CAS on every relevant new-execute/recovery path. Both present means a held integrity-review response, with no automatic terminal transition. Revalidate exact CAS readback and concurrent completion; never overwrite completed. State whether integrity_review is a held response/marker while the lifecycle state stays unchanged, rather than silently adding a new shared receipt state.

Source: Draft section1 recover/command; v3 section4; editor_commands.py:747-755,823,868-872.

## D07-C03: Confirmed absence must differ from unavailable evidence

None is defined as cannot confirm a witness, which collapses no seal, failed read and binding mismatch. With positive completion evidence this can hide an unread or contradictory seal.

**Required amendment:** Reserve None for an authoritative no-matching-seal result. Raise a typed held/unknown result for read failure, malformed or mismatched claimed binding, or ambiguous identity. Propagate that hold without completing/rejecting. Validate a bounded detached witness against the actual stored receipt and canonical claim; do not accept self-equality of mutable caller data as validation.

Source: Draft section1 callable contract and recover; v3 sections3-4.

## D07-C04: Uncertain writes require exact readback, not unchanged-row assertions

Any failure leaves the row as it is and the plain-refusal path do not specify the approved lost-ack handling. A write can land before raising; ordinary exception escape may skip readback or re-enter generic OPEN release/cleanup.

**Required amendment:** On seal or receipt CAS exceptions, still attempt exact readback and accept only the confirmed same terminal binding/state/proof. Otherwise hold unknown without claiming pending or unchanged durable state. The bound alias refusal branch must bypass generic release/settlement on both confirmed seal and uncertain seal outcome; never reacquire/reseal a released claim. Direct keyed requests retain their separate OPEN behavior.

Source: Draft sections1-2; v3 sections1a,3.

## D07-C05: Preserve both existing complete-response protocols

The draft excludes protected_receipt_handler but omits the newer receipt_handler domain protocol, which returns before the legacy command/recover path. Combining it with not_applied would silently bypass the opt-in or mix incompatible envelopes.

**Required amendment:** Reject registration with not_applied plus either protected_receipt_handler or receipt_handler, and reject a non-callable non-None not_applied. Keep the default off and opt in only the agreed admin legacy registrations. Add preservation/rejection controls for both complete-response modes.

Source: Draft section1; editor_commands.py:687-724.

## D07-C06: Explicit UI attempt identity and baseline source

current() checks operational/subject context, not legacy-admin pending-attempt identity. The existing receiptCurrent adds identity/generation only for domainProtocol. Also baseline in value(null,baseline) is undefined in the offered callable; execute can be given a version different from the rendered baseVersion.

**Required amendment:** For this legacy rejected branch require the captured pendingRef identity and generation, in addition to current(), before preservation and again afterward. Define baseline as the actual attempted version on immediate POST, or the retained/restored version for receipt GET, and preserve the correct form snapshot. Await preserve successfully before clearing pending/calling onRejected. A failed or stale save must not clear a replacement attempt or publish a new-request-ready message. Cover same-context attempt replacement and explicit version override/reload as well as context switches.

Source: Draft section1 hook; v3 section6; useRegisteredEditor.js:59-69,88-100,190-218; useProtectedDraft.js:106-130.

## Remaining concrete bindings

Claude should pin the witness field types/bounds and unique claim selection, and define the alias’s stored-receipt read plus ContextVar reset in `finally`. Care should validate a detached exact schema and keep the public proof hidden. The existing execute callback does not receive `receipt_row`; its adapter must retrieve that exact acknowledged row rather than recompute the editor fingerprint. No universal guardian or new product-authority rule is implied.

Keep the v3 evidence matrix, adding explicit controls for domain-protocol registration conflict, positive-proof/seal checks before either CAS, unknown versus absent witness reads, same-context attempt replacement and overridden/restored baseline. Original acceptance counts and D07’s open status remain unchanged.

The design-approval Markdown/ZIP were offloaded locally, not denied. Their approval status/hashes are attributed to G3’s readback; the exact resident v3 proposal was read and hash-verified. This is a bounded integration review, not a replacement PR487 security review.

Detailed source pins and findings: [Concrete_Callable_Review.json](/Users/rianray/LocalDev/EquineSync-family-execution-20261019/Task6_G3/Assignment_Execution_20261024/D07_Contract_Intake/Concrete_Callable_Review.json), SHA256 `ed74ff5bfdc2dfe8113794188e2806cf4396cd25c2e564786fa694fc003a0185`.

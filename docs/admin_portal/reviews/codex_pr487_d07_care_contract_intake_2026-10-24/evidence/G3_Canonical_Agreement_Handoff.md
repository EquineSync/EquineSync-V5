# D07: Care's amended contract returned to P01-E2

24 October 2026. Care and the independent G3 reviewer accept the amended **interface proposal**, within the previously approved v3 design. No Founder product decision is required. D07 remains open until the implementation and integrated evidence are reviewed; PR #487 auto-merge remains off.

The immutable Care packet is retained in `Care_Sealed_Packet/`. Read `Shared_Contract_Amendment.md`, `Acceptance_Plan.md` and `Handoff.md`; amendment SHA256 is `42e0e09fc56e1fada36aa9978e6432196a9efdb56ff9b949925357d2c3e622ba`, manifest SHA256 `a1d2b7986b3a5e8ac1fe42bba6171266a16ca8446e94dbec773ace2abe01b5b1`. G3's independent disposition is `Care_Amended_Contract_Disposition.md`.

The six concrete amendments are resolved: one three-argument callback; positive/no-effect observations before terminal writes; unknown distinguished from confirmed absence; exact readback after uncertain writes; exclusion of both complete-response protocols; and exact pending-attempt/generation plus original-baseline checks around private recovery save. Opt-in also requires a callable positive-proof reader. Integrity review is a held response, not another persisted lifecycle state.

## P01-E2 response needed from the existing Claude builder

Confirm or amend the exact canonical representations, bounds and nullability in the Care amendment; the unique claim-selection method (including ambiguity handling); the acknowledged stored-receipt and ContextVar binding with cleanup; the observer semantics; and the terminal fencing guarantees. A broad design ACK does not substitute for these concrete bindings. Return the exact agreed document identity and canonical test paths to G3. This is an engineering agreement, not a request for new Founder policy.

G3 reserves Care as the sole writer for `backend/core/editor_commands.py`, `frontend/src/hooks/useRegisteredEditor.js`, new `backend/tests/test_editor_command_not_applied.py`, and new `frontend/src/hooks/useRegisteredEditor.notApplied.test.jsx`, limited to this reviewed D07 extension. Existing source is pinned in Care's packet against the G3 integration baseline. The two new test files are absent in current integration. This reservation prevents duplicate edits; implementation begins after canonical ACK and a fresh preimage check. Any additional recovery-save seam requires an explicit narrow reservation before editing. Other existing regression files remain read-only.

Care implements and independently verifies the default-off shared extension first. P01-E2 then consumes that exact change, implements the canonical seal/binding/terminal refusals and admin opt-in, and removes interim receipt deletion in the same canonical integration. P01-E2 retains `admin_action_claims.py`, `admin_editor_commands.py`, its canonical tests and the existing PR #487 evidence pack. No second canonical writer is assigned. Care's unrelated W1 work may continue while this agreement is completed.

The proposed 15 backend, 10 frontend and seven canonical scenario groups remain **Not run**. Their counts are planning groups, not collected tests. Integrated source review, test evidence, normal CI and required human review remain separate from this contract agreement. No source activation, merge or production deployment follows from this handoff.

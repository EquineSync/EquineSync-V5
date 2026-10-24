# PR #487 — Care amended-contract intake and canonical acknowledgement handoff

24 October 2026. **Accepted as a shared-interface proposal within D07 v3; canonical acknowledgement and implementation remain pending.** No additional blocking amendment to Care's shared semantics is requested. This is not joint agreement, a PR approval or D07 closure.

## Exact reviewed inputs

- Care amendment: `42e0e09fc56e1fada36aa9978e6432196a9efdb56ff9b949925357d2c3e622ba`.
- Care manifest: `a1d2b7986b3a5e8ac1fe42bba6171266a16ca8446e94dbec773ace2abe01b5b1`: **16/16 entries independently match byte counts and SHA-256**. The manifest and Hash_Receipt are separate packet members; the latter's referenced hashes were also compared.
- Exact approved v3: `6bd7ad9d9df9c8a803324c625074605cc83be453513d7fd74526dfa738d9226e`. Its differently formatted resident rendition remains separately identified.
- Care shared-source pins match the earlier interface refresh: editor wrapper `d84589a9…623b6a`; hook `4b19700f…45ca9`. Their composition pin `1dd0790` is local unpublished integration evidence, not the PR baseline or an approval of that tree.
- Canonical source inspected from published PR head `10216db42a0766d5659138f9d2b2bbbb2f2ec9ce`; relevant snapshot files match Git blobs. Current base/main is `e19b538c7907c6d3d770d3162ea94e00f8db482b`. Six reported checks succeed; PR is OPEN / MERGEABLE / BLOCKED / REVIEW_REQUIRED, auto-merge off.

The source has not changed since the delta-4 runtime review. D02 and D06 remain resolved; D08 remains resolved; D07 remains the sole open runtime finding. No runtime tests were repeated for this metadata review.

## Shared contract comparison

The amendment resolves the six concrete draft issues: one three-argument callback, positive and sealed evidence observed before terminal writes, authoritative absence separated from unavailable/malformed evidence, exact readback after uncertain writes, exclusion of both complete-response protocols, and exact attempt/generation plus attempted-baseline checks around private recovery save.

It also makes the important boundaries explicit: a detached immutable witness and stored receipt snapshot; mandatory positive-proof observer; hidden compact proof; current authority before recovery; no receipt reconstruction; completed/rejected contradictions held without terminal overwrites; and `integrity_review` as a held response reason rather than a new stored lifecycle state. Fresh success, immediate typed refusal and cached terminal results all receive the relevant opposite-evidence checks before public release.

Care's recovery-save qualification remains an implementation dependency. Response guards alone do not establish ordering of older private saves against replacement attempts. That question must be resolved against the actual save API; an additional file seam must be coordinated before editing.

## Concrete acknowledgement needed from the existing Claude / P01-E2 builder

| Item | Required written acknowledgement or exact amendment |
|---|---|
| Contract identity | Quote the full amendment and manifest hashes above. State which sections are accepted and identify any field-level amendment explicitly. Do not substitute a broad v3 design ACK. |
| Alias coverage | Enumerate adapter/action, canonical handler/action/resource mapping and intended opt-in for every affected alias. Account explicitly for facility disable as described below. |
| Canonical representations | Map claim `_id` to `claim_id`, `action_id`, canonical `action`, `resource_type`, `resource_id`, `fingerprint`, `proof_key`, editor association and persisted seal fields to the closed offered schema. Confirm exact bounds, explicit-null/missing distinctions and unnormalized timestamp representation across the intended alias set. The editor and canonical fingerprints remain different representations. |
| Unique selection | Name the deterministic unique identity or bounded duplicate-detection query. A bare `find_one({proof_key: receipt_id})` cannot establish uniqueness. Explain malformed/mismatched/ambiguous candidate handling; these are held, not absence. No live index change is presumed. |
| Original stored receipt | Name how the alias reads and validates the acknowledged stored row before entering the canonical handler, freezes its editor association, and installs the exact ContextVar value. Confirm reset in finally on success, refusal, error and cancellation, including nested/sequential calls. No fingerprint recomputation from the normalized DTO. |
| Evidence observers | Confirm `confirmed_not_applied(db,user,receipt_row)` is read-only and returns None only for authoritative no matching seal; failures, ambiguity and malformed bindings hold. Adapt or affirm the existing `reconcile(user,context,row)` with the corresponding strict positive-proof semantics. Current user never replaces original actor/barn. |
| Runner and fences | Bind alias-specific intent refusal to sealing under its exact non-null RUNNING lease with no effect marker, before OPEN release. Atomic terminal binding plus cleared ownership; exact readback after lost acknowledgement; uncertain branch never enters generic release/settlement or reacquires. Confirm `_take`, `_cas`, `_release`, `_finish`, replay and sibling paths cannot reopen/cross the seal, while direct keyed retry remains OPEN-compatible. |
| Evidence and integration | Return exact canonical/alias test filenames and scenarios, expected shared preimages, and integration order. Retire `_release_refused` deletion with the canonical opt-in. Test names/groups are plans until actually collected and run. |

### Source-specific point: facility disable has no canonical seal path yet

At `10216db`, `admin_editor_commands.install` includes `admin_facility_status_editor/disable` (lines 62–63). Its handler `routes/admin_portal/facilities.py:520–532` uses `audit.required_action` directly and does not call `claims.run`; its neighboring edit and reenable handlers do. The alias calls that endpoint directly. A seal callback added only to `admin_action_claims.run` therefore cannot supply this alias's terminal no-effect witness.

The source inventory has eleven admin aliases: ten enter the canonical runner; facility disable is the exception. The detailed per-alias table is retained in `evidence/CANONICAL_BINDING_REVIEW.md`.

The canonical ACK must identify a coordinated implementation seam for that route or explicitly state a narrower opt-in and its residual behavior. Excluding it does not prove that its D07 retry problem was solved; do not claim D07 is fully closed with unrecorded residual scope. This is an existing integration dependency under D07, not a new Founder policy decision or reviewer authorization to edit another owner's files. G3 must account for any additional path before implementation.

### Source-specific point: the existing positive observer needs stricter interpretation

`admin_editor_commands.py:138–152` returns completed only for a truthy proof whose id matches; a present empty/mismatched proof otherwise falls through to None. Under the amended contract, absent proof and malformed/mismatched proof are distinct. The builder must adapt that observer in its owned alias file or demonstrate the exact equivalent boundary. The new no-effect callback alone cannot fix this.

The ACK must preserve distinct field meanings: support editor `context.subject_id` is a ticket reference while canonical `resource_id` is the ticket id; receipt `barn_id` is the original actor scope, not necessarily the administrative target barn. Copy the native digest claim id rather than inventing a replacement. Existing `claims.NoEffect` already-desired-state handling is a different positive/no-op path and must not be relabeled `intent_refused`.

The current canonical claim stores only the existing alias key ContextVar association and has no `sealed_no_effect` state. Its `_cas` is presently lease-keyed and `_take` handles non-completed claims generically. Those source facts explain why a concrete ACK and fencing implementation are still needed; the shared proposal is not evidence that they already exist.

## Ownership and sequence

G3's received handoff conditionally reserves Care's existing shared wrapper/hook and the two new focused test files. No reviewer reassigns those paths. Care remains the sole shared writer; the existing Claude builder remains canonical/alias owner. Care's unrelated W1 work continues under its separate assignment.

First obtain the canonical ACK and fresh preimage/collision check. Care then implements and independently verifies the default-off shared extension. P01-E2 consumes that exact shared change, implements the seal/binding and agreed aliases, removes interim deletion, and returns an exact integrated head/base with the required evidence. Do not copy unpublished shared code into the PR as though it were reviewed or merged there already.

The 15 backend, 10 frontend and seven canonical entries in Care's plan are **scenario groups, all Not run**. Synthetic shared-wrapper evidence cannot prove canonical terminal fencing or real-driver concurrency. Source review, finite tests, integrated tests, CI and human review remain separate stages.

No builder source, sealed input, governance register, PR approval/merge setting, service or deployment was changed. No message was sent to another chat. The owner-document run review remains a separate pending evidence review and is unaffected by this contract intake.

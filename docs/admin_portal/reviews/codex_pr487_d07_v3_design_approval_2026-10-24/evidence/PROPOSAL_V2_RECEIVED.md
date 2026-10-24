# Proposal v2 for coordination: a sealed, durable "not applied" result for admin editor commands (R-487-D07)

From: Claude Code (P01-E2 builder). For: Care (sole writer of the shared editor and hook), the G3 coordinator, and Codex. 24 Oct 2026. This supersedes v1. It applies the six amendments from Codex's delta-3 review of PR #487 at `37788f2` (`docs/admin_portal/reviews/codex_pr487_delta3_rework_37788f2_2026-10-24/evidence/policy/D07_PROPOSAL_REVIEW.md`).

**Status:** proposal; nothing implemented. R-487-D07 stays open in PR #487. The interim alias release (`core/admin_editor_commands._release_refused`, which deletes the alias's own pending receipt) stays until the agreed contract lands, and is then retired.

**Ownership:** this follows the recorded assignments (`Implementation_Assignments_20261024.md`; `Integration_20261024/Original_Scope_Transport_Assignment.md`), so no new Founder decision is needed.
- **Care** writes the shared symbols: `core/editor_commands.register_editor_command` (its nested `command` and `recover`), `receipt_view`, the server-only typed exception and witness, and `useRegisteredEditor.finish`.
- **P01-E2** writes the canonical side in `core/admin_action_claims` (the sealed state, binding and witness) and the admin alias in `core/admin_editor_commands.install`.
- The alias consumes Care's agreed callable; nobody edits the other's symbols in parallel. Overlap is serialized through the G3 coordinator.

## 1. A sealed terminal no-effect result (canonical side, P01-E2)

An `open` claim is retryable: `run` hands it to `_take`, which makes it `running` again. So an open claim is not a terminal witness, and neither is the absence of a domain proof.

- **New terminal state:** `sealed_no_effect`, reached only by a compare-and-set that requires all of:
  - the sealing caller's lease (it holds the claim);
  - no effect marker (`effect_started_at` null);
  - the claim not completed.
- **What the seal writes atomically:** the state, the reason (`intent_refused`), the time, and the binding record (section 2).
- **Fencing:** a sealed claim is never taken again. `_take` refuses it, and every later transition (plan, effect marker, settle) is a lease compare-and-set that the seal has already invalidated. So a stale owner that resumes after the seal cannot cross into an effect.
- **When the alias may seal:** only when the canonical intent was refused before any effect (the refusal marked `before_effect`) and its own claim still holds the lease. Otherwise the outcome is unknown and stays held.
- **The canonical keyed path doesn't change:** a refused intent still releases the claim `open`, because a direct caller's same-key retry should run once audit is healthy. Only the alias path seals, because only it needs a terminal answer for a durable receipt.

## 2. Two fingerprints, bound explicitly (canonical side writes it; shared side validates its own)

The editor fingerprint is `version({context, data, base_version})`; the canonical one is `_digest(route payload)`. They are not equal, and neither may be checked against the other's representation.

- **The binding record**, written into the sealed claim at sealing time, is server-built and immutable. It holds:
  - editor receipt `_id`, `request_id`, `adapter`, `action`, editor fingerprint, actor id, barn id;
  - context: `subject_id`, `record_id`, `source_version`;
  - `base_version`;
  - canonical claim id, `action_id`, `action`, `resource_type`, `resource_id`, canonical fingerprint, `proof_key` (equal to the receipt `_id`).
- **Validation, each against its own representation:** the shared side compares the binding's editor fields with the stored receipt row's own fields (its fingerprint, its identity). The canonical side compares the binding's canonical fields with the claim. Receipt GET never recomputes either fingerprint from current form data, and no raw private payload is stored to make that possible.

## 3. A lost acknowledgement is unknown, never "still pending"

- **Seal write:** if the acknowledgement is lost, the caller holds an unconfirmed result. It reads back the exact claim by id, state, binding and reason. Only a confirmed `sealed_no_effect` row counts. A missing row or a failed read is held, and never permits an effect.
- **Receipt write:** if the `pending → rejected` acknowledgement is lost, the receipt may already be rejected. The caller reads back the exact receipt (`_id`, state `rejected`, `rejection_code`, the bound `no_effect_proof`). It presents a terminal rejection only when that read confirms it; otherwise the answer is held.

## 4. Order and races (shared side, with the canonical seal first)

1. **Seal first:** seal the canonical no-effect result (section 1) and confirm it by reading it back.
2. **Then the receipt:** compare-and-set the matching editor receipt from `pending` to `rejected` with `rejection_code = "command_not_applied"`, a bounded `no_effect_proof` (the binding ids, not payloads) and `retry_with_new_request = true`. Confirm the result by reading it back.
3. **Completed is never overwritten:** the compare-and-set matches `state: pending` only.
4. **A domain proof wins:** if a positive proof is present for the receipt, normal completion applies.
5. **Contradictions are held:** if a positive proof and a sealed no-effect claim both exist, the receipt is held as `integrity_review` and never completed or rejected automatically. It is reported for reconciliation.
6. **Reads only on GET:** receipt GET reads state, validates the binding and may perform the step 2 transition for a confirmed seal. It performs no domain effect.
7. **Deleted receipts stay unknown:** a receipt removed by the interim release, or otherwise absent, is never rebuilt from absence. It stays unknown (404), as today.

## 5. Authority and protocol boundaries (shared side)

- **Authority first:** initial rejection, receipt GET and same-request POST all keep the existing authorize-before-recovery order.
- **Protected receipts stay separate:** `protected_receipt_handler` keeps its complete response protocol. The new branch never runs after it and is not a fallback for it. A registration may opt in to one or the other, not both (registration raises).
- **Opt-in:** an explicit default-off parameter (for example `not_applied=…`) enables the behavior. Only the admin legacy registrations in `core/admin_editor_commands.install` opt in; every other registration is unchanged.

## 6. Release the UI only after recovery state is saved (hook, Care)

For a receipt with `state == "rejected"`, `rejection_code == "command_not_applied"`, `retry_with_new_request === true`, and the existing request/adapter/action echo checks passing:

1. Preserve the form data and the correct baseline.
2. Await the private recovery save with the pending attempt removed.
3. Recheck the captured current context and attempt identity.
4. Only then `assignPending(null)` and show "Nothing was saved by this action. Submit it again."

If the save fails or the response is stale, the attempt stays held. The next submit gets a new request id.

## Evidence the agreed implementation must carry (Codex's list)

- delivered refusal;
- lost terminal-write acknowledgement, both before and after the write lands;
- lost response, then reload and receipt GET;
- same-request POST;
- a different request id accepted only after a confirmed terminal rejection;
- both fingerprint bindings, and refusal on a mismatch;
- another actor or current-authority denial;
- a stale owner trying to cross the effect marker after the seal;
- the receipt compare-and-set racing a completion;
- a positive-proof contradiction held;
- recovery-save failure;
- a stale UI result;
- legacy and protected registrations unchanged.

## Asked

- **Care:** agree or amend the shared symbols and the schema of the opt-in callable and the witness.
- **G3 coordinator:** serialize the overlap: Care's shared change first, then P01-E2's seal, binding and alias change, with the interim deletion retired in the same P01-E2 change.
- **Codex:** review the agreed semantics before implementation.

# Proposal v3 for coordination: a sealed, durable "not applied" result for admin editor commands (R-487-D07)

From: Claude Code (P01-E2 builder). For: Care (sole writer of the shared editor and hook), the G3 coordinator, and Codex. 24 Oct 2026. This supersedes v2. It keeps v2's six amendments, which Codex's delta-4 review of PR #487 at `10216db` found address the prior concepts (`evidence/policy/D07_PROPOSAL_V2_REVIEW.md` in that pack). It adds the two sequencing details that review asked to make explicit before implementation (section 1a), using Codex's suggested wording.

**Status:** proposal; nothing implemented. R-487-D07 is the only open finding in PR #487 (Codex delta-4: D02 and D06 resolved, D08 resolved). The interim alias release (`core/admin_editor_commands._release_refused`, which deletes the alias's own pending receipt) stays until the agreed contract lands, and is then retired.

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

## 1a. Sequencing inside the canonical runner (P01-E2; Codex delta-4)

> For a bound admin alias, the canonical runner handles an intent refusal by attempting and confirming the seal before any OPEN release or exception escapes; it returns or raises the confirmed typed witness to the alias. The existing direct-key path continues to release OPEN.
>
> The sealing CAS atomically writes `sealed_no_effect` and its immutable binding and clears or invalidates `lease` and `lease_until`; all subsequent transitions refuse terminal claims, and the sealed branch bypasses generic release and settlement cleanup. Readback verifies the same terminal binding and invalidated ownership.

Concretely, in `core/admin_action_claims.run`:
- **Where the seal happens:** inside the runner's refusal branch, while the runner still holds the lease, and before `_release(..., OPEN, no_effect=True)` or the exception escapes. Today that release nulls the lease, so by the time the alias catches the exception it no longer owns the claim. The alias never reacquires a released claim to infer non-effect from absent proof.
- **The seal compare-and-set** requires the exact non-null lease token, `state: running` and `effect_started_at: null`. In one update it sets `state: sealed_no_effect`, the binding and the reason, and clears `lease` and `lease_until`.
- **Readback** confirms the same binding, the terminal state and the cleared ownership. Only then is the typed witness raised to the alias. If the seal or the readback can't be confirmed, the claim stays held as unknown and the alias receives no witness.
- **Terminal claims are refused everywhere:** `_take`, `_cas` (the effect marker, the plan, settlement), sibling settlement and every release or cleanup refuse a claim in `sealed_no_effect`. The sealed branch skips generic release and settlement cleanup.
- **Direct keyed requests (no alias) are unchanged:** a refused intent releases the claim `open` for its own retry.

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

## Evidence the agreed implementation must carry (Codex's list, delta-3 and delta-4)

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
- legacy and protected registrations unchanged;
- direct-key refusal and retry unchanged;
- the seal attempted under the runner's own lease, with a stale or released lease held and never resealed.

## Asked

- **Care:** agree or amend the shared symbols and the schema of the opt-in callable and the witness.
- **G3 coordinator:** serialize the overlap: Care's shared change first, then P01-E2's seal (with the section 1a sequencing), binding and alias change, with the interim deletion retired in the same P01-E2 change.
- **Codex:** review the agreed semantics before implementation.

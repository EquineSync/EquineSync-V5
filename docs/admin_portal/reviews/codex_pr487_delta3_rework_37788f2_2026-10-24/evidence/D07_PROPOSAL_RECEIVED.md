# Proposal for coordination: a durable "not applied" receipt for admin editor commands (R-487-D07)

From: Claude Code (P01-E2 builder). For: the owner of the shared editor contract (G3), Codex, and the Founder. 24 Oct 2026.

**Status:** proposal only. Nothing below is implemented. Codex's delta-2 review of PR #487 at `e56053a` keeps R-487-D07 open and asks that any shared editor contract change be agreed before it is written. PR #487 is otherwise repaired. D07 is the one finding that cannot be closed inside admin-only code.

## Why admin-only code cannot close it

- **Where the receipt goes pending:** an admin editor command saves its receipt as `pending` (`core/editor_commands.register_editor_command`, `command`) before the canonical handler can refuse an unavailable audit intent.
- **Why it can't leave pending:** a pending receipt can only become `completed`, from a domain proof (`recover` accepts `proof.state == "completed"` only). The refused action correctly has no proof, so the receipt stays pending.
- **Why the UI stays held:** `useRegisteredEditor.finish` clears a held attempt on a `rejected` receipt only for two named adapters (`financial_reconciliation/adjust`, `lesson_completion`). Every other non-completed answer keeps it held, and a missing receipt (404) also keeps it held, by design.
- **Why the current interim falls short:** in `e56053a`, the admin alias removes its own pending receipt when it holds two witnesses: the refusal came before any effect, and no proof is on the record. It then answers `editor_command_rejected`. That releases the editor when the answer arrives. If the delete's acknowledgement or the answer is lost, the receipt is gone and the editor is held (404), which Codex reproduced. Deleting cannot be the durable mechanism.

## Proposed contract (three shared symbols, one admin symbol)

1. **`core/editor_commands.py`, `register_editor_command` (opt-in parameter, default off):** add `not_applied=None`, a callable `(user, context, receipt_row) -> dict | None`. It returns a confirmed no-effect witness only when it can prove nothing was applied for that exact receipt. Every key must match: the receipt id, request id, adapter, action, actor, fingerprint, and the witness's own claim and action ids.
   - **`command`:** when `execute` raises a typed `CommandNotApplied(witness)`, and the adapter opted in, and `not_applied` confirms the same witness, compare-and-set the receipt `pending → rejected`. Store `rejection_code = "command_not_applied"`, a bounded `no_effect_proof`, and `retry_with_new_request = True`. Answer with that receipt.
   - **If that write's acknowledgement is lost:** the receipt stays `pending` and the answer stays held. Nothing is guessed.
   - **`recover` (receipt GET and same-request POST):** for a `pending` receipt whose adapter opted in, call `not_applied`. If it returns a confirmed witness, compare-and-set `pending → rejected` exactly as above. A missing witness, an unreadable store, or any domain proof leaves the receipt pending. `reconcile` keeps its current completion role, and completion wins: a found domain proof always completes, never rejects.
   - **`receipt_view`:** render `rejected` with `rejection_code == "command_not_applied"` as `{state, request_id, adapter, action, rejection_code, retry_with_new_request: true, message}`. The message is "Nothing was saved by this action. Submit it again." It carries no proof internals.
2. **`frontend/src/hooks/useRegisteredEditor.js`, `finish`:** one more allowlisted branch. For `receipt.state === "rejected" && receipt.rejection_code === "command_not_applied" && receipt.retry_with_new_request === true`, preserve the form, clear the pending attempt (`assignPending(null)`), and show the message. The next submit gets a new `request_id`. The receipt check after a reload already goes through `finish`, so a lost answer recovers on the next check.
3. **Admin side (P01-E2 owns it), `core/admin_editor_commands.install`:**
   - The alias's `execute` raises `CommandNotApplied` instead of deleting the receipt.
   - Its `not_applied` reads the canonical claim for the receipt key (`admin_action_claims`, `proof_key == receipt id`). It confirms the claim is `open` with no effect marker, and that its fingerprint equals the receipt's. It also confirms that no `_editor_command_proofs[<receipt id>]` is on the target.
   - The claim layer records the no-effect witness durably when it releases the claim after an intent refusal. Today that is the release with `no_effect=True`; it would add a `no_effect_reason`.
   - The interim delete is removed.

## Properties the regression would hold (Codex's list)

- **Lost acknowledgement or lost answer:** a lost acknowledgement on the terminal write leaves the receipt pending. A later receipt check confirms the witness and makes it terminal. A lost answer recovers through the existing receipt check. The UI clears through `finish`, the real held path.
- **Normal delivered refusal:** the editor is released at once.
- **Later retry:** a later submit is a new request id and runs fresh.
- **Unrelated actor or changed input:** a request with another actor, or changed input under the same request id, is rejected by the existing identity and fingerprint checks.
- **Unknown or landed outcome:** an unknown or landed domain outcome stays held, or completes from its proof. It never becomes `rejected`.

## What is asked

The shared-file owner agrees or amends the three shared symbols above: the opt-in `not_applied`, the `CommandNotApplied` mapping in `command` and `recover`, the `receipt_view` branch, and the hook branch. The Founder confirms who writes them, the shared-file owner or P01-E2 under that agreement. Codex reviews the agreed semantics. Until then, PR #487 keeps the interim alias release and records D07 as open.

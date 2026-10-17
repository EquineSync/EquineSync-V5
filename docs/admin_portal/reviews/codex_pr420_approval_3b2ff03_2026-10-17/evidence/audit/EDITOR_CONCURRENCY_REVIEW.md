# PR #420 editor concurrency review — 3b2ff03c14963f80d48e3d438d509074e1698cde

**No blocking findings in this assigned scope.** Reviewed the editor recovery/command carry-over delta, its concurrency boundary, unchanged money D08 source, and the unknown-status UI wording. The other reviewer owns the actual admin-route pause/confirmed-loss/competing-refresh probes; this report does not count them as its own tests.

## Concurrency and identity review

- `backend/core/editor_commands.py:47-49,135-141,154-166` scopes a receipt to actor/barn/adapter/action/request. A same-ID retry recovers the existing receipt; it does not create a new operation attempt or execute the domain action again.
- `backend/core/editor_commands.py:113-120` now settles completed unknown verification only when the exact audit-ID lookup finds an outcome. An absent/unreadable outcome remains unknown.
- `backend/core/admin_editor_commands.py:111-122` likewise keeps the proof's exact ID and null when the outcome is absent or unreadable.
- `backend/core/editor_commands.py:194-200` restricts the command's carry-over to completed receipts with the same audit action ID and an explicitly unknown verification. It updates only `result.audit_outcome` and `result.audit_outcome_recorded`, then reads the receipt again. It neither replaces other proof-result fields nor overwrites a competing settled status.
- Unlike the money reconciliation model, this editor receipt does not have successive executions under the same request ID. The generic `recover` update remains a completed-row update without a lease predicate, but the reviewed execution paths retain that one command/audit identity; the new command carry-over itself has the exact-ID/unknown predicate.
- #435's manual-payment no-effect branch (`167-182`) remains separate and unchanged by this delta.

## Independent bounded carry-over fault probes: two passed

`verify_carry_write_failure.py` registers a synthetic adapter through the real `register_editor_command` route engine. It uses the real required-action audit context with in-memory audit/receipt stores, pauses the command after recording its synthetic effect, and lets a concurrent receipt GET complete from its proof while audit verification is unknown.

Both schedules then let the outcome persist and fault the new carry-over update:

1. Failure before the update commits: the original POST returns 500; the completed receipt remains exact-ID/null. A subsequent receipt GET reads the actual outcome and settles true; the same-ID POST returns that receipt.
2. Update commits but its acknowledgement is lost: the original POST returns 500; the completed receipt already carries exact-ID/true. Subsequent GET and same-ID POST return it.

In both cases: one domain invocation, one receipt, proof-only `receipt_id` preserved, no repeated effect, and the final receipt reports success/true for the same audit ID. A transport error on the original acknowledgement therefore remains an error, but the completed command stays recoverable through the receipt path. This is a bounded behavior, not an approval claim that every original POST returns 200 during database failures.

Evidence: `verify_carry_write_failure.py`, `verify_carry_write_failure.json`, `verify_carry_write_failure.stderr`. Both scenarios' assertions passed.

## Money D08 source identity

SHA-256 comparison against the previously reviewed `f906789` source confirms byte identity for all three files:

- `backend/routes/admin_billing_actions.py`
- `backend/core/operations.py`
- `backend/core/audit.py`

Evidence: `money_d08_identity.json`. The ten routed money-path schedules from the prior review were not rerun unnecessarily.

## UI wording

`frontend/src/hooks/useRegisteredEditor.js:84-98` continues to distinguish absent status, explicit null, false and true. The null warning at line 94 now covers pending evidence as well as unreadable storage, keeps the action ID, tells the operator not to repeat the action, and directs a later receipt check. The delta changes wording/comments only; it does not turn unknown into a confirmed failure or hide the warning. Root owns the current-head frontend test run.

No source edits, external provider calls, staging actions or Mongo writes were performed by this subreview. Only the small evidence files and in-memory test fixtures were written.

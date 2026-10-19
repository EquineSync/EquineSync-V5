# PR420 b7d1026 UI / editor receipt delta review

Exact head: `b7d1026b518539e95e79734e7919b3c453eed4c1`. Compared relevant files with prior reviewed `1a48bc365730c73cf12b0f6604d24782b7e07f72` (now rebased `893ace8` per assignment). Evidence only; no product-source or external-system mutation.

## R-420-D06: RESOLVED

`frontend/src/hooks/useRegisteredEditor.js:65-83` now distinguishes explicit null, false, true, and absent audit status. A null receipt warns that verification is unknown while preserving the completed domain effect; `auditNotice.recorded` remains null. Non-audited commands do not gain an invented audit claim.

`backend/core/editor_commands.py:99-109` rechecks audit status for a completed receipt with a recorded null. Independent real-Mongo fault probe: the suspend writes and its audit outcome succeed but command-receipt persistence fails; the first receipt recovery has an unreadable audit store and returns completed/null. After the audit read recovers, the next GET returns completed/true/success, same audit action id. Exactly one domain proof and two original audit rows remain. Nothing was replayed or rewritten in the domain. Synthetic random database cleaned up in `finally`. Evidence: `repro_unknown_audit_receipt.py`, `.json`, `.stderr`.

### Actual consumer verification

`useWorkspaceEditor` spreads the hook state into its editor object, but `CareEditorStatus` does **not** directly render `auditNotice`. The actual visible channel is the global Sonner Toaster mounted by `App.js:269`; this is consistent with the builder's toast claim. Independently rendered the actual `ConfirmActionModal`, real hooks, actual Sonner Toaster, mocked API/private-draft persistence. A lost POST reply is followed by one GET receipt carrying null; the modal closes on confirmed completion, and the global warning remains visible with the action id and "verification is pending". Exactly one POST occurred. This verifies the consumer rather than only a hook harness.

Jest: **12 passed, 3 suites**: authored hook (5), authored banner (6), independent actual-consumer test (1). Evidence `jest.log`, `frontend/src/pages/admin/AdminAuditConsumer.review.test.jsx`. Product frontend files unchanged; existing installed node_modules reused.

## New finding confirmed at root's request: reconciliation snapshots audit status before it exists (P2)

Location: `backend/routes/admin_billing_actions.py:611` (also 616-617, 623-624, 632-634).

Every branch returns `act.summary()` from inside `async with audit.required_action`. Python evaluates the returned dictionary before exiting the context, while the outcome row is only attempted by `required_action.__aexit__`. The response therefore freezes `audit_outcome` and `audit_outcome_recorded` as null even when the final audit insert is known to have succeeded or failed. The succeeded operation's stored receipt was also created without that final audit status; GET reports the original attempt's audit id and no outcome status, and replay omits the audit fields entirely.

Independent reproduction against the real billing router and submitted fake database/Stripe (no provider calls): credit reply lost after one provider commit, then reconcile. Ran once with reconciliation outcome insert healthy and once with that exact outcome insert faulted. Both return HTTP 200 with null/null audit fields; persisted outcome rows are respectively 1 and 0, and write health is respectively nondegraded/degraded. GET and replay omit the outcome fields. Provider invocation count remains one in both cases.

Evidence: `repro_money_reconcile_audit.py`, `.json`, `.stderr`, and concise `repro_money_reconcile_audit_summary.json`.

Required correction: finalize the audit context before assembling the response, and retain the final reconciliation audit identity/status in the durable receipt or re-read it safely for later GET/replay. Preserve domain outcome and never repeat the money action merely to obtain an audit result. Pin both acknowledged and failed outcome inserts and the later receipt/replay paths.

## Records discrepancy for root/integrity review

Packet lines 422-424 and build record lines 37/73/109 claim real-Mongo **AD-33** exists and passes. The submitted `test_admin_audit_durability_p01e.py` ends at AD-32 and has no AD-33 test; the old AD-26 body does not test a failed audit read or null-to-known refresh. My independent probe confirms behavior, but it does not substantiate a builder claim of committed AD-33 coverage. Add the claimed regression or correct the evidence claims/counts; root is verifying aggregate collection.

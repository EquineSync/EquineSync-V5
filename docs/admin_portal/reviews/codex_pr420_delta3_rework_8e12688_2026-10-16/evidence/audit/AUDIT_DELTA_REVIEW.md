# PR420 audit receipt review at 8e12688

Exact head: `8e126880f12f3cbfb1c3d40a558e48314940d497`; base `5612d7ed27af3d08cdb01491d417361507cfd627`. Focus: R-420-D08 audit status/identity and outcome_override; D06 preservation.

## Disposition

**D08's single-reconciliation context-exit timing is corrected, but D08 remains open (P2) for repeated reconciliation identity and stale GET persistence.** The response is now assembled after the audit context has exited. Submitted AD-39 passed independently: `1 passed, 42 deselected` in 5.31 seconds. Its one-reconciliation-per-operation schedules do not cover the failures below.

### Remaining D08: bind audit recovery and persistence to the exact reconciliation

Locations:
- `backend/core/audit.py:456-458`: `outcome_by_operation` finds one outcome using only operation id + action + phase; no attempt/reconciliation identity.
- `backend/routes/admin_billing_actions.py:736-749`: GET trusts a saved non-null summary or recovers one by the broad lookup, then writes it using only `{_id: operation_id}`.
- `backend/core/operations.py:527-531`: new reconciliation claim retains the old summary without binding it to the new reconciliation identity; `set_reconcile_audit` can fail after the new result is committed.

Two sequential fault probes using actual billing routes and submitted fake Stripe/database/audit store:
1. A first reconciliation cannot validate the effect (`insufficient_evidence`) and acknowledges its audit outcome.
2. The provider record then becomes valid. A second reconciliation succeeds, but its outcome-audit insert and operation summary write fail. Its direct response correctly says `audit_outcome_recorded:false` with its own new action id.
3. GET and replay instead show `audit_outcome_recorded:true` for the FIRST reconciliation, alongside the final succeeded operation. This occurs both when the old summary remains on the operation and when both summary writes failed, causing `outcome_by_operation` to recover the first matching older row. Exactly one provider call occurred; the missing second outcome is not hypothetical.

Concurrent probe:
- Start a GET while the first summary is absent; pause after it reads the first reconciliation's audit result.
- A second reconciliation completes and successfully persists its correct `audit_outcome_recorded:false` summary.
- Release the old GET: its `_id`-only update overwrites that newer, correct false summary with the first reconciliation's true summary.
- The stored operation remains succeeded; GET/replay now conceal the latest audit gap. Again one provider call, no domain replay.

Evidence: `repro_repeated_reconcile_audit.py/.json/.stderr` (two schedules); `repro_stale_get_overwrites_audit.py/.json/.stderr` (actual concurrent async ASGI requests).

Required correction: persist/bind the current audit action identity to each attempt/reconciliation, recover that exact outcome, and keep missing/unreadable current evidence unknown instead of substituting an older row. Fence the GET repair against the action identity/version observed and do not overwrite a newer summary; refetch on a mismatch. The attempt-level broad lookup has the same ambiguity and should use the existing exact `audit_action_id` rather than a first-row convention. Sorting by date alone cannot fix a missing latest outcome.

## Separate bounded audit-accuracy note

`backend/core/audit.py:444` always stores `status_code=200` on a normal context exit, even when `outcome_override` sets pending/failed/uncertain and `_not_effected_response` returns another HTTP code (`admin_billing_actions.py:494-509`). Independent actual-router probes showed:

| Direct provider verdict | HTTP reply | Audit outcome | Audit status_code |
|---|---:|---|---:|
| pending refund | 202 | pending | 200 |
| failed refund | 409 | failed | 200 |
| required amount missing | 502 | uncertain | 200 |

Outcome enums and domain-effect restrictions are correct in these schedules; this is an inconsistent HTTP status in the audit record, not evidence of a duplicate effect. Prefer a final status override matching the route response, or explicitly redefine/remove a status field that is not the HTTP response. Evidence: `repro_direct_audit_status.py/.json/.stderr`.

## D06 and UI preservation

Six files are byte-identical to the previously reviewed b7d1026 snapshot: `useRegisteredEditor.js`, its audit tests, `AdminLayout.jsx`, its audit tests, `core/editor_commands.py`, and `core/admin_editor_commands.py`. SHA-256 comparison is in `d06_identity.json`. The earlier verified null-warning, real consumer toast, and exact editor-receipt readback fixes are preserved. No whole frontend rerun was needed for these unchanged files.

## Execution bounds

All probes use local ASGI with synthetic in-memory fakes and no provider/staging/production call. AD-39 is also a fake-based test. No application source or remote state was changed; only this evidence directory was written (pytest may create ordinary local caches in the snapshot). No further broad or unrelated exploration performed.

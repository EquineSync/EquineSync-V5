# Audit delta review — PR #420 at f90678981fa43d7e9f7bde7a743207aa8a21e813

Source: `/tmp/equinesync-pr420-f906789/source`. Scope: R-420-D08 in the money-operation GET, prior reconciliation identity schedules, confirmed-loss reporting, and the new GET repair exception branch. Comparison source: reviewed `e0fa08c`.

## Disposition

**R-420-D08, narrowed money-operation finding: resolved.** No new blocking finding in this reviewed path. This is not an overall PR approval or packet acceptance. The root reviewer owns the broader change set, rebase preservation, editor recovery boundary, and submitted test totals.

## Independently verified

Ten routed schedules passed, through the real FastAPI billing routes with in-memory database/audit fault fixtures and the fake provider. Each performed exactly one provider call; none used an external provider or real staging database.

| Schedule | Cases | Result |
|---|---:|---|
| Outcome insert paused after declaration; early GET; outcome then persists; final summary write lost | 2: attempt and reconciliation | Early GET leaves exact ID/null and caches no false. Later GET recovers true/success by that ID, persists it, and replay carries it. Two later GETs together perform one audit read. The reconciliation's state is already succeeded during the early GET, so this verifies the previously problematic timing rather than only a running-state guard. |
| Earlier reconciliation A; later B outcome and summary lost | 2: A summary retained or also lost | B remains the current exact ID/null; each GET re-reads but does not turn absence into confirmed loss. A appears only in history, true or null as actually saved. Replay stays B/null. |
| GET paused after reading A; newer B saves false; GET repair resumes | 1 | Old conditional update is rejected; B/false remains durable, and GET returns the newer row. |
| Outcome write fails; action handle's final summary successfully persists false | 2: attempt and reconciliation | Direct response, two later GETs and replay all preserve exact ID/false; the later reads do not re-query the audit store. Confirmed loss is not changed to unknown. |
| GET repair write raises | 2: before commit and after commit | GET stays 200 with the exact outcome just confirmed in the audit store. Durable summary stays null or true according to whether the write landed. The following GET repairs/preserves true without another provider action. |
| GET reading A pauses; B saves false; stale repair throws instead of returning a match count | 1 | The stored B/false is not overwritten. This GET returns its older, internally consistent A/uncertain snapshot with A's confirmed outcome. The next GET returns current B/false. See bounded note below. |

## Source verification

- `backend/routes/admin_billing_actions.py:752-755` selects only declared unknown summaries and reads the exact action ID.
- `backend/routes/admin_billing_actions.py:756-763` now settles only a found outcome row (`is True`). An unreadable or absent row leaves null and remains eligible for a later read.
- `backend/routes/admin_billing_actions.py:766-769` preserves the observed lease version, exact action ID and unknown-value comparison in the repair update.
- `backend/routes/admin_billing_actions.py:776-779` retains current-row reload when the conditional update does not match.
- `backend/routes/admin_billing_actions.py:770-775` adds the repair-write exception fallback. It changes only the response's snapshot; it does not issue an unconditional replacement write.
- `backend/core/audit.py:380-395` remains the handle's known outcome-write result; the action summaries still distinguish the confirmed write failure from GET's provisional absence observation.

The prior history/declaration/save identity code is unchanged by this correction. The independently rerun identity cases verify its preservation in the complete rebased source.

## Bounded exception-branch behavior

A failed repair write cannot establish whether its comparison matched. If a newer reconciliation has completed while the GET was paused, the exception fallback returns the initial row snapshot with the audit outcome observed for that same snapshot's exact ID. It can therefore be older than the current operation state. It does not attach A's audit result to B's state or replace B's durable summary. The immediate next GET returns B. This was reproduced and is recorded as snapshot behavior, not a new blocking identity defect or proof of latest-state read semantics.

## Evidence files

Each script has a JSON result and a stderr log with the same basename. Synthetic fault stack traces in stderr are expected; all six scripts exited 0.

- `verify_inflight_get_stays_unknown.py` — two prior permanent-false reproducers inverted.
- `verify_repeated_reconciliation.py` — two prior cross-reconciliation schedules, updated for the truthful null result when both writes were lost.
- `verify_delayed_get_fenced.py` — older GET/newer reconciliation interleaving.
- `verify_confirmed_loss_false.py` — action-handle-confirmed failure preserved for both paths.
- `verify_get_repair_exception.py` — before-write and committed-then-raised faults.
- `verify_delayed_get_repair_exception.py` — concurrent newer reconciliation with a repair exception.

No source edits, external provider calls, staging actions, Mongo writes, installations or heavyweight tests were performed by this subreview. Temporary scripts and small evidence outputs only. The supplied fakes were used for these routed schedules; the root reviewer owns current-head real-Mongo and regression-suite evidence.

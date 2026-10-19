# Audit delta review — PR #420 at e0fa08c6a7e9abd6818849f9d2fae26c36cd2d2a

Scope: independent review of R-420-D08 exact action identity, current summaries, histories and conditional GET repairs; verification of the earlier HTTP-status accuracy note. Source: `/tmp/equinesync-pr420-e0fa08c/source`. Compared with the reviewed `8e12688` source; builder identifies its rebased equivalent as `3bdaec1`.

## Disposition

**R-420-D08: REWORK, P2, narrowed to a premature permanent negative audit result.** The three earlier cross-reconciliation substitution/overwrite schedules are fixed. One new timing schedule introduced by the declared null summary remains reproducible for both attempts and reconciliations.

### Remaining finding: a GET before the outcome exists makes a negative observation permanent

Location: `backend/routes/admin_billing_actions.py:752-762` (especially 755-762); related `backend/core/audit.py:452-465`.

The new declaration records an exact action ID with `audit_outcome_recorded: null` before the action finishes. A concurrent GET immediately reads that action's outcome. If the outcome has not been inserted yet, `outcome_status` returns false, and GET permanently saves that false value. If the action then writes its outcome successfully but its final operation-summary write fails, later GETs do not re-read because only null summaries are eligible for repair. Replays retain the stale false summary too.

Independent routed schedules for both `audit` and `reconcile_audit`:

1. Pause immediately before the exact action's outcome insertion; the declared summary is null.
2. GET the operation while paused. The response and durable operation summary become false.
3. Resume the outcome insertion; it succeeds. Fail only the final operation-summary save.
4. The direct action response correctly reports true and the audit store contains the exact outcome row, but two later GETs and a same-operation replay continue to report false. The later GETs perform zero audit reads.

Both operations end succeeded and perform one provider call each. This is a persistent false-negative audit receipt, not a duplicated provider action or a wrong audit identity. For reconciliation, the operation was already `succeeded` during the early GET because `finish_reconcile` precedes the audit-context exit (`admin_billing_actions.py:699-701` versus 723-725). Merely refusing repairs while the operation state is intent/reconciling does not close that case.

Suggested correction: distinguish a final known outcome-write result from a provisional absence observation. Keep absence recoverable until audit completion is established, or permit later exact-ID reads for cached negatives that came from GET. Preserve the new identity/version predicates. Never repair audit status by repeating money movement.

Evidence: `repro_inflight_get_caches_false.py`, `.json`, `.stderr` (two routed cases, all assertions passed).

## Verified resolutions

### Original D08 identity and overwrite schedules: all three pass

- Earlier summary retained, later outcome and final summary lost: GET and replay keep the later action ID with false. The earlier true summary appears only in history.
- Both final summary saves lost: GET checks the later declared ID and reports false; the earlier null summary stays in history. It does not substitute the first matching acknowledged outcome.
- GET paused after reading the older exact outcome; a newer reconciliation stores false; old GET resumes: the conditional repair matches nothing, the newer false summary remains, and the GET returns the current row.

All three use the real FastAPI billing routes with in-memory fault fixtures and the fake provider. One provider call per operation. The scripts are independent adaptations of the reviewer's prior reproducers, with their failure assertions inverted.

Relevant source:

- `core/operations.py:242-253`: durable attempt declaration before effect.
- `core/operations.py:371-377`, `399-407`, `552-558`: prior summary archived and current summary cleared on claim.
- `core/operations.py:583-594`: owner-fenced reconciliation declaration and readback.
- `core/operations.py:302-315`, `600-608`: final saves match owner and exact declared action ID.
- `routes/admin_billing_actions.py:755-766`: exact lookup, lease/action/null compare-and-set, refetch on no match.
- `core/operations.py:620-622`: current summaries and histories exposed separately.

Evidence: `verify_repeated_reconciliation.py/.json/.stderr` (two cases), `verify_delayed_get_fenced.py/.json/.stderr` (one async interleaving).

### Real Mongo nested-predicate/readback supplement: passes

On local MongoDB **8.3.4**, using a unique temporary database dropped in `finally`:

- Reconciliation claim archives the previous ID/version and clears the current field.
- Exact new declaration is acknowledged and read back.
- Old lease/action GET repair: matched 0.
- Current lease/action/null repair: matched 1.
- Final summary with wrong owner: rejected.
- Final summary with wrong action ID: rejected.
- Current summary and old history remain separate.

Evidence: `verify_real_mongo_identity_cas.py/.json/.stderr`. This validates the actual Mongo semantics behind the in-memory interleavings; it does not exercise a live/provider environment.

### N-420-D3-01: resolved

Independent direct-result probes now show matching HTTP and audit status codes:

| Provider verdict | HTTP | Audit outcome | Audit status |
|---|---:|---|---:|
| pending | 202 | pending | 202 |
| failed | 409 | failed | 409 |
| missing required amount | 502 | uncertain | 502 |

Relevant source: `core/audit.py:347,445-447`; `routes/admin_billing_actions.py:478-481`.

Evidence: `verify_direct_audit_status.py/.json/.stderr` (three cases, all assertions passed).

## Validation boundaries

This subreview ran eight routed cases: the three prior D08 schedules, two new early-GET schedules, and three direct status-code cases. It also ran one local Mongo predicate/readback probe. The root reviewer owns submitted-suite and preservation-test totals; they are not included as this subreview's independently run tests. No source changes, staging calls, external provider calls or production actions occurred. Only temporary evidence files and the isolated loopback Mongo test database were written.

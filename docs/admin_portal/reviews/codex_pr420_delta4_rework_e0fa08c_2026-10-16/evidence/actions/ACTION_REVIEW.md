# Money-route delta review: PR #420 at e0fa08c

Snapshot: `e0fa08c6a7e9abd6818849f9d2fae26c36cd2d2a`, base `799ad7e`, compared with the previous reviewed money-route implementation at `8e12688` (rebased as `3bdaec1`).

**Result for this delegated scope: no blocking findings.** R-420-D03's credit-currency gap and N-420-D3-01's mismatched audit HTTP status are resolved in the reproduced schedules. The previous D02, D04 and D07 fixes remain effective in the focused preservation checks below. This scoped result does not decide the parent review's audit-identity, branding, records or other findings.

## Dispositions and source references

| Item | Source at this head | Independent evidence |
|---|---|---|
| R-420-D03: retry after context pin but before provider-request persistence must honor the pinned currency | `backend/routes/admin_billing_actions.py:1036–1039`, `1052–1054` | Start with USD; fail the required audit intent after context persists; first request returns 503 with no provider request/call. Change the subscription to EUR and repeat the same operation. Retry returns 200 and sends USD, equal to the stored context and provider request. One provider call/effect and one ledger row. |
| Credit evidence must match the pinned currency | `backend/routes/admin_billing_actions.py:460–474`, `577–590`, `1072` | Direct EUR evidence for a USD binding and evidence lacking currency each return 502 with `currency_mismatch` or `missing_fields`; no ledger row is created while evidence is insufficient. Subsequent cached reads also refuse it. Correcting the offline provider object to USD allows one reconciliation completion without another create. A separate lost-response schedule tests both inventory lookup and cached-reference lookup: both remain insufficient until currency matches. |
| N-420-D3-01: audit outcome status must describe the actual non-success HTTP result | `backend/routes/admin_billing_actions.py:476–489`; `backend/core/audit.py:347`, `444–446` | Pending refund records `pending/202`; failed refund records `failed/409`; refund with missing amount records `uncertain/502`. Direct missing/mismatched credit currency also records `uncertain/502`. Each audit outcome is captured from the real audit writer's stored row, not inferred from the response alone. The store is an acknowledged in-process test fake. |
| Previous D02 provider-result validation | `backend/routes/admin_billing_actions.py:516–534`, `577–580` | Cached credit amount mismatch remains insufficient on consecutive reconciliation attempts; settled correction completes only once. Direct pending, failed and incomplete refunds do not update local money until a validating read establishes success. |
| Previous D03 payment binding | `backend/routes/admin_billing_actions.py:881–909` | After a failed provider invocation and negative reconciliation, add a newer payment. Retry still sends and applies 1,000 cents to the original `pi_x`; `pi_new` stays at zero. Two provider invocations, one committed synthetic effect. |
| Previous D04 derived refund status | `backend/routes/admin_billing_actions.py:354–368` | Real local Mongo overlap: pause refund A after deriving from 1,000; complete refund B for the remaining 4,000; resume A. Both POSTs and receipt GET are 200, final refunded total is 5,000, and final status stays `refunded`. Two fake provider calls and two ledger rows. |
| Previous D07 BSON in durable money receipts | `backend/routes/admin_billing_actions.py:279–283`; `backend/core/operations.py:123–132` | Real local Mongo normal credit POST, receipt GET and same-ID replay all return 200. The stored receipt contains no action `_id` and is directly JSON serializable. Exactly one fake provider call/effect and one ledger row. |

## Verification

- Reviewer-only probe file: `test_action_delta.py`.
- Result: **11 passed, 0 skipped**, 4.18 seconds. Output: `action_delta_pytest.txt`; per-case route statuses, provider counts and cleanup receipts: `action_probe_results.jsonl` and `action_probe_summary.json`.
- Two disposable local Mongo databases were created, dropped by the harness, then independently checked against `list_database_names`; both were absent. Exact synthetic names and empty remaining lists are retained in the evidence.
- All Stripe methods were replaced with in-process provider fakes. No real provider, staging, production, mail or customer requests occurred. No source file was edited.
- Unknown-mark warnings reflect running a reviewer file outside the repository's pytest configuration; the two Mongo cases ran and did not skip. The remaining warning is a dependency deprecation.
- The parent reviewer owns the full suite and the separate audit-identity/ownership review. These checks establish bounded local behavior, not staging verification, Founder acceptance, ADM-005 completion or release authority.

## Reproduce

```sh
cd /tmp/equinesync-pr420-e0fa08c/source/backend
PYTHONPATH=/tmp/equinesync-pr420-e0fa08c/source/backend:/tmp/equinesync-pr420-e0fa08c/source/backend/tests /Users/rianray/EquineSync-V5/.venv/bin/python -m pytest -q -s /tmp/equinesync-pr420-e0fa08c/evidence/actions/test_action_delta.py
```

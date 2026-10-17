# Money-route delta review: PR #420 at 8e12688

Reviewed snapshot: `8e126880f12f3cbfb1c3d40a558e48314940d497` in `/tmp/equinesync-pr420-8e12688/source`. Scope: D02 provider evidence, D03 frozen payment/amount/currency bindings, D04 derived refund status, and D07 JSON receipts. Ownership/lease mechanics and the broader suite belong to the parent reviewer.

## Remaining finding: [P2] Use the pinned credit currency after a pre-provider refusal

**Location:** `backend/routes/admin_billing_actions.py:1033–1035` (with context pinned at lines 1019–1022).

`pin_context` now freezes the credit's currency, but when the first attempt stops before `pin_provider_request`, its retry builds the initial provider request using the current subscription currency. Thus the retry can issue a different monetary unit from the operation's durable binding. The customer is correctly read back from `ctx`; currency is not.

Independent real-router reproduction (`test_pinned_credit_currency_changes_after_failed_intent`):

1. The subscription currency is `usd`. The request pins context with `currency=usd`.
2. The audit intent write fails. HTTP 503 is returned, no provider call occurs, and no `provider_request` was stored.
3. The subscription currency is changed to `eur`, and the identical operation ID/body is retried.
4. The retry returns HTTP 200, sends `currency=eur` to the offline provider fake, and records operation `succeeded` with one ledger row; the stored context still says `usd` while `provider_request.currency` says `eur`.

This is a gap in the new frozen-binding guarantee, not a request to change currency-selection policy. A provider that rejects the changed currency would instead produce an avoidable failed/uncertain retry; the source still demonstrably dispatches a request contrary to its durable binding. The observed success is bounded to the offline provider fake and is not a claim about a live Stripe account.

**Minimal correction:** build the provider request from the already-pinned context, including `ctx["currency"]`; alternatively refuse a binding change before any provider call. Pin a regression where context persistence succeeds but audit intent fails before provider-request persistence, then the subscription changes before the same-ID retry.

## Prior-finding dispositions

| Prior finding | Assessment at this head | Independent evidence |
|---|---|---|
| D02 cached mismatched credit reference becomes success on a second reconciliation | Resolved for the reviewed case | First and second reconciliation both report `insufficient_evidence/amount_mismatch`; the second performs another provider read. After correcting the synthetic object to the requested amount, reconciliation completes once with one provider create call total and one ledger row. Source lines 572–575. |
| D02 direct pending, failed or missing-field refund applied as successful | Resolved for the reviewed cases | Pending returns 202 and failed returns 409 with no local refund. Missing amount returns 502/uncertain with no local refund. Immediate retry returns 409. Pending/missing cases complete only after a subsequent validating provider read observes a settled, complete object, without another refund-create call. Source lines 511–529 and 924–946. |
| D03 provider request pinned to old payment while local accounting uses newly selected payment | Resolved for refund target/amount; credit currency gap above remains | First refund call fails before committing. After negative reconciliation and insertion of a newer payment, the retry still requests `pi_x` and applies exactly 1,000 cents to `pi_x`; `pi_new` stays at zero. Two provider invocations, one synthetic committed effect. Source lines 864–892. |
| D04 two distinct refunds can overwrite `refunded` with an earlier derived `succeeded` status | Resolved for the reproduced overlap | Real local Mongo: suspend the 1,000-cent refund after its derivation read; complete another 4,000-cent refund; resume the first. Both POSTs and the receipt GET return 200. Final total remains 5,000 and status remains `refunded`; two ledger rows and two fake provider calls. Source lines 354–368. |
| D07 successful real-Mongo money operation produces BSON failures in POST/GET/replay | Resolved for the reproduced normal credit path | Real local Mongo: sequential POST, receipt GET and same-ID replay all return 200; stored receipt has no action `_id` and is directly JSON serializable; exactly one provider call/effect and one ledger row. `_log_action` inserts a copy with deterministic storage `_id` (lines 279–283); `core/operations.py:123–132` recursively drops storage keys and converts values. |

The installed Stripe SDK's `CustomerBalanceTransactionService.retrieve` accepts `(customer, transaction, params=None, options=None)`, matching the new cached-credit read. This was verified locally by inspecting the installed class, without contacting Stripe.

## Verification and limits

- Eight independent probe cases exercised: seven verify resolved behavior and one reproduces the currency defect.
- First invocation: 7 passed, 1 failed because the reviewer harness expected the internal verdict label `insufficient` in the HTTP `state` field; the actual documented HTTP state is `uncertain`. Only that expectation was corrected, and only the affected case was rerun: 1 passed, 7 deselected. Both outputs are retained. No source file was changed.
- Evidence: `test_action_delta.py`, `action_delta_pytest.txt`, `missing_field_corrected_pytest.txt`, and `action_probe_results.jsonl`.
- The two disposable real-Mongo databases were dropped by the harness and independently checked against `list_database_names`; neither remained. Exact synthetic database names and empty leftover lists are in the JSONL output.
- Every Stripe entry point was replaced with an in-process fake. No real provider, staging, production, mail or customer requests were made. Ordinary test imports used the local test environment; this review does not establish staging behavior or packet acceptance.
- No full application suite was repeated here; the parent reviewer owns those results. Unknown-mark warnings arise from running the reviewer file outside the repository pytest configuration; the Mongo tests ran and did not skip.

## Reproduce

```sh
cd /tmp/equinesync-pr420-8e12688/source/backend
PYTHONPATH=/tmp/equinesync-pr420-8e12688/source/backend:/tmp/equinesync-pr420-8e12688/source/backend/tests /Users/rianray/EquineSync-V5/.venv/bin/python -m pytest -q -s /tmp/equinesync-pr420-8e12688/evidence/actions/test_action_delta.py
```

The currency case intentionally asserts the existing defect so that the recorded result is a reproducible observation, not an expected-pass regression for a future fix.

# PR420 follow-up billing review — b7d1026

Head: `b7d1026b518539e95e79734e7919b3c453eed4c1`. Compared with prior reviewed `1a48bc3` and read the full delta2 handoff. All application source remained untouched. Reproduction uses the real FastAPI routers, the supplied synthetic provider, the shared fake DB, and one temporary local Mongo database that the helper drops in `finally`. No Stripe/provider, staging or production requests.

## Dispositions

- **R-420-D02 — PARTIAL:** pagination, failed/pending refund reconciliation, and missing-context handling have meaningful fixes. Outcome evidence is still bypassed in the two paths below.
- **R-420-D03 — PARTIAL:** same-key request parameters are now stable, but the route's independently rebuilt target/context/local amount can diverge from that pinned request.
- **R-420-D04 — PARTIAL:** atomic amount increment + operation marker and lookup-before-ledger-insert fix the previous sequential rewind/landed-ledger probes. Derived payment/invoice status is still vulnerable to a distinct concurrent refund.
- **R-420-D05 — RESOLVED:** source now places provider-refund balance validation after operation replay handling and moves both void no-ops inside the operation. Root owns ordinary regression execution.

## A. P1 — Verify the provider outcome on every path to completed

### Stored credit mismatch becomes success on the next reconciliation

Primary location: `backend/routes/admin_billing_actions.py:479-481`; related `494-495`, `625-629`.

The first credit lookup can correctly identify an amount mismatch and return insufficient evidence, but it saves that mismatched reference. On the next reconciliation, `if ref.get("id")` returns `effected` without reading or validating anything. Reproduction: expected credit -1000, returned matching-marker object amount -50. First reconciliation = `insufficient_evidence / amount_mismatch`; second = `succeeded`, **zero new provider reads**, and a 1000-cent ledger entry. A failed validation must not turn into trusted evidence just by being persisted.

### Direct pending refund is completed permanently

Primary location: `backend/routes/admin_billing_actions.py:788-798` and corresponding provider-invoice path at `1034-1042`; reconcile early-return at `574-575`.

The new refund status verdict is only used during reconciliation. A normal provider reply containing `status=pending` is immediately applied to local refunded totals and the operation is marked `succeeded`. Future reconciliation returns `already_succeeded` without reading the provider, so it cannot track settlement/failure. Reproduction: pending refund response, HTTP200, 1000 cents added locally, operation succeeded, reconciliation already-succeeded with zero provider reads. The underlying pre-operations routes historically also ignored statuses; the new operation contract now persists that assumption as terminal state and explicitly defines pending as in-flight, so this remains part of the requested fix.

Required fix: use one validated provider verdict for both the initial response and later reads. A persisted reference must carry trustworthy validation provenance or be revalidated; failed/mismatched/unknown proof must never short-circuit to success. Keep pending/requires-action unresolved and do not apply settled-refund totals until the defined success condition holds.

Tests: `test_credit_mismatch_becomes_success_on_second_reconcile`, `test_direct_pending_refund_is_terminal_succeeded`.

## B. P1 — Pin recovery and local-effect context to the same provider request

Primary location: `backend/routes/admin_billing_actions.py:739-762`, `773-798`; analogous retry-context rebuild in provider refund/credit.

Although `pin_provider_request` correctly reuses the original Stripe parameters, a retry still selects the latest successful payment and overwrites operation context with its ID and amount. The provider call then uses the old pinned payment intent while `_apply_refund_locally`, the ledger, and recovery context use the newly selected intent.

Reproduction: first refund attempt for `pi_x` fails before reaching the synthetic provider; reconcile confirms not-effected. A newer successful payment `pi_new` is added. Retrying the same operation sends the pinned request to **pi_x**, while local totals become **pi_x=0 / pi_new=1000**, and both ledger/context say pi_new. The route reports HTTP200. This is a wrong-payment accounting defect, not only an idempotency-parameter issue.

Required fix: freeze the full operation's resolved target and monetary context with its provider request, including path parameters such as customer ID; reuse those values for execution, validation, reconciliation and ledger updates. Do not independently re-resolve mutable payment/amount data after pinning. A retry must either perform the original operation consistently or refuse a material conflict before creating an effect.

Test: `test_pinned_provider_payment_and_local_payment_diverge_on_retry`.

## C. P2 — Derived refund status is still a read/write race

Primary location: `backend/routes/admin_billing_actions.py:350-355`; provider invoice equivalent `383-386`.

The amount and per-operation marker are now atomic, but status is calculated from a read and written unconditionally afterward. Distinct operation IDs can legitimately run concurrently. Refund A increments 1000, reads a total of 1000, then pauses. Refund B increments 4000 and sets status refunded at total 5000. A resumes and overwrites the status with succeeded based on its stale read. Final row: amount_cents=5000, refunded_amount_cents=5000, status=succeeded.

This was reproduced with both the shared fake and **real local Mongo**. The real Mongo run retained both operation markers and both refunds, but ended with the incorrect succeeded status. This can put fully refunded payments back in successful-payment selection/reporting.

Required fix: compute derived status in the same atomic operation as the increment/proof, or use a conditional status write tied to the observed totals and retry/readback on mismatch. Apply the same protection to provider invoices. Preserve the new per-operation marker semantics.

Tests: `test_distinct_refunds_can_rewind_derived_status`, `test_real_mongo_distinct_refunds_rewind_derived_status`.

## D. Real Mongo also exposes non-JSON stored receipts

Primary locations: `backend/routes/admin_billing_actions.py:274-278` (ledger insert/return), `backend/core/operations.py:102-109` (`scrub_receipt`), plus `receipt_view` and the five money-route responses.

Motor inserts mutate the passed ledger dictionary to add BSON `_id`. That same dictionary enters the operation response and stored receipt; the scrubber only drops free-text keys and preserves ObjectId. The real-Mongo probe's money effects and operation states committed, but POST responses were HTTP500. A subsequent GET of the new operation receipt raised FastAPI's ValueError wrapping `TypeError("'ObjectId' object is not iterable")`. This means the newly promised stored-receipt/replay path is not usable for an ordinary real-Mongo success even though the fake-based tests pass. The original money response already had a related ledger serialization issue; do not describe that old part as introduced by this delta.

Required fix: construct an explicit JSON-safe public receipt/ledger projection, avoid returning Mongo-mutated documents, and cover successful POST, GET and replay with real Mongo. Do not rely on the synthetic insert implementation omitting `_id` mutation.

## Evidence and harness history

- `test_followup_actions.py`: exact probe source.
- `followup_actions_pytest.txt`: **5 passed**, asserting defect observations; four fake-DB probes plus one real-Mongo probe. Provider was synthetic throughout.
- `initial_real_mongo_probe.txt`: retained initial run, 4 passed / 1 failed because the reviewer initially expected HTTP200 from the real-Mongo paths. Investigation established the BSON receipt serialization issue; the final probe explicitly records/asserts both the HTTP500 and the serialization error rather than hiding it. The financial status regression reproduced in both runs.

The root reviewer separately owns lease/fencing and receipt-claim concurrency. No claims here that lookup-before-insert is concurrency-safe if multiple stale owners run simultaneously.

Local Mongo cleanup was independently verified by listing database names after the helper returned: the exact temporary database was absent. See `LOCAL_MONGO_CLEANUP` in the raw output and `action_probe_summary.json`. No provider network requests occurred.


## Isolated normal-success BSON receipt confirmation

Added `test_real_mongo_normal_credit_get_and_replay_have_bson_receipts`, run alone (`normal_receipt_pytest.txt`: **1 passed**). No concurrency or fault injection: one synthetic provider credit committed and one real-Mongo ledger row existed; the operation state was succeeded. First POST, subsequent GET and identical-ID replay each returned **HTTP500**, while the provider create count stayed exactly **1**. The persisted receipt's `action._id` type was **ObjectId**. This isolates the new persisted GET/replay contract failure from the unrelated status-race scheduling. The older original response path had a related preexisting BSON issue; this review does not claim that older defect was introduced here. The new operation recovery promises still cannot be accepted with an unreadable stored receipt.

The additional temporary database was independently verified absent after cleanup, recorded as `NORMAL_RECEIPT_MONGO_CLEANUP`. Total unique reviewer probes: **6**, executed as the original 5-test command plus this one-test command; no full application suite was run by this agent. Both local databases from final evidence were removed and verified. Summary: `action_probe_summary.json`.

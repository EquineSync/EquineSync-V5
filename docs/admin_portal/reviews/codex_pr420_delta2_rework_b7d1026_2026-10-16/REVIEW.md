# Codex delta review: PR #420 — REWORK

Date: 16 October 2026, America/Chicago. Raw evidence retains UTC timestamps.  
Head: `b7d1026b518539e95e79734e7919b3c453eed4c1`  
Base: `6e6e18b51d8961b3679a1d2d182817cffe0f2dd3`  
Correction delta: `893ace8..b7d1026`; `893ace8` is the rebased previous reviewed head `1a48bc3`.  
PR: [EquineSync-V5 #420](https://github.com/rianray2012-coder/EquineSync-V5/pull/420)

**REWORK. Keep auto-merge off.** D05 and D06 are resolved for the reviewed boundary. D01–D04 have meaningful corrections but remain open on the cases below. Three additional findings concern recoverable receipts, reconciliation audit results, and an unsupported test claim. Seven blocking findings in total; no policy decision is needed to correct them.

This is technical review only. It does not establish Founder acceptance of P01-E, ADM-005 completion, APG-01 closure, staging verification or production authorization. The 77 unresolved route classifications remain explicit and require their separate decisions.

## Disposition

| Prior finding | Result at this head |
|---|---|
| R-420-D01, ownership and durable prerequisites | Partially fixed: acknowledged retry CAS, failed claim/context refusal and ordinary competing reconcilers pass. Stale reconciliation ownership is still unsafe. |
| R-420-D02, adequate provider evidence | Partially fixed: page traversal, missing-context refusal, and refund reconciliation status checks pass. Repeated credit reconciliation can turn rejected evidence into success; the direct refund path still bypasses outcome classification. |
| R-420-D03, stable provider request | Provider parameters now remain byte-equivalent across retry, with separate attempt audit IDs. The corresponding recovery context and local target can still change. |
| R-420-D04, local completion and ledger | Same-operation increments and sequential lost-acknowledgement ledger recovery pass. Concurrent distinct refunds can still rewind the derived payment status. |
| R-420-D05, replay before mutable checks | Resolved for the original ordering defect: full provider-refund replay and void no-op identity are covered and pass. Receipt serialization is a separate finding below. |
| R-420-D06, unknown audit verification | Resolved: explicit null warns; later receipt GET can refresh null to true without repeating the domain action; actual modal/global-toast consumer verified. |
| Earlier route classification and boundary corrections | Preserved: 4 required reads, 18 required actions, 13 routine reads, 77 unresolved, 5 outside. All 26 editor routes remain inventoried. |
| Earlier receipt free-text note | Resolved: stored money receipts, GET and replay omit nested free-text reason fields. |

## Blocking findings

### R-420-D01 — P1: fence stale owners and compare the reconciliation lease itself

Locations: `backend/core/operations.py:443-450`, `455-457`, and `266-271`.

`claim_reconcile` compares state and attempt number. Taking over a stale **reconciling** row changes neither, so two callers that read the same stale lease can both succeed. The readback check cannot undo work admitted by the first caller before the second update. After takeover, `finish_reconcile` also writes by operation ID alone, with no owner/version check. Other operation writes similarly lack an ownership token.

**Two independent real-Mongo reproductions:** (1) callers A and B read the same stale `reconciling` row; A completes its claim and readback, then B also claims it; both return ownership. (2) A's lease expires, B takes over and completes `succeeded`, then A resumes and writes `not_effected`. The final row says `not_effected` while retaining B's successful receipt. That reopens retry eligibility after recorded success. These are deterministic ownership/state reproductions, not live duplicate-charge experiments.

**Required:** use a changing ownership/lease version in claim and completion predicates, including stale-reconciler takeover. Fence all ownership-sensitive state/context writes, and make domain and ledger completion safe under takeover; a stale owner must not overwrite a newer result. Protect ledger uniqueness independently where concurrent completion is possible; read-then-insert is not uniqueness. Pin the two reproduced schedules and active-attempt takeover. A 15-minute timeout by itself does not fence a slow owner. Evidence: `evidence/test_lease_review.py`, `lease_probes.log` (2 reproduced cases).

### R-420-D02 — P1: rejected or pending provider evidence must not become success on another path

Locations: `backend/routes/admin_billing_actions.py:479-495`, `626-629`, and `790-796`.

For a credit with a lost response, the first reconciliation correctly rejects a matching provider object whose amount is wrong. It saves that object as `provider_ref`. The next reconciliation treats any saved credit reference with an ID as effected, bypassing the amount validation entirely.

**Router reproduction:** expected credit 1000 cents; provider object has amount -50. Reconcile #1 returns `insufficient_evidence / amount_mismatch`. Reconcile #2 performs **zero provider reads**, returns `succeeded`, and writes a local credit ledger amount of 1000. The same rejected evidence has become success.

A related path remains inconsistent with the new state contract: the direct refund call accepts a response with `status: pending`, applies the refund locally and records terminal `succeeded`; a later reconcile returns `already_succeeded` without reading the provider. This direct-path behavior predates this correction, but the new operation state/recovery contract now permanently bypasses the status-aware reconciler for it. Stripe distinguishes pending/requires-action from succeeded/failed/canceled; see [Refund object status](https://docs.stripe.com/api/refunds/object).

**Required:** apply the same target/amount/outcome validation to freshly read, cached and direct provider results. Preserve why evidence was insufficient; a stored ID is not a validation certificate. Pending or failed direct results need the appropriate recoverable/terminal state and must not be finalized as successful refunds. Test repeated mismatch reconciliation, missing validation fields, and a direct pending response that later settles, without replaying the provider effect. Evidence: `evidence/actions/test_followup_actions.py`, `followup_actions_pytest.txt` (`CREDIT_MISMATCH_REPEAT`, `PENDING_DIRECT`).

### R-420-D03 — P1: pin the local target and amounts with the provider request

Locations: `backend/routes/admin_billing_actions.py:748-763`, `777-796`, and `backend/core/operations.py:214-225`.

On an allowed retry, the route selects the newest successful payment and overwrites recovery context before retrieving the pinned original provider request. Stripe receives the old payment intent, while local completion and the ledger use the newly selected payment intent.

**Router reproduction:** attempt one targets `pi_x`, fails before provider commit, and is reconciled `not_effected`. A newer payment `pi_new` is then added. The same-ID retry sends the pinned refund against `pi_x`, but increments `pi_new` by 1000 cents, leaves `pi_x` at zero, and records `pi_new` in the ledger and recovery context.

**Required:** keep the resolved target, amount, currency and recovery context immutable with the canonical provider request. Drive provider calls, local completion, audit metadata and reconciliation from that same operation identity, or explicitly refuse a changed binding. Do not reselect “latest” on an existing operation. Add payment rollover and omitted/full-amount drift cases. This is now P1 because the reproduced result assigns a refund to the wrong payment, beyond the original parameter-mismatch failure. Evidence: `PINNED_TARGET_DRIFT`.

### R-420-D04 — P1: derive payment status atomically with the current totals

Location: `backend/routes/admin_billing_actions.py:350-355`.

The amount increment plus operation marker is atomic. The following read-then-write status calculation is not. A delayed refund can overwrite the status written by a later refund using an older total.

**Fake and real-Mongo reproductions:** a 5000-cent payment gets distinct refunds A=1000 and B=4000. A pauses after reading total 1000. B completes and sets `refunded`. A resumes and writes `succeeded`; the final total remains 5000 with both markers, but its status has regressed. The real-Mongo run additionally encountered the serialization issue below; the persisted status/total race was independently verified.

**Required:** compute or conditionally update status against the current total in the same atomic operation or a retrying version check. A stale snapshot must not downgrade `refunded` to `succeeded`. Test distinct operation IDs with both interleavings, plus replay/reconciliation, on real Mongo. Preserve the corrected at-most-once increment. Evidence: `REFUND_STATUS_RACE`, `REAL_MONGO_STATUS_RACE`.

### R-420-D07 — P2: make persisted money receipts JSON-safe on real MongoDB

Locations: `backend/routes/admin_billing_actions.py:274-278`, `809-811`, and `backend/core/operations.py:105-111,250-252`.

MongoDB's insert path adds a BSON `_id` to the ledger dictionary. That same dictionary is placed in the response and persisted inside the new operation receipt; recursive free-text scrubbing leaves the ObjectId intact. FastAPI cannot serialize it. The operation has already completed, so its receipt is needed precisely when the original HTTP response fails.

**Real-Mongo reproduction:** an ordinary sequential credit returns **POST 500, GET 500 and same-ID replay 500**, with one synthetic provider invocation, one ledger row, and operation state `succeeded`. The stored `receipt.action._id` is an ObjectId. This needs no concurrency or fault injection. The older route already returned the mutable ledger dictionary; the finding here concerns the newly promised durable receipt/GET/replay contract, which retains that failure rather than recovering from it.

**Required:** build a deliberate JSON-safe receipt/response schema, excluding internal BSON fields (including nested fields), before persistence and return. Preserve identifiers and audit status. Prove normal success, GET and replay serialize through the real router with real Mongo and cause no second provider call. Evidence: `evidence/actions/` and its sequential Mongo receipt probe.

### R-420-D08 — P2: capture reconciliation audit results after the audit context finishes

Locations: `backend/routes/admin_billing_actions.py:611`, `616-617`, `623-624`, `632-634`.

The return dictionary calls `act.summary()` inside `async with audit.required_action`. It is evaluated before the context's exit attempts the outcome write, so it freezes `audit_outcome` and `audit_outcome_recorded` as null. The stored success receipt has no final reconciliation audit result; GET carries the original attempt's audit identity, and replay omits the reconciliation audit fields.

**Router reproduction:** after one lost credit response, reconcile with an acknowledged audit outcome insert, then independently with that insert faulted. Both responses return null/null. Actual reconciliation outcome rows are respectively one and zero. Later GET/replay omit the final outcome status; the provider was invoked only once in each scenario.

**Required:** exit the audit context before assembling its result, then persist or safely recover the reconciliation audit identity/status for subsequent GET and replay. Preserve known failure versus unknown verification and the completed money effect. Never repeat the money action to repair an audit receipt. Add healthy, failed and unreadable outcome-store paths across initial reconcile and later reads. Evidence: `evidence/ui/repro_money_reconcile_audit.py`, matching JSON and concise summary JSON.

### R-420-D09 — P2: correct the unsupported AD-33 passing claim

Locations: `docs/admin_portal/evidence/P01-E/P01-E_BUILD_RECORD_2026-10-15.md:37,73,109`; `docs/admin_portal/PACKET_P01-E_ADM-005.md:422`; builder delta2 handoff results.

The records say AD-33 ran and passed on real Mongo, testing completed-null-receipt refresh. AST inspection and independent pytest collection find 35 tests: AD-1 through AD-32 plus AD-28b, AD-29b and AD-31b. The submitted file ends after AD-32 at line 1271; AD-33 is absent. The total 35 is correct, but the claimed named coverage is not.

Our independent Mongo probe does verify the implementation's null-to-known refresh and supports resolving D06. It does not substantiate the builder's claim that AD-33 exists or ran. Add and actually run the intended committed regression, or remove the passing claim and identify its coverage source accurately. Reconcile the packet, build record, handoff and counts against collected tests. Evidence: `evidence/primitives/audit_collection.txt`, `audit_collection_metadata.json`.

## Independent validation and limits

| Check | Result |
|---|---|
| Focused backend regression, 21 modules including the inherited care recovery suite | **383 passed**, zero failures/skips in this run; local MongoDB 8.3.4; primary synthetic database removed |
| Ownership probes | Two real-Mongo defect-observation tests passed by reproducing the D01 failures; their databases removed |
| Money/action probes | Six unique defect-observation tests reproduced D02/D03/D04 and receipt serialization (five-test run plus one sequential receipt test); mocked provider, including real-Mongo route cases; temporary databases verified removed; initial harness failure retained in evidence |
| Primitive/classification/free-text probes | Five passed; previous classification fixes preserved; receipt reason stripping verified through the real route |
| Frontend | **12 tests passed** across three suites: submitted hook and health banner plus independent actual modal/global-toast consumer |
| Editor receipt recovery | Real-Mongo null-to-true refresh passed; one domain effect, two original audit rows; no action replay |
| Reconciliation audit results | Healthy and faulted outcome-write cases reproduced D08; one provider invocation per scenario |
| Rebase | Entire previous patch is byte-identical after rebase; only the two reported inherited care files differ between old/new bases |
| Stored prior review | **35/35 checksums** valid; **36/36 files** byte-identical to original ZIP; stored REVIEW.md equals delivered markdown |
| Authored whitespace | Clean with CRLF allowance, excluding archived review packs |

The full 3417-test backend run, full 1092-test frontend run, build and mutation figures in the builder handoff remain builder-reported; they were not rerun in full here. Focused regressions passing do not negate the additional reproduced defects. Probe tests that assert a bad outcome are explicitly defect demonstrations, not acceptance tests; invert them after repair.

The latest read-only GitHub snapshot is in `evidence/github_state.json`. The reviewed head/base were unchanged and auto-merge was null. CI state is a timestamped observation, not technical approval. No GitHub approval/comment, merge, deployment, staging call, real provider operation or customer-data access was performed. Product source and the builder checkout were left unchanged; tests used isolated copies and synthetic data.

## Return for review

Correct D01–D04 and D07–D09, retain the verified D05/D06 fixes, and return the resulting exact head with focused regressions and evidence. Keep auto-merge off. If the base changes, provide rebase proof and the resulting head; this REWORK disposition is not approval of any later commit.

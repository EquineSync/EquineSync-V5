# Codex delta review: PR #420 — REWORK

Date: 16 October 2026, America/Chicago. Raw evidence retains UTC timestamps.  
Head: `1a48bc365730c73cf12b0f6604d24782b7e07f72`  
Compared with: `cfe76c441df75365e88e5f2e2cc3fda907ff000c`  
Base: `7bbcf8bac5a0914dd521a1d46f39b7a5984f602a`  
PR: https://github.com/rianray2012-coder/EquineSync-V5/pull/420

**REWORK. Keep auto-merge off.** Six blocking delta findings remain: five in the new money-operation recovery contract and one in presentation of an unknown audit outcome. The accepted D-08 requirement is unchanged. No Founder acceptance, ADM-005 completion, APG-01 closure, staging verification or production authority is established.

## Disposition of the prior review

| Prior item | Result at this head |
|---|---|
| R-420-01, safe money retries | Partially addressed: required operation ID, initial uncertainty receipt, stable-key plumbing and simple replay work. Remains open through D01–D05 below. |
| R-420-02, landed DB write labeled failed | Resolved for the reviewed boundary: local mutations now mark the effect before committing; supplied AD-24/25 pass, including read-back failure. |
| R-420-03, editor adapter strips audit status | Original missing-outcome case fixed for suspend and disable, including stored receipts. Remains open for explicitly unknown read-back in D06. |
| R-420-04, missing editor classifications | Resolved: all 26 editor routes inventoried; two critical aliases, 24 unresolved. Verified totals: 4 required reads / 18 required actions / 13 routine / 77 unresolved / 5 outside. |
| R-420-05, alerts premise | Resolved: customer-specific payload is accurately identified and explicitly unresolved; failing audit is counted. No claim of fail-closed alerts. |
| N-420-01, health banner | Resolved: process/time bounds, unknown initial observation and stale later observation are explicit. |

The stripe-python correction F-P01E-1 is valid against installed **15.1.0**: `client.v1.customers.balance_transactions.create/list` exist; `customers.create_balance_transaction` does not. This was inspected locally without any provider request.

## Blocking findings

### R-420-D01 — P1: make the operation claim exclusive and durably acknowledged

`backend/core/operations.py:227-233` resumes a retryable operation with an unconditional update after reading its state. There is no compare-and-set ownership check. `_set_state` at lines 173–177 also swallows write errors, allowing the body to run even when its new claim never persisted. `set_context` at lines 138–144 similarly continues after losing the information needed for recovery.

**Independent local-Mongo probes:** two concurrent retries both read the same failed row, both enter attempt 2, and both perform a synthetic database effect. A separate probe faults the intent-state write: the body still enters while the durable state remains `failed`. A third faults context persistence and confirms the code can reach its effect boundary with durable context `{}`. These are ownership/durability probes, not claims that two real Stripe charges were executed.

**Required correction:** only an acknowledged atomic claim may admit an operation attempt. Compare the expected state/version and enforce one owner across retry and reconciliation transitions; handle a lost claim conservatively. Persist and verify required recovery context before provider/domain effects. Do not swallow a prerequisite persistence failure and continue. Test concurrent retries, failed/ambiguous claim writes, and a recovery attempt racing an active attempt. Evidence: `test_operation_claim_review.py`, `operation_claims.log`, combined `reviewer_probes.log`.

### R-420-D02 — P1: distinguish insufficient provider evidence from absent or successful effects

`backend/routes/admin_billing_actions.py:375-410,496-512` maps a missing context field or no match in the first 100 results to `not_effected`, enabling retry. It ignores `has_more`. Conversely, a refund with matching metadata is treated as successful without examining its status.

**Reproduced through the router:**

- A committed credit on page two, with `has_more:true` on page one, becomes `not_effected` after one provider read.
- A lost recovery-context write followed by a committed credit and lost reply becomes `not_effected` with **zero provider reads**.
- A refund whose matching provider object says `status:failed` becomes operation `succeeded` and increases the local refunded total by 1000 cents.

The list cap is not a complete inventory; Stripe documents cursor pagination and `has_more`. Refund existence is also distinct from success; refund status can be pending, failed or canceled. See [Stripe pagination](https://docs.stripe.com/api/pagination) and [the Refund object](https://docs.stripe.com/api/refunds?event_types-payment_intent.payment_failed=).

**Required correction:** represent unknown/incomplete evidence separately; do not authorize a retry from missing context, a partial page, an unreadable lookup, or a still-running attempt. Exhaust the relevant inventory or retain uncertainty. Validate the provider result's target, amount and status before local completion; keep pending/failed/canceled outcomes distinct. A persisted provider ID alone is not proof of a completed refund. Add complete-page boundaries, missing context, delayed/in-flight outcomes and provider-status cases. Evidence: `actions/test_delta_actions.py`, three cases printed as `TRUNCATED_NEGATIVE`, `MISSING_CONTEXT_NEGATIVE`, `FAILED_PROVIDER_REFUND`.

### R-420-D03 — P2: keep the complete provider request stable across retries

`backend/routes/admin_billing_actions.py:770-782` places the new attempt's `act.action_id` into metadata while reusing the operation's idempotency key; refund paths use the same pattern. A retry therefore changes the request parameters under the existing key.

**Reproduced:** two allowed attempts use the same key but different `metadata.equinesync_audit_action_id`. The fake captures the differing requests; the provider consequence follows Stripe's documented contract, not a live API experiment. Stripe compares parameters for a reused v1 key and rejects mismatches. Keys can also be pruned after at least 24 hours, so a key is not a permanent substitute for recovery evidence. [Stripe idempotent requests](https://docs.stripe.com/api/idempotent_requests).

**Required correction:** durably retain the canonical provider request (including resolved amount, currency, target and metadata) and replay it unchanged under the same key. Keep per-attempt audit IDs in the local attempt history, or persist a stable initial provider-correlation ID. A changed intended operation requires a new operation identity. Use a test fake that enforces the provider's parameter-equality rule, and prove the allowed retry succeeds without a second effect. Evidence: `CHANGED_PROVIDER_PARAMS` in the action probe output.

### R-420-D04 — P1: make local completion and ledger recovery idempotent

`backend/routes/admin_billing_actions.py:338-346,413-457` re-applies a refund using the amount captured before its first attempt, while the `local_applied` flag is a later separate write. The provider-invoice ledger reconciliation also inserts again without finding or uniquely constraining a previously landed row for that operation.

**Reproduced:** refund A applies 1000 cents but loses its completion flag/ledger write; distinct refund B succeeds, raising the total to 2000. Reconciling A then overwrites the total back to **1000**. A second probe makes a provider-ledger insert land and lose its acknowledgement; reconciliation creates two ledger rows for the same operation although the provider was called once.

This is not merely the handoff's proposed possibility of a double increment. The captured-value `$set` can erase a later legitimate refund. Persisting the flag immediately afterward does not remove the failure window.

**Required correction:** bind each local financial effect to an atomic operation proof or equivalent transaction, preserving concurrent/distinct operations. Make ledger insertion unique/idempotent by logical operation and effect identity, including acknowledgement loss. Reconciliation must neither replay an already applied effect nor overwrite later accounting. Cover interleaved refunds, failure between effect and flag, landed-ledger acknowledgement loss, and concurrent reconcilers. Evidence: `REFUND_TOTAL_REWIND`, `PROVIDER_LEDGER_DUPLICATE` in the action probes.

### R-420-D05 — P2: resolve a completed provider-refund operation before mutable balance checks

`backend/routes/admin_billing_actions.py:868-883` calculates and validates the refundable balance before entering `ops.operation`. After a full refund succeeds, the same request and operation ID sees a zero balance and returns 422 instead of the stored receipt.

**Reproduced:** first full provider-invoice refund returns 200; identical retry returns 422 with remaining balance zero; provider is called only once. The missing replay obscures the earlier success precisely when the caller may have lost its response. The subscription-refund path already handles this ordering correctly.

**Required correction:** retain authentication/authorization and resource boundaries, then resolve the existing logical operation before running mutable preconditions for a new attempt. Return the completed receipt, or the existing uncertainty refusal, as appropriate. Review the void no-op paths for the same loss of operation identity. Pin full and partial provider-refund replay plus mismatched parameters/actors. Evidence: `PROVIDER_REPLAY` in the action probes.

### R-420-D06 — P2: show explicitly unknown audit verification in the editor workflow

`frontend/src/hooks/useRegisteredEditor.js:65-73` warns only for `audit_outcome_recorded === false` or `audit_outcome === "uncertain"`. When the backend correctly returns `audit_outcome_recorded:null` after an unreadable audit lookup, the hook clears the notice and calls the success callback without warning.

**Reproduced with real local Mongo:** suspend completes; final command-receipt persistence fails; GET receipt recovers the domain proof while audit reads fail. The recovered response is completed with its action ID and `audit_outcome_recorded:null`. Feeding that shape into the real hook produces no toast or notice. The independent Jest regression fails with expected warning count one, actual zero. The global audit-write-health banner does not cover this read failure. A later GET retains the saved null rather than re-reading it; that is an observation, not a separate blocker.

**Required correction:** show explicit unknown verification separately from confirmed missing/present. Keep the domain effect confirmed and prevent replay; do not coerce null into false or label the action itself failed. Leave non-audited receipts without audit fields unaffected. Test both direct and recovered completion. Evidence: `ui/repro_unknown_audit_receipt.json`, `.py`, `ui/jest.log`, and the final reviewer case in `ui/useRegisteredEditor.audit.review.test.jsx`.

## Small record corrections

- `P01-E_BUILD_RECORD_2026-10-15.md:50` still says AD-10 returns 500; current test and handoff say 502.
- `core/audit_policy.py:24-26` should name the tested boundary: every portal route, plus `/api/admin/*` and `/api/seed` on the other five routers. It is not every customer-tier route on those routers.
- Bound the new operation-receipt description. `ops.receipt_view` returns the stored receipt, whose `action` can include the free-text `reason`; checking that the top-level object lacks `reason` does not establish a recursively IDs-only payload. This does not identify a new permission expansion, but the description should match the intended projection.

Carry these with the substantive corrections, not a standalone documentation commit.

## Executed checks and limits

| Check | Independent result |
|---|---|
| Exact identity | Head/base confirmed on GitHub; delta has 22 authored files, +1693 / -354, plus the stored pack |
| Focused backend | **335 passed, zero skips**, 20 files, four deprecation warnings, using the project's nonfunctional test placeholder and isolated local database |
| Reviewer backend probes | **14 passed**: ten tests assert remaining fault observations; four confirm corrected audit primitives/classification |
| Frontend | **9 submitted tests passed**; **1 added unknown-audit regression failed**, exposing D06 |
| Local Mongo editor probes | Missing audit status preserved for suspend and disable; unknown audit state preserved by backend recovery but hidden by UI; synthetic databases cleaned up |
| SDK inspection | stripe-python 15.1.0 supports the corrected balance-transaction methods; no provider network request |
| Stored prior review | All 26 checksums valid; all 27 original ZIP members match; REVIEW.md equals delivered Markdown |
| Authored whitespace | Delta clean with `core.whitespace=cr-at-eol`, stored reviews excluded |
| GitHub | Reviewed head unchanged, auto-merge null, required review pending; all six returned check/status entries successful |

The first reviewer regression run used an empty Stripe key and yielded 334 passes / one AD-25 failure: the local-void reconciliation path instantiates a Stripe client before examining its local branch. The project conftest normally supplies a nonfunctional placeholder; the runner's empty value prevented that default. After aligning the isolated runner with the project test environment, all 335 passed. Both runs and metadata are retained. This harness discrepancy is not counted as an additional approval blocker.

The Mongo version was independently read as **8.3.4**. No provider, staging or production actions were performed, and the builder's checkout was not edited. Domain persistence in the local-Mongo probes is real; provider effects and injected audit-store faults are simulated. The 14 passing reviewer tests intentionally include tests asserting defects and must not be presented as product acceptance. No full-suite backend/frontend, CI build or mutation rerun is claimed beyond the executed checks above; the builder's isolated/full-suite flakiness interpretation is not independently established.

Return a new exact head with per-finding dispositions, targeted fault-path tests and reconciled records. Preserve the corrected R-420-02/04/05 and N-420-01 behavior. Keep mandatory operation IDs; an optional server-generated fallback would not repair these defects. If #419 or another base change lands first, reconcile and return that new head for review before arming. The 77 unresolved classifications and deferred D-08 work remain explicit; this report does not authorize new policy choices or external actions.

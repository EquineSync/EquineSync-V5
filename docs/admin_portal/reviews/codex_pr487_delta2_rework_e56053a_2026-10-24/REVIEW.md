# Codex delta-2 review — PR #487 at e56053a

**REWORK — four P2 findings remain. Keep auto-merge off.**

Reviewed 24 October 2026. This is technical review of the exact second rework, not Founder acceptance, merge authorization, ADM-005 completion, APG-01 closure, or staging/production evidence.

## Identity and scope

| Item | Verified value |
|---|---|
| PR | https://github.com/rianray2012-coder/EquineSync-V5/pull/487 |
| Head | `e56053a054bd09bce419aaf02f71a4e6b7b5bbde` |
| Tree | `955219d5a5970d5f8eeb9556b4fcd33d77e68b39` |
| Prior reviewed head / parent | `945a5cafaf92a6c305540413a747f5f55f858500` |
| Base and current main | `e19b538c7907c6d3d770d3162ea94e00f8db482b` |
| Final GitHub observation | Same published head/base; OPEN, MERGEABLE, REVIEW_REQUIRED; auto-merge null; all six check/status entries successful. CI run `40056336468`. |
| Source integrity | All 3,448 tracked blobs in the disposable extraction match the reviewed Git objects. |

Scope: delta from 945a5ca, repaired claim transitions, canonical handlers, the admin editor refusal path, approved policy/records integrity, and relevant regression tests. Builder files and shared application services were not changed. The review used a dedicated loopback Mongo process and synthetic services; no provider, staging or production request was made.

## Blocking findings

### R-487-D07 — P2: deleting the refused receipt still loses recovery after an acknowledgement failure

**Location:** `backend/core/admin_editor_commands.py:56–60`; dependent existing behavior in `frontend/src/hooks/useRegisteredEditor.js:127–161` and `core/editor_commands.py` receipt GET.

The ordinary delivered rejection is fixed. The remaining failure is that deletion removes the durable evidence a recovering client needs. A real-router synthetic-store probe lets `delete_one` commit, then raises `AutoReconnect`. `_release_refused` catches it and returns; the request emits 503 `audit_unavailable`. The domain status is unchanged, but the receipt is absent. Two subsequent receipt checks return 404 `editor_receipt_unknown` with “Keep this input held.” The existing UI keeps pending state, routes later submissions through receipt checks, and blocks discard. An unrelated actor's receipt remains intact.

A successful rejection response lost after deletion has the same absence-of-evidence problem. The reproduced case is the deletion acknowledgement loss; the browser consequence is traced from current source, not represented as a new browser test.

**Repair:** persist an identity- and input-bound confirmed-no-effect result, and make receipt recovery recognize it through a narrowly scoped client transition. If persisting that result is uncertain, retain the held state until it is reconciled. Missing receipts, failed reads or old pending commands must not become general permission to replay. A transient exception code is insufficient. Coordinate any shared editor contract change before authoring it; deleting the row to avoid a shared change is not a durable substitute.

**Required regression:** deletion/terminal-write ack loss, complete HTTP response loss, normal delivered refusal, later successful retry, unrelated actor/changed-input rejection, and unknown or actually-landed domain outcomes remaining held. Exercise the real held UI recovery path, not just a direct second POST after a 404.

Evidence: `evidence/tests/review-delete-lost.json`, `review-delete-ok.json`, `review-audit-late.json`, `test_alias_delete_probe.py`.

### R-487-D08 — P2: a headerless canonical request has no recoverable identity when its whole response is lost

**Location:** `backend/core/admin_action_claims.py:126–139` (`request_key`); packet's supported server-minted-key contract.

The API accepts a request without `Idempotency-Key`, mints `srv_…` internally, and returns the identity only in its response. If the whole response is lost, the caller never learns it. Retrying the same intended operation without a key creates a second claim and repeats a non-idempotent effect.

A real assembled-router/private-Mongo probe discards the entire first response at the test client's transport boundary after the server completes a support-note POST. The caller receives only a synthetic `ReadError`; one note exists. Retrying identical input produces 200, two notes and two completed action identities with `key_supplied=false`. The parallel control with a caller-known key returns the original receipt and leaves exactly one note.

This is a newly numbered remaining case of the original stable-identity/safe-retry requirement, not a demand to deduplicate two intentionally separate notes. Existing AC-2 covers a delivered error containing a minted key; it does not cover losing that answer.

**Repair:** establish an operation identity available to the caller before any covered non-idempotent effect, for example a caller-created key or a durable preflight identity. Inventory and migrate supported callers and preserve the alias's existing receipt identity. Do not infer identity from payload equality or blindly break existing consumers. Headerless compatibility must have an explicit safe protocol or refuse before effects after the migration, rather than claim recoverability from a key only present in a lost response.

**Required regression:** whole-response loss after committed effect, same-key retry, changed payload under the same key, and two intentional operations with different keys. Preserve privacy and canonical authorization.

Evidence: `evidence/root/canonical_response_loss.json`, `client_key_control.json`, `test_remaining.py`.

### R-487-D02 — P2, narrowed: historical completion still derives values from later live state

**Location:** `backend/routes/admin_billing_actions.py:2079–2108` (`_entry` and `complete` for barn platform-fee assignment).

The original request's actor, reason and new policy are now preserved. However, `_entry` still takes `effective_bps`, `effective_cap_cents`, `effective_mode` and `scheduled` from the current barn view at reconciliation time, then labels the ledger row with the original `plan.now` and action id. Time passing alone changes that historical record.

Real-Mongo probe: schedule a 50-bps / 1,000-cent override for 30 minutes later. The normal initial completion records effective default 75 bps / 2,500 cents and `scheduled=true`. In the failure case, the policy write lands and its acknowledgement is lost before the ledger insert. Advance only the billing module's clock by one hour and retry the same key. The inserted ledger has the original pre-activation `created_at`, but effective 50 bps / 1,000 cents and `scheduled=false`. There is one domain history entry: the defect is the historical evidence, not a duplicate policy mutation.

A separate actual-handler synthetic probe shows the related user-resolution ambiguity: reject A lands with lost acknowledgement; approve B succeeds; retry A records `admin.user.reject` with `metadata.after.role_status=active`. Live observations must not be silently presented as the original mutation's after-state.

**Repair:** derive historical result fields from the immutable original operation and an explicitly defined original as-of boundary, or persist the sanitized result with its effect proof. Preserve a separate, clearly named current reconciliation observation if needed. Do not relabel a later live view as the earlier action's ledger/result. Apply the same distinction to user/facility after-evidence where relevant; never reconstruct private fields into the claim merely to simplify this.

**Required regression:** scheduled activation crossed between effect and settlement; a later independent update before settlement; immutable initiating actor, payload and historical fields; current receipt views may separately remain current.

Evidence: `evidence/root/barn_historical_ledger.json`, `test_remaining.py`; `evidence/actions/probe_remaining_results.json`.

### R-487-D06 — P2, narrowed: maximum ObjectId and missing timestamps do not freeze the reset's membership

**Location:** `backend/seed_data.py:19–39,60–62`.

Holding an uncertain same-key reset is fixed. The first operation's delayed or ongoing deletes are still unsafe because the new bound is not an operation-start snapshot. Three schedules were reproduced through the real `/api/seed` route on private Mongo, in addition to independent synthetic service probes:

1. A later row from another ObjectId process prefix sorts below the earlier maximum within the same second. It is deleted even though its explicit `created_at` is later than the reset start.
2. A new row inserted after `started`, but before the sequential maximum-id query reaches that collection, becomes part of the maximum and is deleted. This does not depend on same-second ordering.
3. A new non-ObjectId row with no `created_at`, inserted after generation capture, matches the unconditional missing-timestamp clause and is deleted.

All three requests return 200 and the newly inserted row is gone. The route is still explicitly enabled and non-production; this does not claim a production reset or live data loss. The source/packet promise that late deletes never remove new records is unsupported.

**Repair:** establish genuine operation membership and relevant version/epoch fencing, or an exclusive maintenance boundary that actually prevents concurrent creation through all covered writers. A list captured sequentially is not automatically a start-time snapshot; maximum ids and missing timestamps cannot prove membership. Preserve audit history and the held uncertain retry behavior. Choose and document the supported database topology rather than assuming transactions exist everywhere.

**Required regression:** all three schedules above, delayed delete delivered after new records exist, uncertain same-key retry held, audit trail preserved, and no change to production prohibition.

Evidence: `evidence/root/seed_same_second_other_process.json`, `seed_insert_during_generation.json`, `seed_undated_string_id.json`, `test_remaining.py`; `evidence/actions/probe_remaining_results.json`.

## Repairs independently credited

| Prior area | Disposition on this head |
|---|---|
| D01 current authorization / completed replay writes | Resolved in inspected paths: demoted suspend replay refused; privileged completed replay does not revoke new sessions; KYC replay preserves the later pointer. |
| D02 later request payload and actor | Original fee-tier inputs and initiating actor preserved; initiator/resolver separated. Historical-live-state case above remains. |
| D03 repeated/delayed scalar writes | Proof-absence predicates verified; delayed prior status write matches zero after retry and a later action. |
| D04 stale owner and overwritten plan | Original counterexample and additional takeover schedules pass: stale owner fenced, first plan retained, one proof-fenced effect. |
| D05 truncated sibling inventory | Eligible unresolved inventory exhausted; no-op markers cleared; the boundary regression passes. |
| D06 uncertain re-derivation | Same-key uncertain seed/rewrap held; new records survive that retry. Initial reset membership case remains. |
| D07 delivered refusal | Acknowledged rejection releases/retries; lost-ack durable recovery case remains. |
| N-D01 claim data | Review-note removal verified; financial reason retention now described accurately. No new retention policy approved. |
| N-D02 rewrap receipt | Continuation cursor retained on replay; counters and privacy preserved. |

All 77 approved D-08a rows retain the exact 3/45/29 classes. The decision log, permission CSV, approved classification table and `audit_policy.py` are byte-identical to 945a5ca. The stored prior review pack verifies 51/51 checksums and all 52 members match the resident prior pack; the decisions pack verifies 9/9 and the build-record manifest 1/1.

## Measured validation and limits

- Exact-head focused run on dedicated local Mongo: **43 passed** (claim tests, 15 new delta cases, P01-E2 audit tests, recovery-disposition tests).
- Separate 22-suite/node isolated regression selection: **421 passed, 20 skipped, 1 live deselected**. It uses synthetic stores, blocks sockets and skips real-Mongo fixtures. This overlaps the focused run; do not add these into a unique test count.
- New root reviewer probes: **6 passed**. Five assert the observed defects (whole-response duplication, historical ledger drift, three reset cases); one asserts the safe caller-known-key control. Passing reproduction tests do not mean approval.
- Admin-alias fault probes: **3 passed**, including the reproduced lost-delete-ack failure and normal/no-domain-effect controls.
- Additional actual-handler synthetic controls and claim takeover scripts passed their asserted schedules; complete logs, JSON and scripts are in the pack.
- No new frontend build/Jest/browser run by this reviewer. Client recovery consequences are source-traced; current-head CI's frontend checks are independently observed green.
- No full backend rerun, production topology validation, provider operation, staging capture, authorization expansion or live data access. The review Mongo process is shut down after verification.

## Non-blocking follow-ups and shared-file boundary

- `admin_billing_actions.py:807–810` still describes automatically rereading Stripe on an uncertain same-key payout-backfill retry. The new contract holds it; correct the comment with the repair.
- The suspend replay controls prove no new revocation on replay; they do not establish actual token invalidation. An actual issuer/consumer synthetic probe found the pre-existing `revoked_at` versus `revoked` schema mismatch, plus the new handler-entry timestamp cutoff misses a token issued before the suspension write but after handler entry. Current suspension blocks the refresh route; the probe consumes after reactivation. Track this explicitly as a bounded auth follow-up; do not report synthetic timestamp assertions as proof all sessions were invalidated. This is separate from the fixed D01 replay finding.
- D07 needs a durable admin no-effect contract. Current shared `register_editor_command` already exposes `protected_receipt_handler` as a dormant opt-in with strict projection/reconciliation constraints; generic `receipt`/`command` and `useRegisteredEditor` own the recovery boundary. Reuse or extend only after agreeing its exact semantics with the shared-file owner. This review neither implements nor verifies another chat's proposed interfaces, and does not authorize changes to a different feature.

## Return to builder

Keep auto-merge off. Repair the four numbered findings, retain the passing controls, update claims/tests to the actual result, and return the exact new head/base. No new Founder policy decision is requested by this review. A new head requires review; green CI alone does not close these reproduced failures.

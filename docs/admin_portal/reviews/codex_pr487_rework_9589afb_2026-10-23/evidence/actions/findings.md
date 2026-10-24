# Independent action-handler review, PR #487 @ 9589afb

Source reviewed: `/private/tmp/equinesync-pr487-9589afb/source`; source left unchanged. Synthetic FastAPI tests in `probe_actions.py` import the real routes and real audit implementation, use a deliberately supplied in-memory `core.db`, and do not run server lifespan, use credentials, or contact Mongo/provider/staging/production. Probes passed; measured output in `probe_results.json`.

## Confirmed blocking findings

### [P2] Reconcile canonical retries before generating a second support-note effect

Changed lines: `backend/routes/admin_portal/support.py:309-318` (especially the new required-action wrapper around `$push`). Supporting unchanged code `backend/core/audit.py:421` creates a fresh action id on each call; `core/admin_editor_commands.py` only installs a proof when the editor adapter sets its context.

D-08a and this packet explicitly require stable identity, reconciliation of uncertain outcomes, aliases on one contract, and retries never repeating an effect. The canonical notes route remains callable directly and its newly added wrapper does not satisfy that contract. In a lost-write-acknowledgement probe, the real update appends one note then raises `ConnectionError`. The real audit wrapper writes `uncertain`, but the HTTP response is a generic 500 with no action identity. Retrying the identical POST (even with an identical `Idempotency-Key`) adds a second note and a second intent under a different action id. AE-6 only proves the separate editor command route, not its canonical handler. This is an incomplete newly asserted D-08a obligation, not a claim that the append route was idempotent on base.

Measured: first response 500, notes=1; retry 200, notes=2, distinct note ids and distinct audit action ids, outcomes `uncertain` and `success`.

A second real-router probe confirms the same missing reconciliation on financial policy: `/api/admin/billing/providers/synthetic-provider/fee-tier` changes standard to pro, then the DB acknowledgement is lost before the billing ledger insert. The first response is 500; identical retry returns 200 `noop`; the ledger is still empty, no success audit is added, and the prior tier is absent from the surviving intent/uncertain metadata. This path avoids duplicate update by state equality, but does not reconcile the incomplete operation.

Repair: bind the canonical execution to a stable actor/action/target/payload identity with an atomic effect proof and a receipt/reconciliation path, or require the canonical route to enter the same registered-command contract. Reject reuse with a changed payload and retain uncertainty without replay. Do not satisfy the requirement merely by deleting the guarantee from the packet. Audit all analogous direct canonical newly classified actions, including billing resync and payout backfill; an operation receipt and effect proof are needed where existing domain idempotency alone cannot settle its audit linkage. Add lost-ack/retry and delayed-write tests through the canonical HTTP route, not only an alias happy-path test.

### [P2] Keep the seed audit intent outside the reset deletion set

Changed lines: `backend/routes/admin.py:101-106`. Supporting actual invoked runner: `backend/seed_data.py:21-31` includes `audit_log` in reset collections.

The added fail-closed wrapper persists `admin.seed.intent` and then invokes the real seeder, which deletes `audit_log`, including that intent and the preceding `admin.seed.attempt`. The route then writes an orphan success outcome and returns `audit_intent_recorded=true`. The adjacent new comment says the attempt row stays, but it does not. This loses the operation's durable pre-effect record on every normal allowed seed, and a crash after that deletion leaves neither intent nor outcome. The route remains development-only, so this is not a production-execution claim.

Measured using the real seed route and actual `seed_data.run_seed` over one synthetic DB: response 200 with `audit_intent_recorded=true`; audit collection afterwards contains only `admin.seed`, zero intent rows, zero attempt rows.

Repair: exclude immutable operational audit records from the reset, or persist the required intent in a durable store outside the reset scope; ensure the final outcome links to an intent that survives. Do not recreate the intent after destructive work. Add the real seeder to a success and mid-reset interruption/read-back regression rather than only stubbing `run_seed`.

## Additional bounded observation

`backend/routes/retention.py:128` filters the rewrap result to primitive values. Actual `core/recovery_disposition.rewrap_batch:161-163` returns the counts as nested `counts: {...}`. Thus the added outcome omits all rewrapped/held/failed counters even though its comment and packet say those counters are carried. The probe's fake `_rewrap` returns flat `applied/scanned` and therefore misses the real shape. Confirmed with a real retention router and the real `rewrap_batch` over synthetic rows (configuration supplied locally): response `counts={already_current: 1}`, outcome metadata has no counts. No crypto keys or encrypted data were needed. Parent can record N-487-02 as a nonblocking correction: retain an explicit allowlist of nested integer counters and test actual service shape; never copy ciphertext/key material. Domain per-row rotation receipts still exist, so this does not claim loss of those receipts.

## Coverage

Inspected all changed handlers in admin.py, admin_billing_actions.py, admin_portal/facilities.py, support.py, users.py, retention.py; required_action/ActionHandle and the admin editor guard/adapter. Acknowledged intent precedes each newly wrapped effect on normal paths. Note-body privacy in new support/webhook audit metadata appears preserved. Effect exceptions are conservatively classified uncertain, but that label alone does not supply canonical safe retry. Permission changes remain outside this packet and no unrelated role expansion was claimed.


## Handler coverage detail

| Changed handler | Inspected outcome |
|---|---|
| seed | confirmed deletion of required intent by real runner (R above); guard/production denial unchanged |
| payouts backfill | required intent before provider list, first effect before local payout records; Stripe refusal is before effect; canonical stable operation identity/reconciliation absent |
| generic resync + subscription resync | required intent before provider/read+local mutation; effect boundary conservative; ledger carries action id via `_log_action`; each canonical call still fresh id without operation id |
| webhook event note | required intent before update; note content now excluded, only presence/length; canonical operation/reconciliation absent |
| provider/practice fee-tier assignment | shared required wrapper before target update + ledger; confirmed landed state/uncertain/noop replay missing reconciliation |
| KYC review | required intent before review+ledger+eligibility multiwrite; no note text newly added to audit; fresh review/ledger ids leave canonical retry within R above |
| KYC eligibility override | required intent before target update + ledger; before/after status metadata on normal outcome; early noop after uncertain landed first update needs same reconciliation repair |
| barn platform fee assignment | required intent before target policy/history write + ledger; before/new policy available in same target history but later ledger unconfirmed remains same reconciliation gap |
| facility PATCH + reenable | required intent before target update; changed-field-only privacy preserved; editor guard atomically stamps proof for alias, canonical path has no equivalent proof |
| support status + assign + notes | required intent before update; safe before/after identifiers on status/assign; note content excluded; canonical notes lost ack reproduced |
| users approve/reject/request-info/reactivate | `required=True` selects existing suspend pipeline; intent before update/readback; safe status metadata; alias proof available, direct call still no operation receipt |
| recovery rewrap apply | required intent before actual runner; no-op current-key scenario tested real service; nested counts omitted (N); dry-run unchanged |

Tests inspected: AE-5 covers 18 canonical action cases but omits actual seed and uses primitive flat fake rewrap result; AE-6 proves only the happy path plus exact replay of one editor alias. No new tests exercise unknown write acknowledgements on any direct canonical newly classified action. Existing complete required-action machinery classifies such errors conservatively; the missing part is using that uncertainty to prevent replay and reconcile the exact original action.

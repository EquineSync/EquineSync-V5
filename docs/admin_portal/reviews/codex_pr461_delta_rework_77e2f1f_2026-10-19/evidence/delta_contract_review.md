# P01-F contract delta review at 77e2f1f

Scope: `core/recurring_revenue.py`, the billing overview caller, D-01/D-01c/D-06 policy, revised fixtures/entity map and relevant regressions. Source was the root's immutable exact-head extraction. No source, repository, provider or live database was changed. Root owns the focused suite runs.

## Dispositions

| Original finding | Disposition | Independent evidence |
|---|---|---|
| R-461-01 | Resolved | A live, priced subscription with an unclassified workspace has population `unknown/no_evidence`, actual value remains available conditionally, headline 0. A missing workspace likewise stays unknown. |
| R-461-02 | Resolved | The business is resolved from account_id, falling back to barn_id. A Founder purchaser of a customer workspace contributes; a customer row or person cannot include a Founder workspace. No purchaser collection is read (the probe's users property raises if accessed). Conflicting synthetic row/provenance against customer workspace remains unknown and outside the subtotal. |
| R-461-05 | Resolved | The five-row original uncertainty probe yields active unknown 4, past-due unknown 1, with population reasons 5, livemode_unknown 1 and plan_missing 1. Conditional USD active actual is 12,000/2, active estimate 4,999/1 and past-due actual 5,000/1, with currencies subtotal empty. No categories are combined. |
| R-461-07 | Resolved | Independent async cursors disallow to_list and exercise both 100,000 and 100,001 subscriptions: both exhaust completely, with corresponding totals 999,900,000 and 999,909,999 cents. 1,001 workspace joins split into query sizes 1,000/1 without truncation; 1,001 plans exhaust completely. The billing overview delegates both its subscription and plan reads to these shared exhaustive loaders. |

The revised fixture headline independently sums to 65,482 cents: 9,999 + 12,500 + 12,492 + 12,499 + 7,999 + 9,993. The formerly included 9,999 unclassified workspace value is now conditional. The maintained entity map/fixture policy no longer permits absent classification to establish customer status, and purchaser classification is independent.

## Non-blocking text corrections

1. `docs/admin_portal/APG-00_FIXTURES.md:130` lists the half-to-even counterexample as 65,480. Exactly one fixture (`HALF`, 74,991 / 6 = 12,498.5) changes by one cent, so the counterexample is 65,481. The actual expected total, implementation and tests use the correct 65,482; this is only a diagnostic prose typo.
2. `backend/routes/admin_billing.py:216-217` retains the old comment that population is derived from the owner and workspace. The corrected implementation does not read the owner. Change the comment to business/workspace grain at the next authored touch; no runtime correction is required.

## Evidence

`delta_contract_probe.py` is an independent, entirely in-memory assertion script. It completed successfully and wrote `delta_contract_probe.json`. It has no network or database calls and does not import the project's test helpers. These probe cases are separate evidence, not an addition to root's pytest count.

No new blocking finding was found in this scope. This disposition alone is not a verdict on Stripe producer semantics, UI disclosure or overall PR approval.

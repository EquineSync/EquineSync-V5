# P01-F build record: one recurring-revenue contract for both admin surfaces (ADM-008, D-06 and D-01 / D-01c)

Builder: Claude Code. Reviewer: Codex. Technical review is not Founder acceptance. Built 19 Oct 2026 on branch `claude/admin-portal-p01f` from `main` `1639dfb` (the #458 merge) under `PACKET_P01-F_ADM-008.md`, decision D-06 (accepted with amendments 15 Oct 2026) and decisions D-01 / D-01b / D-01c (18 Oct 2026); implementation authority only; second in the Founder's accepted build order P01-E → P01-F → P01-D → P01-E2 → P01-H. The §2 fixtures and the entity map were revised first, as D-06 requires, and the contract's tests use them.

## The defects (ADM-008; APG-00 S6 context)

| Where | Before |
|---|---|
| `routes/admin_portal/dashboard.py` `_mrr` | `$sum` of `amount_cents` over `status=active`: no cycle normalisation (a 149,900-cent annual row counted as 149,900 a month), a missing amount read as 0, no currency, no discount, no population |
| `routes/admin_billing.py` overview and `_monthly_equivalent_cents` | half-to-even rounding (`round()`); "committed MRR" counted trialing; past-due inside the active number; catalog fallback used the **monthly** price for any cycle; an unknown row returned 0; a zero amount treated as missing and sent to the fallback |
| `routes/admin_portal/reports.py` `_by_tier` | grouped by `$tier`, a field no subscription writer sets (every writer uses `plan_tier_code`) |
| the Stripe projection (`routes/subscriptions_webhook_handlers.py`) | wrote no `currency`, no discount information and no live-mode evidence on a subscription row, so the policy's "missing is unknown" rules had nothing to read |

## Change set

| File | Change |
|---|---|
| `docs/admin_portal/APG-00_FIXTURES.md` §2 | 27 P01-F fixtures with per-row verdicts; independent expected totals (USD active actual **75,481** / 7, estimated **9,166** / 2, EUR **8,999**, zero 2, unknown 6, past-due 9,999 + 4,166 est., exclusions, population 23 / 1 / 2 / 1, unknown-population value 9,999); the R-02 override withdrawn under D-01c; EX-1 … EX-4 restated; producer note |
| `docs/admin_portal/APG-00_ENTITY_MAP.md` §3, §4 | accepted D-01 / D-01b / D-01c replace the proposals: income recipients a separate count, never summed; population values incl. `unknown`, no default of `customer`; the near-term derived rule; provenance as an excluding marker |
| `backend/core/recurring_revenue.py` (new) | the contract (`classify_subscription`, `derive_population`, `summarise`, `headline_cents`, `compute_recurring_revenue`, `half_up`, `CONTRACT_VERSION`, `PROVISIONAL_LABEL`, the shared projections) |
| `backend/core/billing_provisioning.py` | `CATALOG_CURRENCY = "usd"` beside `CYCLE_MONTHS` |
| `backend/routes/admin_portal/dashboard.py` | `_mrr` → the contract; `mrr_cents` = USD active actual subtotal; `recurring_revenue` summary; `mrr_definition` restated; coverage 11 / 11 unchanged; null when the read fails |
| `backend/routes/admin_billing.py` | overview `mrr` = {active, past_due, currency, definition, label} + `recurring_revenue`; `committed_monthly_cents` removed; `_public_sub` carries `currency`, the contract's `monthly_equivalent_cents` (null when unknown) and `recurring`; `_load_plans_by_tier` → the contract's loader; `_monthly_equivalent_cents` kept as a legacy delegate (pinned import and answers; read by no surface); the unused `CYCLE_MONTHS` import removed |
| `backend/routes/admin_portal/reports.py` | `_by_tier` groups by `plan_tier_code` |
| `backend/routes/subscriptions_webhook_handlers.py` | `_recurring_money_fields` (currency, `provider_livemode`, `recurring_discount_cents` + basis; null for a discount it cannot establish; nothing when the object has no discount keys) applied at the four subscription writes; `_retrieve_stripe_subscription` expands `discounts` |
| `frontend/src/pages/admin/AdminKpiCards.jsx` | card label; `RecurringDetail` block (estimates, zero, unknown with reasons, past-due, other currencies, exclusions, population coverage, the label); nothing when the read failed |
| `frontend/src/pages/AdminBillingDashboard.jsx` | tiles Active / Past-due recurring (USD, actual) with disclosures; detail line with the label and coverage; per-row basis in the table and the detail drawer |
| `backend/tests/test_recurring_revenue_p01f.py` (new) | RR / PR / EX cases (53) |
| `backend/tests/test_admin_portal_observed_vs_zero_p01g.py` | OZ-1 row carries the contract's evidence; OZ-3 fails `find` (the contract's read) instead of an aggregation; `_Failing` makes `find` raise synchronously |
| `backend/tests/test_admin_billing_15e.py` (live-only) | `_seed_sub` writes the evidence; `test_overview_math_active_and_past_due_recurring` replaces the committed-MRR case; the fallback case asserts `catalog_estimate`; both sign in with a platform role (`_mint_user(platform_role=…)`, additive) |
| `backend/tests/live_test_allowlist.txt` | the renamed 15e node (live inventory count unchanged: 20 of 21 in that file) |
| `frontend/src/pages/admin/AdminKpiCards.recurring.test.jsx`, `frontend/src/pages/AdminBillingDashboard.recurring.test.jsx` (new) | 4 + 3 cases |
| `docs/admin_portal/reviews/codex_pr458_approval_ff06aa1_2026-10-19/` | the #458 approval pack stored byte-for-byte from the reviewer's resident copy (13 / 13 checksums; `REVIEW.md` identical to the delivered markdown) |

## Acceptance → tests (local, 19 Oct 2026)

| Run | Command | Result |
|---|---|---|
| P01-F suite | `APP_ENV=test MONGO_URL=mongodb://localhost:27017 DB_NAME=equinesync_test python -m pytest backend/tests/test_recurring_revenue_p01f.py -q -p anyio` | **53 passed** (EX-1, EX-2 on local standalone Mongo 7; the harness database created and dropped) |
| touched in-process suites | `… backend/tests/test_admin_portal_observed_vs_zero_p01g.py backend/tests/test_six_month_billing_cycle.py backend/tests/test_store_subscription_source_model.py backend/tests/test_directive23_webhook_resolution.py` | **67 passed** with the P01-F suite in the same run (120 total) |
| guards | `backend/tests/test_service_register_and_stead.py backend/tests/test_admin_portal_route_lock_guard.py scripts/tests/test_brand_spelling.py`; `python scripts/check_brand_spelling.py --root .` (803 files, 0 violations); `git -c core.whitespace=cr-at-eol diff --check` (review archives excluded) | passed / clean |
| live-API suites against a local uvicorn (`server:app`, port 8001, local Mongo, all `DISABLE_*` loops set) | `REACT_APP_BACKEND_URL=http://127.0.0.1:8001 … backend/tests/test_admin_portal_admin7a.py backend/tests/test_subscriptions_15b.py backend/tests/test_directive23_webhook_resolution.py backend/tests/test_admin_portal_admin2.py` | all passed (incl. `test_kpis_mrr_excludes_trialing`; 15b exercises the producer change end to end) |
| the two rewritten 15e cases | `… backend/tests/test_admin_billing_15e.py::test_overview_math_active_and_past_due_recurring …::test_overview_mrr_falls_back_to_plan_catalog_when_amount_cents_missing` | **2 passed** against the same server; the other 19 cases in that live-only file fail locally with 403 "Platform role required" for their barn-role user, as before this packet (Audit X3), and are never run in CI |
| frontend | `CI=true npm test -- --watchAll=false --ci --runTestsByPath src/pages/admin/AdminKpiCards.recurring.test.jsx src/pages/admin/AdminKpiCards.unavailable.test.jsx src/pages/AdminBillingDashboard.recurring.test.jsx` | **11 passed** |

Not run here: the whole backend non-live set under the known-failure gate (CI), the whole frontend suite (CI), any staging or production action.

## What the numbers mean

The contract's headline is the subtotal supported by actual amounts in one currency and one bucket. On production rows written before this packet it will read **0 with every row counted as unknown** (`livemode_unknown`, `currency_missing`, `discount_unknown`) until a webhook event or an operator resync re-projects each row; that is the Founder's policy applied (D-06 (5), D-01c "missing live-mode evidence is unknown, not live") and it is disclosed on both surfaces, not worked around. No backfill is performed (SR-04 / SR-05).

## Limitations

F-P01F-1 (`items[0].price.unit_amount` without quantity), F-P01F-2 (webhook discounts arrive as ids; the resync expands them), F-P01F-3 (pre-packet rows unknown until re-projected): see the packet. The real-database harness proves exclusion only; eligibility arithmetic is proven in-process on rows that are never written to any database.

## What this is not

Not Founder acceptance of P01-F, not ADM-008 completion, not APG-01 closure, not the population field or backfill (ADM-054), not a unique-customer or income-recipient count (D-01), not a staging capture, not a production promotion or any live action.

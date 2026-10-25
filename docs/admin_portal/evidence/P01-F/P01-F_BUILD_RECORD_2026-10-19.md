# P01-F build record: one recurring-revenue contract for both admin surfaces (ADM-008, D-06 and D-01 / D-01c)

Builder: Claude Code. Reviewer: Codex. Technical review is not Founder acceptance. Built 19 Oct 2026 on branch `claude/admin-portal-p01f` from `main` `1639dfb` (the #458 merge), rebased onto `9d6f297` (the #459 merge) before review; corrected the same day for Codex REWORK R-461-01..07 and advisory N-461-01 at `d403303` (section "Codex R-461 corrections" below) under `PACKET_P01-F_ADM-008.md`, decision D-06 (accepted with amendments 15 Oct 2026) and decisions D-01 / D-01b / D-01c (18 Oct 2026); implementation authority only; second in the Founder's accepted build order P01-E → P01-F → P01-D → P01-E2 → P01-H. The §2 fixtures and the entity map were revised first, as D-06 requires, and the contract's tests use them.

## The defects (ADM-008; APG-00 S6 context)

| Where | Before |
|---|---|
| `routes/admin_portal/dashboard.py` `_mrr` | `$sum` of `amount_cents` over `status=active`: no cycle normalisation (a 149,900-cent annual row counted as 149,900 a month), a missing amount read as 0, no currency, no discount, no population |
| `routes/admin_billing.py` overview and `_monthly_equivalent_cents` | half-to-even rounding (`round()`); "committed MRR" counted trialing; past-due inside the active number; catalog fallback used the **monthly** price for any cycle; an unknown row returned 0; a zero amount treated as missing and sent to the fallback |
| `routes/admin_portal/reports.py` `_by_tier` | grouped by `$tier`, a field no subscription writer sets (every writer uses `plan_tier_code`) |
| the Stripe projection (`routes/subscriptions_webhook_handlers.py`) | wrote no `currency`, no discount information and no live-mode evidence on a subscription row, so the policy's "missing is unknown" rules had nothing to read |

## Change set (historical: as built at `d403303`; superseded where the "Codex R-461 corrections" and "Codex R-461-D corrections" sections below say so, in particular the 75,481 / 7 totals, the 53-case count, the `derive_population` owner read and the single `discounts` expansion)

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

## Acceptance → tests (historical: local runs at `d403303`; current counts are in the correction sections below)

| Run | Command | Result |
|---|---|---|
| P01-F suite | `APP_ENV=test MONGO_URL=mongodb://localhost:27017 DB_NAME=equinesync_test python -m pytest backend/tests/test_recurring_revenue_p01f.py -q -p anyio` | **53 passed** (EX-1, EX-2 on local standalone Mongo 7; the harness database created and dropped) |
| touched in-process suites | `… backend/tests/test_admin_portal_observed_vs_zero_p01g.py backend/tests/test_six_month_billing_cycle.py backend/tests/test_store_subscription_source_model.py backend/tests/test_directive23_webhook_resolution.py` | **67 passed** with the P01-F suite in the same run (120 total) |
| guards | `backend/tests/test_service_register_and_stead.py backend/tests/test_admin_portal_route_lock_guard.py scripts/tests/test_brand_spelling.py`; `python scripts/check_brand_spelling.py --root .` (803 files, 0 violations); `git -c core.whitespace=cr-at-eol diff --check` (review archives excluded) | passed / clean |
| live-API suites against a local uvicorn (`server:app`, port 8001, local Mongo, all `DISABLE_*` loops set) | `REACT_APP_BACKEND_URL=http://127.0.0.1:8001 … backend/tests/test_admin_portal_admin7a.py backend/tests/test_subscriptions_15b.py backend/tests/test_directive23_webhook_resolution.py backend/tests/test_admin_portal_admin2.py` | all passed (incl. `test_kpis_mrr_excludes_trialing`; 15b exercises the producer change end to end) |
| the two rewritten 15e cases | `… backend/tests/test_admin_billing_15e.py::test_overview_math_active_and_past_due_recurring …::test_overview_mrr_falls_back_to_plan_catalog_when_amount_cents_missing` | **2 passed** against the same server; the other 19 cases in that live-only file fail locally with 403 "Platform role required" for their barn-role user, as before this packet (Audit X3), and are never run in CI |
| frontend | `CI=true npm test -- --watchAll=false --ci --runTestsByPath src/pages/admin/AdminKpiCards.recurring.test.jsx src/pages/admin/AdminKpiCards.unavailable.test.jsx src/pages/AdminBillingDashboard.recurring.test.jsx` | **11 passed** |

Not run here: the whole backend non-live set under the known-failure gate (CI), the whole frontend suite (CI), any staging or production action.

## Codex R-461 corrections (19 Oct 2026)

| Finding | Correction | Regression |
|---|---|---|
| R-461-01 missing population counted as customer | `derive_population` returns unknown (`no_evidence`) when a workspace has no classification and no marker; no "derived inclusion" exists; FX-S-DERIVED → FX-S-UNCLASSIFIED (conditional); totals recomputed independently (USD active actual **65,482** / 6; conditional **29,997** / 3; unknown facts 8; population 23 / 2 / 2) | RR-G, RR-T, RR-1..27 |
| R-461-02 first-explicit-wins conflated purchaser and business | population resolved at the billing-workspace grain (`account_id`, else `barn_id`); the purchaser is not read; a row label cannot include; conflicts (marker or contradicting label against a customer workspace) are unknown; a missing workspace is unknown; the `users` read is gone | RR-G (rule table and the three probe directions through the loader), EX-2, EX-4 |
| R-461-03 the pinned client's `source.coupon` shape | `_coupon_of` reads `source.coupon` (2026-04-22.dahlia) and the legacy flat `coupon`; `SUBSCRIPTION_RETRIEVE_EXPAND` = `discounts.source.coupon`, `items.data.discounts`, `customer.discount.source.coupon` | PR-4, PR-7, PR-RS (client fake with the pinned `retrieve(id, params=...)` signature; expansions asserted; unresolved reference stays unknown) |
| R-461-04 false actual net amounts | three discount scopes (subscription, item, expanded customer) must each be observed; every reference expanded; `applies_to.products` checked against the price's product (id or expanded); quantity ≠ 1 and a second item are unknown; at most one applicable recurring coupon | PR-3, PR-12, PR-13, PR-14, PR-15, PR-16 |
| R-461-05 population uncertainty hid other unknowns | per-row `population`, `live` and value facts; `disposition` counted / conditional; `unknown` counts every unknown fact with its reason; `conditional_value` per currency, bucket and basis (`CONDITIONAL_LABEL`); `live` coverage | RR-X (the five-row cross product), RR-T, the per-row fact test |
| R-461-06 non-USD past-due omitted | both surfaces render every reported currency's active **and** past-due blocks (actual and estimated with counts) and the conditional value the same way | KPI card: EUR-only past-due, mixed USD / EUR; billing dashboard: EUR-only past-due, mixed |
| R-461-07 silent truncation | `_exhaust` iterates every cursor (`async for`, no `to_list(length=…)`) for subscriptions, workspaces (`$in` in chunks of 1000) and plans; the overview uses `load_subscriptions` | RR-B (100,001 rows → 100,001 and 999,909,999 cents; source assertions that the capped call is absent) |
| N-461-01 (advisory) stale discount after expiry | the producer records `recurring_discount_end`; the contract treats a stored discount past its end as no longer applying at read time | RR-N, PR-5, PR-RS |

Local results after the corrections (19 Oct): `test_recurring_revenue_p01f.py` **64 passed**; P01-F + P01-G + six-month + store source model + Directive 23 in one run **132 passed**; admin frontend suites **103 passed** (new cases 6 + 4); guards and the live-API suites re-run as listed below.

## Codex R-461-D corrections (delta REWORK at `77e2f1f`, 19 Oct 2026)

| Finding | Correction | Regression |
|---|---|---|
| R-461-D01 expanded customer persisted as the customer id | `_ref_id` normalises every expandable reference to its id string at the six `stripe_customer_id` persistence sites (the payment-intent branch is a lookup, not a write; N-461-D2-02); the expanded object stays transient | PR-RS (id persisted, no field leak), PR-D01 (string and expanded inputs on the existing-row, bootstrap and created paths; real account synchronisation; string-id lookup; billing detail renders after the resync) |
| R-461-D02 customer discount applied despite a subscription discount | provider precedence before applicability: the customer scope is effective only when the subscription carries no discount of its own; subscription + item on the one item is `stacked_scopes` (unknown) | PR-17, PR-8 corrected |
| R-461-D03 count labels at the wrong grain | population coverage labelled as subscription rows classified through the billing workspace; zero / unknown moved to an all-currencies disclosure; `count_grain` on the summary | RR-C; KPI and billing grain-label cases |
| N-461-D01 | fixtures half-even counterexample 65,481; the d403303 sections above marked historical; stale comments corrected; F-P01F-4 reworded | — |

Local results after the D corrections (19 Oct): `test_recurring_revenue_p01f.py` **67 passed**; P01-F + P01-G + six-month + store source model + Directive 23 in one run **135 passed**; the two P01-F frontend suites **12 passed** (7 + 5); guards and the live-API suites re-run as recorded in the handoff.

## Codex delta-2 approval and notes (19 Oct 2026)

Codex APPROVED `9c7a108` (`reviews/codex_pr461_approval_9c7a108_2026-10-19/`); squash-merged as `5bccfb6` (tree `73db0501` identical). Founder accepted P01-F the same day (D-23). Notes applied in the records touch recording D-23: N-461-D2-01 (an item-level discount together with a customer discount is unknown, `item_and_customer_unresolved`; PR-17's item case replaced by that boundary with observed-empty, observed-nonempty and unobserved customer controls), N-461-D2-02 (six persistence sites), N-461-D2-03 (fixtures grain wording).

## What the numbers mean

The contract's headline is the subtotal supported by actual amounts in one currency and one bucket. On production rows written before this packet it will read **0 with every row counted as unknown** (`livemode_unknown`, `currency_missing`, `discount_unknown`) until an operator resync re-projects each row (a webhook event establishes currency and live mode but not the customer discount scope, so the row stays unknown on discount); that is the Founder's policy applied (D-06 (5), D-01c "missing live-mode evidence is unknown, not live") and it is disclosed on both surfaces, not worked around. No backfill is performed (SR-04 / SR-05).

## Limitations

F-P01F-1 (`items[0].price.unit_amount` without quantity), F-P01F-2 (webhook discounts arrive as ids; the resync expands them), F-P01F-3 (pre-packet rows unknown until re-projected): see the packet. The real-database harness proves exclusion only; eligibility arithmetic is proven in-process on rows that are never written to any database.

## What this is not

Not Founder acceptance of P01-F, not ADM-008 completion, not APG-01 closure, not the population field or backfill (ADM-054), not a unique-customer or income-recipient count (D-01), not a staging capture, not a production promotion or any live action.

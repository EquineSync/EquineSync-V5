# PR #461 — Codex technical review: REWORK

Reviewed head: **d40330357a17d1bcd233f32ed75ba798b42133ca**  
Base / main checked: **9d6f2972effd4c02c215e8f4c012ec774c60c539**  
Date: 19 October 2026  
PR: [EquineSync-V5 #461](https://github.com/rianray2012-coder/EquineSync-V5/pull/461)  
Scope: P01-F / ADM-008, the recurring-revenue contract, its producers and consumers, tests, fixtures and decision records.

**Do not arm auto-merge on this head.** Seven blocking findings remain. This is technical REWORK, not a request for a new Founder policy decision: the existing D-01c and D-06 decisions supply the relevant rules.

The review used an extracted exact-head tree, leaving the shared checkout untouched. All 35 changed files match their Git blobs. The final GitHub snapshot still has this head and base, auto-merge null, and all six reported checks successful; all three checks returned by GitHub's required-check query also pass. Those passes do not cover the counterexamples below.

## Blocking findings

### R-461-01 — [P1] Missing population evidence is counted as customer revenue

Location: backend/core/recurring_revenue.py, lines 146–150.

When no explicit classification, marker or platform role exists, derive_population returns included / derived / customer. An active, live, otherwise fully evidenced USD subscription without any population evidence therefore adds 9,999 cents to the actual customer subtotal.

D-01c explicitly says missing or unverified classification is unknown; absence of a marker or a live payment cannot establish customer status. The provisional label does not authorize the opposite default. APG-00_ENTITY_MAP.md and FX-S-DERIVED in APG-00_FIXTURES.md repeat the incorrect rule; the expected totals include that row.

**Required correction:** no-evidence rows remain population-unknown and outside customer subtotals, with reconciliation value and coverage retained. Correct the derived-rule documentation, fixture verdict and independently calculated totals. Add a regression for a normal live payment with no verified business classification.

Evidence: evidence/contract_probe_primary.json → unclassified_and_unmarked. Controlling policy: docs/admin_portal/decisions/founder_decisions_2026-10-18/FOUNDER_DECISIONS_APPROVED.md, D-01c.

### R-461-02 — [P1] First-explicit-wins conflates the purchaser and the customer business

Location: backend/core/recurring_revenue.py, lines 133–145.

The function takes the first population value in subscription → owner person → workspace order. Independent probes show:

- A Founder-classified person administering a customer-classified workspace causes the customer's subscription to be excluded.
- A customer-classified subscription overrides a Founder-classified workspace and is included.
- A customer-classified purchaser likewise overrides a Founder-classified workspace.

D-01/D-01c distinguish the billing workspace from its purchaser and require independent classification of people and businesses. Changing only the fallback in R-461-01 leaves these explicit cases wrong.

**Required correction:** resolve the counted business at the billing-workspace/account grain, keep the person's classification independent, and do not let a purchaser or conflicting row label establish business eligibility. Conflicting or unresolved business evidence remains unknown; proven fixture provenance still cannot become eligible merely by assigning customer. Test these three directions and absent/unresolved workspace evidence.

Evidence: evidence/contract_probe_primary.json → founder_person_real_customer_workspace, customer_subscription_founder_workspace, customer_person_founder_workspace.

### R-461-03 — [P2] The promised Stripe resync cannot resolve the pinned client's discount shape

Locations: backend/routes/subscriptions_webhook_handlers.py, lines 218–222 and 571–575.

The projection reads discount.coupon, while the pinned stripe-python 15.1.0 client uses API 2026-04-22.dahlia, whose Discount carries an expandable coupon reference under source.coupon. The retrieve expands only discounts. Exercising the actual SDK with a local HTTP transport confirms that version and request. Even a fully expanded source.coupon is rejected as unknown:coupon_unexpanded; the old flat-coupon control correctly produces a 2,000-cent discount.

This is a safe unknown result, but the implemented recovery path does not do what F-P01F-2 promises: discounted rows cannot be resolved through that resync under the supported current shape. This is not a Python retrieve-signature defect. [Stripe Discount object](https://docs.stripe.com/api/discounts/object)

**Required correction:** normalize the intentionally supported API shapes and request the necessary nested expansion. Test realistic SDK request/response handling through the producer/resync path, including unresolved references remaining unknown. Do not simply convert the unknown to zero.

Evidence: evidence/producer_probe_primary.json → real_sdk_local_transport, modern_coupon_even_when_fully_expanded, legacy_shape_positive_control. The transport was local; no Stripe request was sent.

### R-461-04 — [P1] Discount evidence can produce false actual net amounts

Locations: backend/routes/subscriptions_webhook_handlers.py, lines 195–208 and 234–257.

An empty subscription-level discounts list is taken as proof of no discount. A single-item, quantity-one subscription with that empty list and a visibly unexpanded item discount is projected with a zero discount; the contract then labels the full 10,000 cents actual, with no unknown reason. This does not depend on the disclosed multi-item/quantity limitation.

The recognized flat-coupon path also subtracts a 20% coupon restricted to an unrelated product: 8,000 cents is returned as actual instead of 10,000. Stripe supports item discounts and product restrictions; attaching a coupon does not prove it applies to this price. [Stripe subscription coupon rules](https://docs.stripe.com/billing/subscriptions/coupons)

**Required correction:** establish the relevant discount scopes and applicability before asserting zero or a deduction. Handle item/customer-inherited evidence within the supported contract, or explicitly leave unresolved net values unknown. Resolve product restrictions, or retain uncertainty. Add both counterexamples and a fully established no-discount control through the producer and contract.

Evidence: evidence/producer_probe_primary.json → single_item_unexpanded_discount, inapplicable_product_coupon. These are synthetic offline payloads, not claims about existing customer subscriptions.

### R-461-05 — [P2] Population uncertainty hides other unknowns and combines unlike value buckets

Locations: backend/core/recurring_revenue.py, lines 252–259 and 313–317.

A population-unknown row returns before live-mode uncertainty is applied; summary processing then skips value-unknown reason counting. The reconciliation value is one amount per currency, combining actual and catalog estimates, active and past-due.

The probe combines unknown-population rows with 9,000 active actual cents, 5,000 past-due actual cents, a 4,999-cent catalog estimate and 3,000 cents lacking live-mode evidence. A fifth row lacks amount/plan evidence. It reports population_unknown_value.usd = 21,999, while unknown.active and unknown.past_due are zero and unknown.reasons is empty. Thus population is presented as the uncertainty even where live mode or valuation is independently unknown. Both UIs faithfully render this flattened result.

**Required correction:** preserve independent population, live-mode and value facts and reason counts. Keep reconciliation money separate by currency, active/past-due and actual/estimated basis; label any additional conditional value accurately. A missing value cannot disappear from unknown coverage because population is also unknown. Add cross-product cases and carry the revised contract through both surfaces.

Evidence: evidence/contract_probe_primary.json → unknown_population_collapses_independent_uncertainties.

### R-461-06 — [P2] Both overview disclosures omit non-USD past-due value

Locations: frontend/src/pages/admin/AdminKpiCards.jsx, lines 66–68; frontend/src/pages/AdminBillingDashboard.jsx, lines 334–336.

The contract correctly reports one fully evidenced EUR past-due subscription as 12,345 cents / count 1. Both UIs display only the non-USD active block, so they show EUR active zero and never display the EUR 123.45 past-due amount. USD past-due is also zero. Choosing a USD headline is allowed; silently losing a separately supported currency/status bucket is not the D-06 disclosure.

**Required correction:** render every reported currency's active and past-due values with actual/estimate distinctions and counts, without currency aggregation. Add EUR-only past-due and mixed USD/EUR regressions to both surfaces.

Evidence: evidence/surfaces_currency_probe_primary.json. The probe server-renders the exact KPI disclosure and executes the exact billing disclosure helpers. It is not a browser or deployed-service observation. Current Jest fixtures only exercise non-USD active value.

### R-461-07 — [P2] Fixed cursor limits silently publish incomplete inventories

Location: backend/core/recurring_revenue.py, lines 370–383, especially line 371. Related paths: load_plans_by_tier at line 359 and the caller-supplied subscription scan in backend/routes/admin_billing.py, lines 218–220.

The contract promises every subscription but takes at most 100,000 without detecting overflow or declaring partial coverage. A length-faithful fake containing 100,001 eligible rows yields subscriptions_total = 100,000 and 999,900,000 actual cents instead of 999,909,999. Nothing in the summary signals truncation. The new KPI path therefore loses the completeness of the preceding aggregation once that bound is crossed. Owner/workspace and plan reads have analogous caps.

**Required correction:** exhaust/paginate the required inventory, or detect overflow and return explicit unavailable/partial coverage. Apply the same guarantee to the billing caller's preloaded list and required joins. Exactly-at-limit and limit-plus-one tests should prove either complete results or an honest refusal; silently accepting the first page is not sufficient.

Evidence: evidence/contract_probe_primary.json → subscription_scan_is_silently_capped. This is a local synthetic boundary test, not an assertion that today's dataset exceeds the limit.

## Non-blocking note

**N-461-01 — Discount validity is only checked when projected.** The helper examines a repeating discount's end at projection time but stores only the resulting cents/basis. Without a later corrective projection, the stored discount remains effective in subsequent summaries after expiry. The offline probe demonstrates that conditional stale-data behavior; this review did not establish whether the configured live Stripe event stream guarantees a corrective subscription update at expiry. Preserve/re-evaluate known validity, or document and test the evidence-freshness boundary when addressing the producer. This is advisory, not an eighth blocking finding or proof of a production incident.

## Independent validation and limits

| Check performed by Codex | Result |
|---|---|
| P01-F, P01-G, six-month billing, store source model and service-register guard suites | 116 passed, no skips |
| KPI recurring/unavailable and billing recurring frontend suites | 3 suites, 11 tests passed |
| Contract, producer and surface counterexample scripts | All completed; primary reruns match independent reviewer receipts |
| Stored #458 approval pack | 13/13 checksums; all 14 members byte-identical to resident pack |
| P01-F build-record checksum | Verified |
| Backlog/gate structure | 54 unique tasks, 27 columns, complete gate membership; CRLF preserved |
| Authored whitespace | Clean with CRLF allowance; archived reviews excluded |
| Source identity | All 35 changed files match the exact reviewed Git head |
| Final GitHub state | Head/base unchanged; auto-merge off; six reported checks successful; three required checks returned by GitHub pass |

The additional producer-only run passed 12 tests; it overlaps the 116-test run and is not added to that total. The two real-Mongo exclusion cases in the focused suite created and removed isolated marked local test databases. The 100,001-row boundary probe was in memory. No live Stripe, staging, production, backfill or role action was performed. No whole-suite local run or deployed UI verification is claimed.

The shared contract, half-up rounding for covered known inputs, explicit-zero no-fallback behavior, and query-failure unavailable handling are useful foundations. Passing existing tests does not resolve the demonstrated policy and accounting counterexamples.

## Return for delta review

Keep auto-merge off. Resolve R-461-01 through R-461-07, correct the maintained records and independent fixtures, and return the new exact head with measured regression results. Preserve the already accepted policy and the distinction between actual, estimated, excluded and unknown values. No live data migration or provider operation is needed to demonstrate these repairs.

This review does not grant Founder acceptance of P01-F, ADM-008 completion, APG-01 closure, population backfill authority, staging verification or production authorization.


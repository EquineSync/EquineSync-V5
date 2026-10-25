# Build packet P01-F: one recurring-revenue contract for both admin surfaces (ADM-008, decisions D-06 and D-01 / D-01c)

```text
Gate: APG-01 / review checklists RV-02, RV-B, RV-D, RV-H, RV-I, RV-04, RV-05, RV-07, RV-08
Task: ADM-008 Unify recurring revenue and plan-tier definitions
Owner: Claude Code builds; Codex reviews. Accountable: Founder.
Status: BUILT 19 Oct 2026 on a branch from main 1639dfb, second in the Founder's
  accepted build order (P01-E → P01-F → P01-D → P01-E2 → P01-H), under D-06
  (accepted with amendments 15 Oct 2026) and D-01 / D-01b / D-01c (accepted
  18 Oct 2026); implementation authority only. Codex REWORK R-461-01..07 and
  advisory N-461-01 (19 Oct, at d403303) applied the same day (section "Codex
  R-461 corrections" below); Codex delta REWORK R-461-D01..D03 and notes
  N-461-D01 (at 77e2f1f) applied the same day (section "Codex R-461-D
  corrections" below). Codex APPROVED 9c7a108 (delta-2, 19 Oct;
  reviews/codex_pr461_approval_9c7a108_2026-10-19/; notes N-461-D2-01..03
  non-blocking, applied below); squash-merged 19 Oct 2026 13:41:17Z as
  5bccfb6 (parent 9d6f297; tree 73db0501 identical to the approved head).
  **Founder ACCEPTED P01-F on 19 Oct 2026 (D-23)** within the reviewed scope
  and documented limitations; ADM-008 is complete within that scope. Not
  APG-01 closure, not a staging or production action, not a backfill, not
  publication of the totals as trusted metrics (D-06 (7)).
  Packet row: APG-00_FIXTURES.md §3 (P01-F, medium / money).

Problem (APG-00 findings; ADM-008):
  Three surfaces computed "MRR" three ways: routes/admin_portal/dashboard.py
  summed amount_cents over status=active (no cycle normalisation, no currency,
  a missing amount read as 0); routes/admin_billing.py normalised by cycle with
  half-to-even rounding, counted trialing in a "committed" number, fell back to
  the catalog's *monthly* price for any cycle and returned 0 for an unknown
  row; routes/admin_portal/reports.py grouped subscriptions by a `tier` field
  no writer sets. No surface read a discount, a currency or live-mode
  evidence, and none excluded test, demo, UAT or synthetic populations.

Acceptance criteria (APG_BACKLOG.csv ADM-008):
  Fixture totals reconcile monthly / six-month / annual, discounts, trials,
  past-due, currencies and missing amounts; plan_tier_code mapping explicit;
  two existing surfaces agree.

Decision inputs (verbatim policy in APG_DECISION_LOG.md):
  D-06 (1)-(7): net recurring value after recurring discounts; trials and
    cancelled excluded; past-due separate; normalise by cycle, round half-up
    per subscription, then sum; currencies separate; an explicit zero is not
    missing and never falls back; catalog fallback by plan AND cycle as a
    separate estimated contribution outside the actual subtotal; missing
    amount / cycle / currency / discount disclosed as unknown (missing
    currency is not USD; missing discount is not "no discount"); fixtures and
    totals revised first; both surfaces one contract; D-01c exclusion still
    required before publication as trusted customer metrics.
  D-01: workspace account_id canonical; people, accounts, facilities,
    subscriptions and income recipients counted separately; income
    recipients reported beside workspace counts until an explicit mapping
    exists, never summed. D-01b: no parent-organisation account.
  D-01c (near-term, assigned to this packet): derived exclusions from seed /
    provenance markers; missing or conflicting classification is unknown,
    never customer; a platform role alone neither excludes nor proves; every
    derived total labelled "Provisional — derived exclusions; classification
    incomplete" with included / excluded / unknown coverage; unknown money
    stays visible; missing live-mode evidence is unknown, not live. The field,
    its history and the backfill are ADM-054 (APG-06), not this packet.

Scope:
  docs/admin_portal/APG-00_FIXTURES.md §2 (revised first, as D-06 requires):
    27 P01-F subscription fixtures with per-row verdicts and independent
    expected totals; the R-02 "population: customer on a provenance row"
    override withdrawn under D-01c (simulated eligibility exists only as
    in-memory rows; the real-database harness proves exclusion only).
  docs/admin_portal/APG-00_ENTITY_MAP.md §3, §4: the accepted D-01 / D-01b /
    D-01c rules replace the proposals (income recipients separate; population
    values incl. unknown; no default of customer; the derived rule).
  backend/core/recurring_revenue.py (new): the contract. classify_subscription
    (status → bucket; three independent facts per row: population, live mode,
    value with basis actual / zero / catalog_estimate / unknown and named
    reasons; disposition counted / conditional / excluded_*; half_up),
    derive_population (D-01c at the billing-workspace grain; the purchaser is
    not read; absence of evidence is unknown), summarise (per currency, per
    bucket, per basis; zero; unknown facts with reasons; conditional value;
    exclusions by kind; population and live-mode coverage), headline_cents,
    compute_recurring_revenue (exhausts subscriptions, workspaces and plans,
    no length cap; any read failure propagates), CONTRACT_VERSION,
    PROVISIONAL_LABEL, CONDITIONAL_LABEL.
  backend/core/billing_provisioning.py: CATALOG_CURRENCY ("usd", the currency
    ensure_stripe_catalog creates Prices in and price_catalog_mismatch checks).
  backend/routes/admin_portal/dashboard.py: the KPI MRR read is the contract;
    mrr_cents is the USD active actual subtotal (a genuine 0 when there is
    none; null when the read failed, named in _unavailable as before), with
    the full summary in recurring_revenue and mrr_definition restated.
    Coverage stays 11 of 11.
  backend/routes/admin_billing.py: the overview's mrr is
    {active_monthly_cents, past_due_monthly_cents, currency, definition,
    label} plus recurring_revenue (the same summary); committed_monthly_cents
    (active + trialing + past_due, Decision #4c) is removed as superseded by
    D-06. The subscription projection carries monthly_equivalent_cents (null
    when unknown), currency and recurring {basis, currency, unknown_reasons,
    contract}. _monthly_equivalent_cents remains only as a legacy helper
    delegating to the contract (its pinned import and answers kept; no
    surface reads it).
  backend/routes/admin_portal/reports.py: the subscriptions report groups by
    plan_tier_code (the field every writer sets), not `tier`.
  backend/routes/subscriptions_webhook_handlers.py (the producer):
    _recurring_money_fields projects currency, provider_livemode and
    recurring_discount_cents (+ basis, + recurring_discount_end) from the
    Stripe subscription object at every subscription write (checkout
    completed, subscription created, subscription updated in both branches).
    The discount is established only when every scope was observed
    (subscription-level, the single item's, the expanded customer's), every
    reference resolves to a coupon (the pinned API's source.coupon or the
    legacy flat coupon), applicability is decided (applies_to.products),
    quantity is 1 and there is one item, and at most one recurring coupon
    applies; otherwise null (unknown) with the reason in the basis. The
    resync retrieve expands discounts.source.coupon, items.data.discounts and
    customer.discount.source.coupon (SUBSCRIPTION_RETRIEVE_EXPAND).
  frontend/src/pages/admin/AdminKpiCards.jsx: the card is "Recurring revenue
    (active, actual, USD)" with a detail block: USD active and past-due
    (actual, estimated, zero, unknown), every other currency's active AND
    past-due blocks (actual and estimated with counts), the unknown facts
    with reasons and live-mode coverage, the conditional value per currency
    / bucket / basis, exclusions, population coverage and the provisional
    label; nothing when the read failed.
  frontend/src/pages/AdminBillingDashboard.jsx: tiles "Active recurring
    (USD, actual)" and "Past-due recurring (USD, actual)" with their
    disclosures, a detail line with the same per-currency / bucket / basis
    blocks, unknown facts, live-mode and population coverage and the label;
    each table row shows its basis ("unknown (reasons)", "(est.)", other
    currency).

Out of scope (named, not done):
  A production backfill of currency / discount / live-mode onto existing
    rows (SR-04 / SR-05; a separately authorised production write). Until an
    operator resync re-projects a row, it is reported as unknown. That is
    the policy's consequence, disclosed, not worked around.
  The population field, its history and the backfill (ADM-054, APG-06).
  Income-recipient counts and the income-to-workspace mapping (D-01; no
    surface in this packet publishes a unique-customer headline).
  Store-offer (introductory price) evidence for store rows: a store row has
    no discount information and is reported unknown (discount_unknown).
  The producer's gross amount: items[0].price.unit_amount, as before
    (recorded as limitation F-P01F-1 below); a quantity other than 1 or a
    second item now makes the discount unknown rather than a false actual.

Codex R-461 corrections (REWORK at d403303, 19 Oct 2026; applied the same day):
  R-461-01 Absence of evidence is unknown, never customer. derive_population
    returns unknown (no_evidence) for a workspace with no classification and
    no marker; the "derived inclusion" state is gone. Fixture FX-S-DERIVED is
    replaced by FX-S-UNCLASSIFIED (conditional); the totals were recomputed
    independently (USD active actual 65,482 / 6; conditional 29,997 / 3).
    Regression: RR-G (a normal live payment with no verified business
    classification stays outside the subtotal, its value visible as
    conditional).
  R-461-02 The business is classified at the billing-workspace grain; the
    purchaser is independent and not read; a row label cannot include; a
    conflicting marker or label is unknown; a missing workspace is unknown.
    Regressions: RR-G (the three probe directions through the loader and the
    rule table), EX-4 (purchaser markers and platform roles do not decide).
  R-461-03 The producer reads the pinned API's Discount shape (source.coupon,
    2026-04-22.dahlia, stripe 15.1.0) and the legacy flat coupon; the resync
    retrieve requests discounts.source.coupon, items.data.discounts and
    customer.discount.source.coupon. Regressions: PR-4 (both shapes), PR-RS
    (resync through a client fake with the pinned retrieve signature; the
    declared expansions asserted; an unresolved reference stays unknown).
  R-461-04 No discount is inferred from an empty subscription-level list:
    the item scope and the customer scope must be observed too, every
    reference expanded, and applies_to.products checked against the price's
    product; quantity ≠ 1 and multiple items are unknown. Regressions: PR-3,
    PR-12 (unexpanded item discount → unknown; expanded → applied), PR-13
    (product restriction: inapplicable → 0, applicable → applied, product
    unknown → unknown), PR-14, PR-15 (customer scope), PR-16 (the contract
    reads the producer's unknown as unknown and the inapplicable coupon as
    full gross actual).
  R-461-05 Population, live mode and value are reported per row and each
    unknown fact is counted with its reason; the conditional value is kept
    per currency, bucket and basis (CONDITIONAL_LABEL). Regression: RR-X
    (the five-row cross product: 12,000 / 4,999 active, 5,000 past-due,
    reasons population 5 + livemode 1 + plan_missing 1).
  R-461-06 Both surfaces render every reported currency's active and
    past-due blocks with actual / estimated amounts and counts, and the
    conditional value the same way. Regressions: the KPI card (EUR-only
    past-due; mixed USD / EUR with estimates in both buckets and conditional
    EUR), the billing dashboard (EUR-only past-due; mixed).
  R-461-07 Reads are exhausted with async iteration (no to_list length cap)
    for subscriptions, workspaces (chunked $in) and plans; the billing
    overview uses the same loader. Regression: RR-B (100,001 rows yield
    100,001 and 999,909,999 cents; the capped call is absent from the
    contract and the overview).
  N-461-01 The producer records recurring_discount_end for a repeating
    coupon; the contract re-evaluates it at read time (a stored discount past
    its end no longer applies, without a new projection). Regressions: RR-N,
    PR-5, PR-RS.

Codex R-461-D corrections (delta REWORK at 77e2f1f, 19 Oct 2026; applied the same day):
  R-461-D01 The resync's expanded customer object was written into
    stripe_customer_id (and propagated to account_subscriptions), breaking the
    string-id lookup and the billing detail route. _ref_id normalises every
    expandable reference to its id string at the six
    persistence sites (checkout, created, updated in both branches, the two
    invoice mirrors; the payment-intent branch only looks a customer up); the
    expanded object stays transient as discount evidence.
    Regressions: PR-RS (the id persisted, no customer field leaks), PR-D01
    (string and expanded inputs; existing-row, bootstrap and created paths;
    real account synchronisation; string-id lookup; billing detail 200 after
    the resync).
  R-461-D02 A customer-level discount is inherited only by a subscription
    that carries no discount of its own (subscription-level or item-level);
    precedence is decided before applicability, so a subscription coupon
    restricted to another product yields net = full price, not the customer's
    coupon. Subscription-level and item-level discounts on the one item stack
    and stay unknown (stacked_scopes). Regressions: PR-17 (inheritance
    control; subscription overrides customer; the inapplicable-coupon case
    nets 10,000; customer scope not needed when a subscription discount
    exists), PR-8 corrected (subscription + customer is precedence, not
    stacking). The item case was narrowed under N-461-D2-01 (below).
  R-461-D03 Count labels state their grain: population coverage counts
    subscription rows classified through each row's billing workspace (not
    workspaces or customers); zero and unknown counts are shown under an
    "all currencies and rows without a currency" disclosure, not under the
    USD lines; the summary carries count_grain. Regressions: RR-C (two
    subscriptions on one workspace count twice; an EUR zero and an EUR
    unknown discount and a currency-less row are counted), both surfaces'
    grain-label cases (one workspace with several subscriptions, EUR-only
    zero, EUR-only unknown discount, missing currency).
  N-461-D01 The half-even counterexample corrected to 65,481; the build
    record's d403303 sections marked historical; the stale owner-and-
    workspace comment and the "each to its coupon" comment corrected;
    F-P01F-4 distinguishes removing an applied discount from deleting the
    coupon definition.

Codex delta-2 notes (APPROVED at 9c7a108, 19 Oct 2026; applied in the records
touch that records D-23):
  N-461-D2-01 An item-level discount does not establish that the customer's
    discount is ineffective; Stripe documents customer inheritance against
    the subscription-level discount only. With no subscription-level discount
    the customer scope must be observed; an item discount together with a
    customer discount is unknown (item_and_customer_unresolved); an item
    discount alone applies; an unobserved customer stays unknown. PR-17's
    item case replaced by that boundary with the three controls. No general
    stacking was implemented.
  N-461-D2-02 Six stripe_customer_id persistence sites, not seven (the
    payment-intent branch is a lookup); wording corrected here and in the
    build record.
  N-461-D2-03 The fixtures' population-coverage line reads "all 27
    subscription rows, classified through their billing workspaces".

Acceptance cases → tests:
  backend/tests/test_recurring_revenue_p01f.py (67 collected, 67 passed
    locally; EX-1 / EX-2 on local Mongo, skipped where Mongo is unreachable
    and failing in CI by conftest's rule): RR-1..RR-27 per-fixture verdict
    (disposition, basis, value, currency, reasons; population for the
    special rows); RR-T summary == independent totals and the superseded-rule
    numbers are not returned; per-row live / population facts; RR-G
    workspace-grain population (no evidence unknown; purchaser and row label
    never decide; conflicts; missing workspace; the three probe directions
    through the loader); RR-X independent uncertainties; RR-D the KPI route;
    RR-O the overview returns the same summary (deep equality incl. the
    conditional value); RR-S the projection's verdict; RR-R half-up per
    subscription then sum; RR-Z explicit zero; RR-U a failed subscriptions,
    plans or barns read is unavailable (null, named), the overview fails
    whole; RR-N expired stored discount; RR-B 100,001 rows exhausted; RR-L
    the legacy helper; PR-1..PR-16 the Stripe projection (no keys / every
    scope empty / unobserved scopes / both API shapes / repeating with end /
    once / unexpanded / stacked / other currency / legacy id / live mode and
    currency / item scope / product restriction / quantity and items /
    customer scope / the contract's reading / provider precedence PR-17);
    PR-H subscription.updated (webhook shape → unknown; observed →
    established; later unexpanded → null); PR-RS the resync path with the
    declared expansions and the customer persisted as its id; PR-D01 the
    expanded customer on every write path, account synchronisation, lookup
    and billing detail; RR-C count grain; EX-1 / EX-2 real-database
    exclusion; EX-3 refusal; EX-4 purchaser independence.
  backend/tests/test_admin_portal_observed_vs_zero_p01g.py: OZ-1's fixture
    row carries the contract's evidence and bills a classified workspace;
    OZ-3 fails the contract's find (not an aggregation) and still gets null,
    named; recurring_revenue null.
  backend/tests/test_six_month_billing_cycle.py: unchanged, passes (the
    legacy helper's four pinned answers).
  backend/tests/test_admin_billing_15e.py (live-only; never run in CI):
    test_overview_math_active_and_past_due_recurring replaces the committed-
    MRR case (renamed in live_test_allowlist.txt, live inventory unchanged);
    the catalog-fallback case asserts basis catalog_estimate and the
    estimated contribution; both bill a classified barn and sign in with a
    platform role; both passed against a local uvicorn on local Mongo
    (19 Oct, before and after the R-461 corrections). The rest of that file
    fails locally on the same gate for its barn-role user, as before this
    packet.
  Frontend (Jest, CI command): AdminKpiCards.recurring.test.jsx 7 passed;
    AdminKpiCards.unavailable.test.jsx 4 passed (unchanged);
    AdminBillingDashboard.recurring.test.jsx 5 passed.
  Live-API suites run locally against uvicorn on local Mongo (19 Oct):
    test_admin_portal_admin7a (shapes), test_subscriptions_15b (webhook
    handlers incl. the producer change), test_directive23_webhook_resolution,
    test_admin_portal_admin2 (incl. test_kpis_mrr_excludes_trialing): all
    passed.

Limitations recorded:
  F-P01F-1 The producer projects items[0].price.unit_amount as amount_cents
    (unchanged, pinned by earlier suites); a subscription with quantity > 1
    or several items is projected low, and its discount is now unknown rather
    than a false actual. The product sells one price per subscription today.
    Not fixed here; named for ADM-018 / a later packet.
  F-P01F-2 A webhook payload expands nothing and carries the customer as an
    id, so every row written from a webhook has an unobserved customer
    discount scope and is unknown until an operator resync (which requests
    the declared expansions) re-projects it; undiscounted subscriptions are
    established as 0 by that resync, discounted ones by the expanded coupon.
    Item-level discount references are expanded to Discount objects whose
    coupon is an id (one level short of the expansion depth), so a
    subscription with an item-level discount stays unknown until a later
    packet resolves coupons by id.
  F-P01F-3 Every subscription written before this packet lacks currency,
    discount and live-mode evidence and is therefore reported unknown in
    production until re-projected. No backfill is performed here.
  F-P01F-4 Discount validity is re-evaluated from the recorded end only. An
    applied discount that is removed or changed at Stripe without a
    subscription event (the subscription object changes, but no event
    reached the handler) is not seen until the next projection; deleting the
    coupon definition does not remove an already-applied discount and needs
    no re-projection (N-461-01 freshness boundary).
  The real-database harness cannot simulate an eligible customer (D-01c
    forbids the override); eligibility arithmetic is proven in-process.
  No staging capture in this packet: the surfaces' behaviour on real rows
    depends on the producer re-projecting them, which no staging action in
    this packet performs.
```

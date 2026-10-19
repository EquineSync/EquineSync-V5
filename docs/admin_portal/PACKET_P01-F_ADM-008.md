# Build packet P01-F: one recurring-revenue contract for both admin surfaces (ADM-008, decisions D-06 and D-01 / D-01c)

```text
Gate: APG-01 / review checklists RV-02, RV-B, RV-D, RV-H, RV-I, RV-04, RV-05, RV-07, RV-08
Task: ADM-008 Unify recurring revenue and plan-tier definitions
Owner: Claude Code builds; Codex reviews. Accountable: Founder.
Status: BUILT 19 Oct 2026 on a branch from main 1639dfb, second in the Founder's
  accepted build order (P01-E → P01-F → P01-D → P01-E2 → P01-H), under D-06
  (accepted with amendments 15 Oct 2026) and D-01 / D-01b / D-01c (accepted
  18 Oct 2026); implementation authority only. Awaiting Codex technical review;
  auto-merge off. Not Founder acceptance, not ADM-008 completion, not APG-01
  closure, not a staging or production action, not a backfill.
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
    (status → bucket; live-mode evidence; population; basis actual / zero /
    catalog_estimate / unknown with named reasons; half_up), derive_population
    (D-01c derived rule), summarise (per currency, per bucket, per basis;
    zero, unknown with reasons, exclusions by kind, population coverage,
    population-unknown value), headline_cents, compute_recurring_revenue
    (loads subscriptions, owners, workspaces and plans; any read failure
    propagates), CONTRACT_VERSION, PROVISIONAL_LABEL.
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
    recurring_discount_cents (+ recurring_discount_basis) from the Stripe
    subscription object at every subscription write (checkout completed,
    subscription created, subscription updated in both branches). A discount
    the object carries but does not expand is written as null (unknown), not
    left stale; an object with no discount keys writes nothing. The resync
    retrieve expands discounts so an operator resync resolves them.
  frontend/src/pages/admin/AdminKpiCards.jsx: the card is "Recurring revenue
    (active, actual, USD)" with a detail block: estimates, zero, unknown with
    reasons, past-due, other currencies, exclusions, population coverage and
    the provisional label; nothing when the read failed.
  frontend/src/pages/AdminBillingDashboard.jsx: tiles "Active recurring
    (USD, actual)" and "Past-due recurring (USD, actual)" with their
    disclosures and the label; each table row shows its basis ("unknown
    (reasons)", "(est.)", other currency).

Out of scope (named, not done):
  A production backfill of currency / discount / live-mode onto existing
    rows (SR-04 / SR-05; a separately authorised production write). Until a
    webhook event or an operator resync re-projects a row, it is reported as
    unknown. That is the policy's consequence, disclosed, not worked around.
  The population field, its history and the backfill (ADM-054, APG-06).
  Income-recipient counts and the income-to-workspace mapping (D-01; no
    surface in this packet publishes a unique-customer headline).
  Store-offer (introductory price) evidence for store rows: a store row has
    no discount information and is reported unknown (discount_unknown).
  The producer's gross amount: items[0].price.unit_amount, as before
    (quantity and additional items are not projected; recorded as
    limitation F-P01F-1 below).

Acceptance cases → tests:
  backend/tests/test_recurring_revenue_p01f.py (53 collected, 53 passed
    locally; the two EX real-database cases on local Mongo, skipped where
    Mongo is unreachable and failing in CI by conftest's rule):
    RR-1..RR-27 per-fixture verdict; RR-T summary == independent totals
    (USD active actual 75,481 / 7; estimated 9,166 / 2; EUR 8,999; zero 2;
    unknown 6 with one reason each; past-due 9,999 + 4,166 est.; exclusions;
    population 23 / 1 / 2 / 1; unknown-population value 9,999) and the three
    superseded-rule numbers are not returned; RR-D the KPI route; RR-O the
    overview returns the same summary (surfaces agree, deep equality); RR-S
    the projection's verdict; RR-R half-up per subscription then sum; RR-Z
    explicit zero never falls back; RR-U a failed subscriptions, plans or
    users read is unavailable (null, named), the overview fails whole; RR-L
    the legacy helper's pinned answers and that no surface reads it;
    PR-1..PR-11 the Stripe projection (no keys / empty / legacy null /
    forever percent / repeating amount-off until it ends / once / unexpanded
    / stacked / other currency / legacy id match / live mode and currency
    only when established); PR-H subscription.updated writes the fields and a
    later unexpanded discount nulls them; EX-1 provenance rows contribute 0
    and are excluded synthetic (23) after status (3) and sandbox (1); EX-2 a
    classified customer with provenance is unknown, its money visible outside
    every subtotal; EX-3 the harness refuses a non-test database; EX-4 owner
    markers exclude, a platform role alone is unknown (in-process).
  backend/tests/test_admin_portal_observed_vs_zero_p01g.py: OZ-1's fixture
    row carries the contract's evidence; OZ-3 fails the contract's find (not
    an aggregation) and still gets null, named; recurring_revenue null.
  backend/tests/test_six_month_billing_cycle.py: unchanged, passes (the
    legacy helper's four pinned answers).
  backend/tests/test_admin_billing_15e.py (live-only; never run in CI):
    test_overview_math_active_and_past_due_recurring replaces the committed-
    MRR case (renamed in live_test_allowlist.txt, live inventory unchanged);
    the catalog-fallback case asserts basis catalog_estimate and the
    estimated contribution; both signed in with a platform role (the
    surface's Audit X3 gate) and both passed against a local uvicorn on
    local Mongo (19 Oct). The rest of that file fails locally on the same
    gate for its barn-role user, as before this packet.
  Frontend (Jest, CI command): AdminKpiCards.recurring.test.jsx 4 passed;
    AdminKpiCards.unavailable.test.jsx 4 passed (unchanged);
    AdminBillingDashboard.recurring.test.jsx 3 passed.
  Live-API suites run locally against uvicorn on local Mongo (19 Oct):
    test_admin_portal_admin7a (shapes), test_subscriptions_15b (webhook
    handlers incl. the producer change), test_directive23_webhook_resolution,
    test_admin_portal_admin2 (incl. test_kpis_mrr_excludes_trialing): all
    passed.

Limitations recorded:
  F-P01F-1 The producer projects items[0].price.unit_amount as amount_cents
    (unchanged, pinned by earlier suites); a subscription with quantity > 1
    or several items is projected low. The product sells one price per
    subscription today. Not fixed here; named for ADM-018 / a later packet.
  F-P01F-2 Webhook payloads carry discount ids only (the account's API
    version lists `discounts` unexpanded), so a discounted subscription is
    unknown until an operator resync (which now expands discounts) or a
    change of the webhook projection to fetch the discount; undiscounted
    subscriptions are an explicit 0 from the webhook itself.
  F-P01F-3 Every subscription written before this packet lacks currency,
    discount and live-mode evidence and is therefore reported unknown in
    production until re-projected. No backfill is performed here.
  The real-database harness cannot simulate an eligible customer (D-01c
    forbids the override); eligibility arithmetic is proven in-process.
  No staging capture in this packet: the surfaces' behaviour on real rows
    depends on the producer re-projecting them, which no staging action in
    this packet performs.
```

# PR #461 delta review — REWORK

Reviewed head: **77e2f1f6617649103a7c231998589a30bce0665f**  
Previous reviewed head: d40330357a17d1bcd233f32ed75ba798b42133ca  
Base / main: 9d6f2972effd4c02c215e8f4c012ec774c60c539  
Date: 19 October 2026  
PR: [EquineSync-V5 #461](https://github.com/rianray2012-coder/EquineSync-V5/pull/461)

**REWORK: keep auto-merge off.** The original counterexamples are repaired. Three integration/disclosure defects remain at this head; they are listed below as R-461-D01 through D03. The existing decisions authorize these corrections; no new Founder policy decision is required.

Codex independently ran **127 backend tests and 14 frontend tests, all passing**, then reproduced the remaining defects outside those cases. The exact-head source, stored rework pack and revised fixture arithmetic were checked independently.

## Blocking findings

### R-461-D01 — [P1] Expanded customer data is persisted as the customer ID and crashes billing detail

Changed location: backend/routes/subscriptions_webhook_handlers.py, lines 638–647, especially the customer expansion at line 641. Affected persistence: lines 862 and 913; downstream propagation: core/subscription_records.py, line 42; failure: routes/admin_billing.py, lines 404–406.

The new retrieve expands customer.discount.source.coupon, making the subscription's customer field an object. The update and bootstrap paths still write obj.customer directly into stripe_customer_id. The new expanded shape therefore changes that stored field from a string to a dictionary.

The independent probe ran the real resync function through the pinned Stripe SDK with a local HTTP transport, followed by real account-subscription synchronization and the real billing detail handler body:

- subscriptions.stripe_customer_id became the synthetic Customer object, including its email and metadata.
- account_subscriptions.stripe_customer_id received the same object.
- Lookup by the original customer-ID string no longer found the subscription.
- Billing detail raised **TypeError: unhashable type: 'dict'** when adding the customer ID to the event-ID set.

This is a reproduced local integration failure caused by the new expansion, not a claim about production data. The regression test for resync currently checks discount amounts but does not assert the persisted customer-ID type or exercise detail afterwards.

**Required correction:** normalize expandable references to their ID strings at affected persistence boundaries. Keep the expanded object transient for discount evidence; do not persist its unrelated fields as an ID. Cover both string and expanded Customer inputs, existing-row and bootstrap/create paths, account synchronization, string-ID lookup and billing detail after resync. No live repair or backfill is requested.

Evidence: evidence/delta_producer_probe_primary.json → expanded_customer_persistence_regression.

### R-461-D02 — [P2] Customer discount is applied despite an overriding subscription discount

Location: backend/routes/subscriptions_webhook_handlers.py, lines 264–278; related regression expectation: backend/tests/test_recurring_revenue_p01f.py, lines 637–639.

The producer concatenates subscription, item and customer scopes before deciding which coupons apply. A subscription coupon restricted to another product is filtered out; a customer coupon can then become the sole applicable discount and be treated as actual.

The reproduced case has a single 10,000-cent subscription, a subscription coupon restricted to prod_other, and a separate 20% customer coupon. The producer returns coupon:forever:customer and **8,000 cents actual**. Stripe's documented customer-level inheritance applies when a subscription has no discounts. This subscription has an attached discount, even though it yields no deduction for this product, so the customer coupon is not an alternative fallback. [Stripe subscription discount rules](https://docs.stripe.com/billing/subscriptions/coupons#update-a-subscription)

**Required correction:** choose the effective scopes using provider precedence before evaluating product eligibility or discarding non-recurring/inapplicable coupons. Handle genuine item/subscription stacking separately; retain unknown for unsupported combinations. Add a subscription discount overriding a customer discount, an unrelated-product subscription coupon, and a no-subscription-discount customer-inheritance control. Correct the test that currently treats every subscription-plus-customer pair as stacked. The demonstrated case must not remain 8,000 cents actual; when precedence is fully established, its net is 10,000.

Evidence: evidence/delta_producer_probe_primary.json → customer_discount_is_not_a_fallback_for_an_inapplicable_subscription_coupon. The inputs are synthetic; no provider request or invoice was created.

### R-461-D03 — [P2] Count labels report the wrong entity and currency

Locations: frontend/src/pages/admin/AdminKpiCards.jsx, lines 76–79 and 98; frontend/src/pages/AdminBillingDashboard.jsx, lines 323–328 and 358.

The monetary buckets now render correctly, including non-USD past-due. However, the count labels attach stronger meanings than the counters have:

1. One billing workspace with two subscription rows produces population.included = 2. Both interfaces display **“Population coverage (billing workspaces): 2 classified customer.”** The summary increments once per subscription, not once per workspace. D-01 keeps these measures distinct.
2. An EUR-only row with unknown discount appears as **1 unknown** under the USD active KPI line and the USD billing tile. An EUR-only explicit-zero row similarly appears as **1 zero** under USD. Those counters aggregate all currencies, including missing-currency rows.

**Required correction:** use truthful grain labels. The narrow repair is to describe population as subscription-row coverage classified through the billing workspace, and move zero/unknown counts to an explicitly all-currency coverage disclosure. Alternatively, partition them by currency with a separate unknown-currency bucket. Unique-customer counting need not be added to this packet, and monetary totals need not change.

Regressions should cover one workspace with multiple subscriptions, EUR-only zero, EUR-only unknown discount and missing currency on both surfaces. Preserve the now-correct EUR past-due and conditional-value disclosures.

Evidence: evidence/delta_surfaces_probe_primary.json. This uses summaries from the real contract, exact KPI JSX rendered with ReactDOMServer, and exact billing disclosure helpers. It is source-level rendering, not a browser/staging observation.

## Original findings and advisory

| Earlier item | Delta disposition |
|---|---|
| R-461-01: missing classification included | Original defect resolved. Missing/unclassified workspace remains unknown; headline excludes it and conditional value remains visible. |
| R-461-02: purchaser/business conflation | Original defect resolved. No purchaser read; customer row/person cannot include an excluded business, and a Founder purchaser does not exclude a customer workspace. |
| R-461-03: current coupon shape/resync | Modern source.coupon parsing and request expansion are repaired. The expanded-object persistence regression is R-461-D01. |
| R-461-04: item/product applicability | Original unexpanded-item and unrelated-product cases are repaired. Effective-scope precedence still requires R-461-D02. |
| R-461-05: hidden independent unknowns | Resolved. The five-row cross-product retains population, live-mode and value reasons; conditional money stays separate by currency, bucket and basis. |
| R-461-06: omitted non-USD past-due | Original defect resolved on both surfaces. Count-label problems introduced/exposed by the new wording are R-461-D03. |
| R-461-07: silent read caps | Resolved. Independent cursors proved complete 100,000/100,001-subscription reads and complete 1,001-workspace/plan reads; billing delegates to the exhaustive loader. |
| N-461-01: known discount expiry | Resolved within the stated evidence boundary. A stored repeating discount stops applying after its recorded end without another projection. |

The revised fixture actual subtotal independently sums to **65,482 cents**. The original 9,999-cent unclassified contribution is no longer included. The original counterexamples are not being reopened.

The documented item-coupon expansion limitation remains a safe unknown: items.data.discounts expands the Discount but does not establish its nested coupon. This review does not require silently treating that unknown as zero or expanding the packet into arbitrary discount-stack support. The SDK receipt proves local request serialization, not Stripe server acceptance.

## Non-blocking record and comment corrections

**N-461-D01 — Reconcile historical descriptions on the next substantive correction.**

- APG-00_FIXTURES.md line 130: the half-even counterexample is **65,481**, not 65,480. Only HALF changes by one cent; the actual half-up total 65,482 is correct.
- Mark the build record's earlier “Change set” and test-count sections as historical at d403303; they still state 75,481 / 7, 53 cases and the former expansion.
- Update the stale owner-and-workspace comment in admin_billing.py and bound the producer's “each to its coupon” comment to the recorded item-expansion limit.
- F-P01F-4 should distinguish removing/changing an applied discount from deleting the Coupon definition. Coupon deletion alone does not remove an already-applied discount. [Stripe coupon deletion behavior](https://docs.stripe.com/billing/subscriptions/coupons#delete-coupons)

These notes do not create additional runtime blockers or justify a standalone records commit.

## Independent checks and evidence limits

| Codex check | Result |
|---|---|
| P01-F, P01-G, six-month, store source model and service-register guard suites | 127 passed, no failures or skips |
| KPI recurring/unavailable and billing recurring component suites | 3 suites, 14 tests passed |
| Contract probes | Original classification/uncertainty cases pass; complete 100,000 and 100,001 inventories; 1,001-workspace chunking and 1,001-plan reads |
| Producer probes | Modern-shape and expiry controls pass; D01 and D02 reproduced using local synthetic data |
| Surface probes | Original EUR past-due case passes; D03 count-label cases reproduced |
| Primary reruns | All three receipts structurally identical to independent subreview receipts |
| Stored earlier rework pack | 28/28 checksums; all 29 members identical to resident pack |
| P01-F build-record checksum | Verified |
| Records structure | 54 unique tasks, 27 columns, complete gate membership, CRLF preserved |
| Exact source and whitespace | All 46 delta paths match Git blobs; authored whitespace clean, review archives excluded |
| Timed GitHub snapshot | Requested head/base/main unchanged; auto-merge null; five reported checks successful, backend non-regression check in progress |

The local Mongo cases use the suite's isolated, marked test databases and cleanup. All new counterexample probes are in memory; the real SDK is connected to a custom local HTTP transport. No staging, production, customer repair, provider, backfill or role operation occurred. The billing detail reproduction calls the actual endpoint body locally; it is not a live HTTP incident.

Codex did not independently rerun the builder's 128 live-API cases, 103-test frontend batch or the seed-script failure. The report claims only the measured checks above. The backend CI check was still pending in the stored snapshot; a later green result would not resolve D01–D03.

## Return for review

Keep auto-merge off. Correct R-461-D01 through D03 and return the new full head SHA, base, dispositions and measured regression results. Preserve the resolved policy behavior and independent fixtures. No new Founder decision is needed.

This is not Founder acceptance of P01-F, ADM-008 completion, APG-01 closure, ADM-054 authorization, staging verification or production authorization.


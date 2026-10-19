# PR #461 producer delta review at 77e2f1f

Source: `/tmp/equinesync-pr461-77e2f1f/source`, exact head `77e2f1f6617649103a7c231998589a30bce0665f`.

## Dispositions

- **R-461-03 original modern-shape defect resolved:** `_coupon_of` accepts `source.coupon` and the legacy flat shape; the retrieve includes nested subscription/customer coupon expansion. A fully expanded modern 20% subscription coupon produces a 2,000-cent deduction on 10,000 cents. The actual installed SDK (15.1.0; default API 2026-04-22.dahlia) serialized all three declared expansions against a local HTTP transport.
- **R-461-04 original cases resolved, but scope precedence remains incorrect:** unexpanded item references now produce unknown, and a product-restricted subscription coupon is skipped for an unrelated product. The new customer-scope logic introduces the false-actual case below.
- **N-461-01 resolved within the stated evidence boundary:** `recurring_discount_end` is persisted and evaluated by the contract. The same stored row changes from 8,000 to 10,000 cents after its known end. Remote detachment without a new projection remains explicitly disclosed as a freshness limit.
- Item-level `source.coupon` stays unexpanded with `items.data.discounts`; this is now explicitly disclosed in packet lines 241–244 and produces unknown rather than invented actual value. It is not a new blocking finding. The source comment at producer lines 634–637 should be bounded to match that limit rather than claiming every scope resolves to its coupon.

## Blocking: expanded customer corrupts the stored ID and breaks subscription detail

**Priority P1.** New expansion at `backend/routes/subscriptions_webhook_handlers.py:641` makes `obj.customer` an object. The existing update path at line 913 (and bootstrap path at line 862) still writes that object verbatim to `stripe_customer_id`. The projection in `core/subscription_records.py:42` propagates it into `account_subscriptions`.

The offline probe calls the real `resync_subscription_from_stripe` with the actual Stripe SDK and a local HTTP transport. It uses the real account-subscription synchronization and the repository's in-memory database. The formerly string ID becomes a dict containing the synthetic customer's email and metadata in both collections. A lookup by the original string ID then misses. Calling the real billing subscription-detail route body raises `TypeError: unhashable type: 'dict'` at `backend/routes/admin_billing.py:406`, where the ID is added to the set of event object IDs.

**Correction:** normalize expandable references to their string IDs at every affected persistence boundary, while retaining the expanded object transiently for discount evidence. Test string and expanded objects through resync, existing-row and bootstrap/create paths, account synchronization, string-ID lookups and the billing detail endpoint. Prove unrelated customer fields never become the persisted ID. No live repair is authorized or needed for the regression test.

Evidence: `delta_producer_probe.json` → `expanded_customer_persistence_regression`. This is a local route-body exception, not a claimed live HTTP incident.

## Blocking: customer discount applies despite an overriding subscription discount

**Priority P2.** `backend/routes/subscriptions_webhook_handlers.py:264` concatenates subscription, item and customer discount scopes. After an unrelated-product subscription coupon is skipped at lines 274–278, a customer discount can become the sole applicable coupon and be asserted as actual.

The probe supplies one 10,000-cent subscription with a subscription coupon restricted to `prod_other` and a separate customer 20% coupon. The result is `coupon:forever:customer`, 2,000 cents off and **8,000 cents actual**. Stripe's subscription discount rules make customer-level discount inheritance conditional on the subscription having no discounts; this subscription has one, even though its product restriction means it produces no deduction on this price. The customer discount is not an additional fallback, so this evidence does not justify the 8,000-cent actual value. [Stripe subscription discount rules](https://docs.stripe.com/billing/subscriptions/coupons#update-a-subscription)

**Correction:** select effective scopes using provider precedence before evaluating eligibility or filtering out coupons. Preserve true item/subscription stacking as a separate case; use unknown for unsupported/ambiguous combinations. Add overriding-subscription/customer cases, including an unrelated-product subscription coupon and an eligible one; do not pin every subscription-plus-customer pair as stacked (current PR-8 does that).

Evidence: `delta_producer_probe.json` → `customer_discount_is_not_a_fallback_for_an_inapplicable_subscription_coupon`.

## Reproduction and limits

Run `/Users/rianray/EquineSync-V5/.venv/bin/python /tmp/equinesync-pr461-77e2f1f/review_pack/evidence/delta_producer_probe.py`.

The script only uses synthetic objects, local SDK transport, in-memory database operations and the exact source. The dunning side effect is replaced; account synchronization is not. No network/provider/database/staging/production request is sent. The Stripe-version and expansion receipt proves what the SDK sent to the local transport, not server acceptance. Root reviewer owns the focused suite results; no additional test count is asserted here.

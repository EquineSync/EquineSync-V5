# Independent producer review — PR #461 d403303

Scope: `backend/routes/subscriptions_webhook_handlers.py`, `backend/core/billing_provisioning.py`, their call paths and P01-F producer cases. Read-only source review plus offline probes; no Stripe, staging or production call.

## Blocking finding candidate 1 — resolve the pinned SDK's coupon shape

Location: `backend/routes/subscriptions_webhook_handlers.py:218-222` and `:571-575`.

The new projection only reads `discount.coupon`; the newly changed retrieve expands `discounts` only. The installed and pinned stripe-python 15.1.0 client defaults to API `2026-04-22.dahlia`; its `Discount` model has `source.coupon`, an expandable reference. The actual client/request serialization exercised through a local HTTP stub produces `expand[0]=discounts` with that API version, so a current expanded discount still has a coupon ID under `source`. Even if that nested coupon is fully expanded by a caller, the projector returns `unknown:coupon_unexpanded` because it reads the wrong key. Its old flat-coupon positive control correctly returns 2000 cents.

Thus the packet's F-P01F-2 promise that an operator resync resolves discounted subscriptions is false for the pinned real SDK. All producer tests use the old flat `coupon` shape. Update retrieval expansion and normalization for the API versions intentionally supported; test the actual SDK request plus realistic response and the handler/resync path, keeping genuinely unresolved data unknown. The `params=` Python call signature is valid; the defect is response shape/expansion, not invocation syntax.

Primary reference: [Stripe Discount object](https://docs.stripe.com/api/discounts/object). Local verification: stripe 15.1.0 `_discount.py`, `_api_version.py`, `StripeClient.__init__`, `SubscriptionService.retrieve`. Probe receipt: `producer_probe.json`, `real_sdk_local_transport` and `modern_coupon_even_when_fully_expanded`.

## Blocking finding candidate 2 — empty subscription discounts do not establish no applicable discounts

Location: `backend/routes/subscriptions_webhook_handlers.py:195-208` (and the applicability calculation `:234-257`).

The helper returns `recurring_discount_cents=0` solely when the subscription-level list is empty. Stripe also supports discounts on subscription items, and a customer discount can apply when no subscription discount is specified. A single-price, quantity-one object with `discounts=[]` and `items.data[0].discounts=['di_item_synthetic']` is therefore enough to reproduce the defect, without the documented quantity/additional-items limitation: this code reports the entire 10000-cent amount as `actual`, with no unknown reason, even though the item discount is visibly unresolved. The minimum safe repair is mark the net value unknown for any unresolved applicable discount source, or calculate it from adequate evidence; only claim zero after the relevant scopes are established.

A second deterministic applicability example: the recognized legacy expanded coupon shape with `applies_to.products=['prod_unrelated']`, while the sole price is on `prod_plan`, is subtracted as 20% even though no product matches. The resulting actual value is 8000 rather than 10000. Resolve product applicability or keep it unknown instead of applying every attached coupon indiscriminately.

Primary reference: [Stripe coupons guide](https://docs.stripe.com/billing/subscriptions/coupons), especially “Set eligible products,” “Stackable coupons and promotion codes,” and “Update a subscription.” These document product restrictions, item-level discounts, and inherited customer discounts. Probe receipt: `producer_probe.json`, `single_item_unexpanded_discount` and `inapplicable_product_coupon`.

## Temporal observation (root to adjudicate)

`end` is checked at projection time only (`:223-228`), and no start/end or validity evidence is persisted. A repeating coupon projected before its expiry leaves the same cents active in every later contract calculation unless another event/resync overwrites them. The offline probe demonstrates this. `_HANDLERS` does not handle any `customer.discount.*` event. It is not established by this review whether the actual configured Stripe event stream guarantees a `customer.subscription.updated` at expiry; therefore the narrow proven risk is stale discounted actual value if that corrective update is delayed, absent or not subscribed. Preserve/re-evaluate known validity or expire it to unknown if the contract claims current recurring values.

## Assessed, not reported as new defects

- `params={"expand": ...}` matches stripe-python 15.1.0's real service signature.
- `_safe_stripe_retrieve` calls `StripeObject.to_dict()`, which recurses by default in the installed SDK; nested object conversion is adequate.
- Quantity/additional-items gross behavior is pre-existing and explicitly recorded as F-P01F-1. The app's checkout currently sends one price with quantity one. No claim is made here that this PR newly introduced that path or that production has multi-item subscriptions.
- `CATALOG_CURRENCY='usd'` matches catalog price creation; no finding in that constant.
- No live provider state, deployed API behavior or database persistence was tested.

# Delta-2 producer precedence review

Head: `9c7a108ccfdf061668b7fa902d51ffb5c876c36c`. Compared with `77e2f1f`. Offline only; no provider request, invoice, database operation or source edit.

## R-461-D02 original counterexample: resolved

The code selects the subscription-level scope before filtering coupon applicability. A 10,000-cent subscription with an attached coupon restricted to another product and a separate 20% customer coupon now projects zero recurring discount and 10,000 cents actual. Controls show: no attached discount inherits the customer coupon; an applicable subscription coupon overrides it; a one-time subscription coupon does not cause fallback. The existing modern coupon shape, legacy coupon reader, unknown stacked subscription/item scopes, and read-time repeating-coupon expiry remain intact.

The dedicated probe contains nine receipts and assertions. `d2_discount_probe.py` ran successfully using the pinned local virtualenv, producing `d2_discount_probe.json`.

## Narrow semantic note: item/customer inheritance

Code lines 276-285 and the new PR-17 test at lines 674-677 additionally assert that an item-only discount suppresses the customer's discount. The packet repeats this at lines 195-204. That is broader than the corrected subscription-versus-customer rule.

Stripe's subscription-create documentation assigns customer inheritance to an empty/unspecified subscription-level `discounts` field. Its item and subscription object descriptions place item discounts before subscription discounts. The pinned SDK 15.1.0 comments match these descriptions. An item discount therefore should not be used as evidence that the inherited parent scope is absent. [Subscription creation](https://docs.stripe.com/api/subscriptions/create), [Subscription item](https://docs.stripe.com/api/subscription_items/object).

With a fully expanded 10% item coupon, empty subscription discounts and a 20% customer coupon, the local helper emits only the item deduction and reports 9,000 cents actual. The same happens with its supported legacy flat coupon representation. The safe scope for this packet is to keep that combined case unknown, rather than implement arbitrary stacking. No claim is made that a live invoice with those values was generated.

**Reachability limit:** the current modern resync's declared expansions leave the nested item coupon as an ID. That shape remains `unknown:item_coupon_unexpanded` in the probe. I did not establish a current provider response or configured webhook version yielding the fully expanded item shape. Thus I recommend this as a bounded non-blocking semantic/test correction, not a new live-path blocker, unless the parent review independently establishes that input as supported production behavior. Preserve the safe unknown limitation; do not widen the packet to arbitrary stacks.

## Original R-461-03/04 and N-461-01

Modern subscription `source.coupon` is still handled. Unexpanded item coupons remain unknown. Simultaneous subscription and item scopes remain unknown. Known repeating expiry still produces 8,000 cents before its end and 10,000 cents after, without another producer update. The delta does not change the retrieval expansion list or the read-time expiry function.

No additional blocking producer finding established within the demonstrated modern request/response shape.

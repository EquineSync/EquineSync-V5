# PR464 bounded discount correction review

**Disposition: PASS within the reviewed scope.** N-461-D2-01 is resolved by the producer correction and PR-17's revised boundary controls. No additional defect was established in this narrow delta. This is a helper/contract technical result, not provider-response, invoice, staging, deployment or Founder-acceptance evidence.

- Candidate: `8b340900acf3f64c087393edf41cb282207ceffd`.
- Supplied base: `5bccfb62364ec4c9e3d41bde605de7b0a491707a`.
- Source: `/tmp/equinesync-pr464-8b34090/source`.
- Producer SHA-256: `864c55508719acf4c7c8e7ff3fd52368912b03fc1fc358df8f97b8fd9b80bb54`.
- Reviewed runtime function: `backend/routes/subscriptions_webhook_handlers.py:203-356`, especially `278-296`.
- Reviewed authored test: `backend/tests/test_recurring_revenue_p01f.py:658-690`, especially the replacement controls at `674-685`.

## Result

At lines 287-290 the candidate selects a nonempty subscription-level scope before coupon applicability and continues to ignore customer evidence when that scope exists. It still makes subscription plus item scopes unknown. With an observed-empty subscription scope, lines 292-296 now require customer observation and make a nonempty item scope plus nonempty customer scope unknown. Only an observed-empty customer permits the item-only branch. The function never values the combined item/customer case or introduces stacking arithmetic.

PR-17 retains the original other-product subscription coupon control and the subscription-precedence controls. It replaces the prior item-overrides-customer assertion with the required nonempty-customer, empty-customer, and unobserved-customer controls. The unobserved-customer test asserts the basis; the independent probe additionally verifies null discount, null expiry, and downstream unknown valuation for that case.

| Independent control | Result |
| --- | --- |
| 10,000 gross; subscription coupon restricted to `prod_other`; separate customer 20% coupon | Zero discount; **10,000 actual**. Preserved in both coupon formats, both customer scope formats, and legacy singular subscription scope. |
| Subscription 10% plus customer 20% | 1,000 discount; **9,000 actual**, no customer stacking. |
| No subscription or item discount; customer 20% | 2,000 discount; **8,000 actual**. |
| No subscription discount; item 10% plus customer 20% | `unknown:item_and_customer_unresolved`; downstream `discount_unknown`, no monthly amount. |
| No subscription discount; item 10%; customer ID, missing discount key, or absent customer | `unknown:customer_discounts_unobserved`; downstream `discount_unknown`, no monthly amount. |
| No subscription discount; item 10%; observed-empty customer | 1,000 discount; **9,000 actual**. |
| Unexpanded effective item/customer/subscription reference | Unknown is preserved; a nonempty subscription reference still prevents customer fallback. |
| Subscription plus item scope | `unknown:stacked_scopes`. |
| Once/ended item coupon with observed-empty customer | Zero recurring discount; **10,000 actual**. |
| Item repeating coupon ending in 60 seconds | **9,000 actual** initially; **10,000 actual** after stored expiry is evaluated by the contract. |
| Ended subscription coupon plus customer coupon | No customer fallback; **10,000 actual**. |
| Ended item coupon plus nonempty customer scope | Combined case remains conservatively unknown, as required by the bounded correction. |

Both modern `source.coupon` and legacy flat `coupon` were used. Customer scopes were supplied both as modern lists and legacy singular fields. Every named case also checks that projection does not mutate its input.

## Reproduction and limits

Command (exit 0):

```sh
/Users/rianray/EquineSync-V5/.venv/bin/python -B /tmp/equinesync-pr464-8b34090/review_pack/evidence/discount_probe.py > /tmp/equinesync-pr464-8b34090/review_pack/evidence/discount_probe.json
```

**64 named controls passed.** A differential grid of **588 inputs** against the prior approved `9c7a108ccfdf061668b7fa902d51ffb5c876c36c` source found **60 changed outputs and zero unexpected changes**. Every changed output was confined to an observed-empty subscription scope with a nonempty item scope and either an unobserved customer or a nonempty customer scope. Source AST comparison found only `_recurring_money_fields` changed among functions in the runtime file and only PR-17 changed among functions in the test file.

The candidate's actual producer and recurring-revenue modules were imported. The prior helper and its three pure dependencies were loaded directly from its source AST, avoiding a second module import namespace. The review used synthetic in-memory objects, no database calls, and a Python audit hook that rejected network connect, DNS-resolution and datagram-send operations; zero such attempts occurred. Python bytecode writing was disabled. The probe and JSON receipt are the only execution artifacts created by this review, plus this report, all under `evidence/discount_*`.

The grid is a bounded scope/shape regression control, not exhaustive validation of malformed payloads or Stripe behavior. The separate primary review owns exact repository identity and the full 67-test plus targeted rerun. This review did not rerun that suite, call Stripe, observe an invoice, modify extracted source, or broaden the current resync's item-coupon expansion coverage. No general stacking support is claimed.

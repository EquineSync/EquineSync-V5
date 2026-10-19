# Official provider references checked in this review

Retrieved 16 October2026. These are documentation checks, not live-provider tests.

- [Stripe idempotent requests](https://docs.stripe.com/api/idempotent_requests): v1 compares request parameters for a reused key; cached failures are also replayed; keys may be pruned after at least24hours. This supports D03 and limits reliance on a key alone for indefinite recovery.
- [Stripe pagination](https://docs.stripe.com/api/pagination): list results have a bounded page size, cursor pagination and has_more. This supports D02's completeness distinction.
- [Refund object](https://docs.stripe.com/api/refunds?event_types-payment_intent.payment_failed=): a refund's existence does not imply succeeded; status also represents pending, requires_action, failed and canceled. This supports D02's status validation.

The exact installed SDK method inspection is separately captured in actions/stripe_sdk_shape.json. No API key or provider response from a live environment was retrieved.

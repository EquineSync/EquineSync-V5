# Provider contract reference

Read through the web tool on 16 October 2026. No provider API transaction was made.

- [Stripe Refund object](https://docs.stripe.com/api/refunds/object): status distinguishes pending, requires_action, succeeded, failed and canceled. Supports the direct-pending finding; the route reproductions use synthetic provider objects.
- [Stripe idempotent requests](https://docs.stripe.com/api/idempotent_requests): API v1 reuses the first executed response for a key, compares request parameters, and keys may be removed after at least 24 hours. Supports retaining a canonical operation binding; it is not proof of live behavior in this review.

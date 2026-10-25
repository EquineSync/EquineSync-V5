# Provider contract references

Read through the web tool on 16 October 2026; no provider API transaction.

- [Stripe Customer Balance Transaction object](https://docs.stripe.com/api/customer_balance_transactions/object): includes customer, amount and currency. Supports validating the binding of the requested monetary operation; no live currency behavior was tested.
- [Stripe Refund object](https://docs.stripe.com/api/refunds/object): status distinguishes pending, requires_action, succeeded, failed and canceled. Supports the outcome distinctions implemented in this correction.

> V5 operating reference, re-verified against the V5 source on 8 Sep 2026. The V4 archive remains the record of the original phase evidence; this file carries only what the current proofs and contract tests read.

# Phase 15R: billing entitlements refactor

## Shape

- `core/billing_provisioning.py` owns the plan catalog (`PLAN_CATALOG`), the live price-id
  map, and production validation: a production boot with a provisioned tier that has no
  Price ids aborts. Price ids come from `STRIPE_PRICE_<TIER>_MONTHLY` / `_ANNUAL`.
- `core/subscription_records.py` keeps provider-neutral `account_subscriptions` and
  `account_usage_limits` rows so app limits resolve without Stripe-specific fields in product
  code.
- `core/entitlements.py` maps a plan code to entitlement flags; `ENTITLEMENT_ACTIVE_STATUSES`
  is `active`, `trialing`, `past_due`.
- Manual and free tiers (`free`, `service_provider_free`) are written by
  `POST /subscriptions/checkout` without a Stripe round-trip and without a
  `stripe_subscription_id`; the unique index on that field is partial (strings only).

## Secrets

No Stripe secret or restricted key is committed anywhere in this refactor. Keys are
environment-only (`STRIPE_API_KEY`, webhook secrets); see
`docs/PHASE_15A_ENV_PLACEHOLDERS.md`.

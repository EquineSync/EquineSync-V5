# Service Provider Premium: production readiness

Date: 2026-09-08

Status: `NOT_PRODUCTION_READY` — the plan exists in the V5 catalog and is wired through signup, landing, checkout eligibility, and entitlement mapping, but it has no live Stripe product or price, and a V5 production boot aborts without one. Tracked in the Flight Plan under G1 and in `docs/V5_PRODUCTION_CUTOVER_PLAN.md` §4.2.

## Three things that are easy to confuse

"Provider subscriptions" means three separate mechanisms in this codebase. They share no code path and are configured, tested, and enabled independently.

| Layer | What it is | Where | Who pays whom |
| --- | --- | --- | --- |
| **Provider subscription plans** | What a provider pays EquineSync to use the product: Service Provider Free ($0) and Service Provider Premium ($15/month, $180/year). | `core/billing_provisioning.py` (`PLAN_CATALOG`), `routes/subscriptions.py` (checkout eligibility), `routes/auth.py` (signup tiers), `frontend/src/pages/{Signup,Landing}.jsx` | Provider → EquineSync |
| **Provider access / workspace** | What a provider can see and do: only horses covered by an active `horse_provider_assignments` grant, never barn-wide. | `core/provider_access.py`, `routes/service_provider_center.py` | Nobody; access control |
| **Provider payments and fee tiers** | What a provider collects from owners through Stripe Connect, and EquineSync's marketplace fee on it (Free/PAYG 2.0%, Standard 1.5%, Pro 1.0%, Enterprise 0.50–0.75%, $40 cap). | `core/provider_payments.py`, `routes/service_provider_payments.py`, `routes/admin_billing_actions.py` (fee-tier assignment) | Owner → Provider, with EquineSync's fee |

The 8 Sep founder decision keeps these apart: payment fee tiers stay admin-assigned; a Premium subscription never automatically grants a fee tier; whether Premium should later map to `standard` (never to `pro` without a higher-priced plan) is a future decision.

## What is true today (verified from source, 8 Sep 2026)

- **Catalog.** Both tiers are in `PLAN_CATALOG`. Free: `stripe_provisioned: false`, manual access. Premium: `stripe_provisioned: true`, 1500 / 18000 cents.
- **No live Stripe objects for Premium.** `LIVE_STRIPE_PRODUCT_IDS` and `LIVE_STRIPE_PRICE_IDS` deliberately exclude both provider tiers, and `test_phase15r_stripe_catalog.py` pins that exclusion. Premium therefore depends entirely on `STRIPE_PRICE_SERVICE_PROVIDER_PREMIUM_MONTHLY` / `_ANNUAL` being set.
- **Production boot.** `ensure_stripe_catalog` → `_validate_prod_catalog` raises `RuntimeError` for any provisioned tier without both price IDs, and `core/lifespan.py` re-raises in production. `test_service_provider_premium_readiness.py` proves both directions: blocked without the Premium IDs, passing with them, and blocked again when a configured ID is not a real Stripe Price.
- **Signup.** A `service_provider` signup defaults to the Free tier, is unpaid, and lands in `pending_review` like trainers and barn owners. Premium is accepted as a signup tier and treated as a modern Stripe plan (`pending_payment` until Checkout completes).
- **Checkout eligibility.** `SELF_SERVICE_ROLE_TIERS["service_provider_premium"]` = service_provider, veterinarian, farrier, admin, barn_manager. Other roles fall through to the `barn:manage` capability check and are refused.
- **Entitlement flags.** The catalog marks Premium-only flags (`client_notes`, `document_uploads`, `premium_provider_features`, `advanced_reporting`, `messaging`). **No route enforces any of them today.** Provider visit notes are open to every provider role regardless of plan; provider documents and messaging are not built (still deferred to RF14 / RF13). Until a Premium-gated feature exists, Premium grants nothing beyond Free in code. This is pinned by a test so that enforcement, when it lands, changes the test deliberately.
- **Access.** Provider access is governed only by grants. A Premium subscription does not widen it; a Free provider with a grant sees the horse; a Premium provider without one does not. Pinned by test.
- **Provider center label.** The operating-center response no longer lists provider invoices as "deferred to RF12"; it reports them under `available` with the Connect routes.

## Remaining work, per the founder's 8 Sep outline

| # | Item | Owner | Status |
| --- | --- | --- | --- |
| 1 | Confirm what Premium grants beyond Free (today: nothing enforced; the five catalog flags are the candidates) | Founder | open |
| 1 | Confirm Premium is available to service_provider, veterinarian, farrier, admin, barn_manager, and whether trainers belong on that list (they are not today) | Founder | open |
| 2 | Create the live Stripe product and prices ($15/month, $180/year); set the two `STRIPE_PRICE_SERVICE_PROVIDER_PREMIUM_*` variables on production and the rehearsal environment | Founder | open |
| 2 | Webhook coverage for checkout, subscription updates, cancellation, dunning, portal changes | Engineering | already handled by the subscriptions webhook (see cutover plan §4.2 for the exact event list) |
| 3 | Production catalog validation with Premium IDs present / absent | Engineering | done: `test_service_provider_premium_readiness.py` |
| 3 | Add Premium to the cutover checklist as a blocker | Engineering | done: cutover plan §4.2 |
| 4 | Landing copy, signup default, `pending_review`, checkout visibility, Customer Portal | Engineering / Founder UAT | copy and signup pinned by existing 15G tests and this file; portal access follows the subscription like every other plan; UAT on Gate D still to run |
| 5 | Entitlement enforcement for Premium-only features | Engineering, after #1 is decided | not started (nothing to enforce yet) |
| 5 | Provider access still depends on grants, not subscription | Engineering | done, pinned |
| 6 | No automatic fee-tier grant; keep tiers admin-assigned | Engineering | done (PR #40 design; no plan-to-tier code exists) |
| 7 | Tests listed in the outline | Engineering | done in this file's companion test, except entitlement enforcement (blocked on #1) |
| 8 | Stale provider-center label | Engineering | done |
| 8 | Readiness docs separating the three layers | Engineering | this document |
| 9 | Gate D / staging verification with test objects → production IDs → production-shaped rehearsal → cutover | Founder + Engineering | sequenced in the cutover plan |

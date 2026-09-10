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
- **Entitlement flags and enforcement.** The founder decided on 8 Sep (expanded launch scope, item 1) that Premium is a real provider business tier covering visit notes, client notes, advanced reporting, premium workspace features, provider document uploads, and provider messaging, with the constraint that any capability without route-level enforcement, UI gating, audit coverage, and QA evidence stays disabled until verified. `core/provider_entitlements.py` implements that constraint structurally: only capabilities in `VERIFIED_CAPABILITIES` are ever granted; every other Premium-only flag is reported as `disabled_pending_verification` for every plan, Premium included. **Verified today: `client_notes`** (provider visit notes): route gate on `POST /service-provider/visit-notes` (403 `premium_required`), UI gate in the provider dashboard (plan pill and a locked-state notice), audit entries for both the denial and the creation, and tests in `test_service_provider_premium_entitlements.py`. **And `advanced_reporting`** (provider reports, `core/provider_reports.py`): route gate on `POST /service-provider/reports/{family}/export` (403 `premium_required`), the family list at `GET /service-provider/reports` readable by any provider so the UI can show the locked state, a Provider Reports card on the dashboard with locked and not-yet-available states, `report_export.generated` audit with family, format, and row count (never rows), and tests in `test_service_provider_advanced_reporting.py`. The four families (invoices, visit notes, care records, horses and grants) are scoped to the provider's own invoices, own notes, and granted horses through the same grant filters as the operating center, as native Excel, PDF, or manifest through `core/report_exports.py`. **Built, not yet verified: `document_uploads`** (`core/provider_documents.py`, `routes/provider_documents.py`): upload intents and confirmation on granted horses through the storage provider's presigned PUT, short-lived signed reads (no durable public link, the storage key never leaves the server), provider-own listing and archive, and a facility per-horse view under `health:read` with providers excluded from the barn-wide route; every route audited; access controls pinned by `test_service_provider_document_uploads.py`. The capability stays outside `VERIFIED_CAPABILITIES` (403 `premium_required` for every plan, and the dashboard card says not yet available) until the storage half is proved on Gate D: one real upload intent, PUT to R2, confirm, signed read from a provider account, and the same document listed and read from a facility account, with the audit entries. Recording that proof and adding `document_uploads` to `VERIFIED_CAPABILITIES` is the founder's activation. Premium workspace features and messaging are not built, so they remain disabled. Premium is resolved from the `subscriptions` row the Stripe webhook writes (`owner_user_id` = the provider, status active / trialing / past_due), falling back to the user row's plan and status; a `pending_payment` signup is not Premium.
- **Access.** Provider access is governed only by grants. A Premium subscription does not widen it; a Free provider with a grant sees the horse; a Premium provider without one does not. Pinned by test.
- **Provider center label.** The operating-center response no longer lists provider invoices as "deferred to RF12"; it reports them under `available` with the Connect routes.

## Remaining work, per the founder's 8 Sep outline

| # | Item | Owner | Status |
| --- | --- | --- | --- |
| 1 | Confirm what Premium grants beyond Free | Founder | decided 8 Sep: visit notes, client notes, advanced reporting, premium workspace features, document uploads (where storage and access controls are verified), messaging (where permissions, notification rules, and safeguarding boundaries are verified); each enforced only once verified |
| 1 | Confirm Premium buyers | Founder | decided 8 Sep: service_provider, veterinarian, farrier, admin, barn_manager. Trainers never buy Premium; a trainer upgrade is a trainer-specific plan |
| 2 | Create the live Stripe product and prices ($15/month, $180/year); set the two `STRIPE_PRICE_SERVICE_PROVIDER_PREMIUM_*` variables on production and the rehearsal environment | Founder | open |
| 2 | Webhook coverage for checkout, subscription updates, cancellation, dunning, portal changes | Engineering | already handled by the subscriptions webhook (see cutover plan §4.2 for the exact event list) |
| 3 | Production catalog validation with Premium IDs present / absent | Engineering | done: `test_service_provider_premium_readiness.py` |
| 3 | Add Premium to the cutover checklist as a blocker | Engineering | done: cutover plan §4.2 |
| 4 | Landing copy, signup default, `pending_review`, checkout visibility, Customer Portal | Engineering / Founder UAT | copy and signup pinned by existing 15G tests and this file; portal access follows the subscription like every other plan; UAT on Gate D still to run |
| 5 | Entitlement enforcement for Premium-only features | Engineering | `client_notes` and `advanced_reporting` verified and enforced (route, UI, audit, tests); `document_uploads` built and gated, disabled until the Gate D storage proof; workspace features and messaging disabled until each is built and verified |
| 5 | Provider access still depends on grants, not subscription | Engineering | done, pinned |
| 6 | No automatic fee-tier grant; keep tiers admin-assigned | Engineering | done (PR #40 design; no plan-to-tier code exists) |
| 7 | Tests listed in the outline | Engineering | done in this file's companion test, except entitlement enforcement (blocked on #1) |
| 8 | Stale provider-center label | Engineering | done |
| 8 | Readiness docs separating the three layers | Engineering | this document |
| 9 | Gate D / staging verification with test objects → production IDs → production-shaped rehearsal → cutover | Founder + Engineering | sequenced in the cutover plan |

# V5 production cutover plan

Date: 2026-09-08

Status: `CUTOVER_COMPLETE_2026-09-18` (production API on V5 `52372f7` since 18 Sep 07:44Z and all three hostnames on `equine-sync-v5` since 08:4xZ; record `docs/CUTOVER_DAY_RECORD_2026-09-18.md`; was `CUTOVER_SCHEDULED_2026-09-17`, FD-2026-09-17-02, signed 17 Sep 2026; was `REHEARSAL_PASSED_2026-09-17`, before that `PLANNED_NOT_STARTED`; the section 3 rehearsal passed on 17 Sep 2026 against a restored copy of production data, record in `docs/STAGING_REHEARSAL_RECORD_2026-09-17.md`, decision FD-2026-09-17-01; the production re-point in section 5 has not started) — founder decision of 8 Sep 2026: proceed with the promotion PR plus a staging rehearsal first; the production re-point happens only after the rehearsal passes and the items in section 5 are done.

Every fact below marked *verified* was read from the repository or the Render API on 8 Sep 2026. Items marked *to confirm* were not checked and must be before the cutover day.

## 1. Where things stand

| Item | State | Source |
| --- | --- | --- |
| Production API service | Render `equine-sync-api` (`srv-d8uc4eraml3c73dd2mng`), region oregon, plan starter, `rootDir=backend`, build `pip install -r requirements.txt`, start `uvicorn server:app --host 0.0.0.0 --port $PORT`, **repo `rianray2012-coder/EquineSync-V4`, branch `release/production`**, autoDeploy on `checksPass`, no health-check path. | verified (Render API) |
| Staging API service | Render `equine-sync-financial-assurance-staging` (`srv-d9ls2fe417fc73dgpri0`), region virginia, repo `EquineSync-V5`, autoDeploy off, health-check path `/api/health/live`. **Branch:** `main` as first recorded; the rehearsal's F4 step (17 Sep) moved it to `release/production` (live deploy `dep-dam2gogae00c73cs0mh0` at f6511be) and it stayed there until 19 Sep, when Directive 14 returns it to `main` for the staging proofs (Directive 13). Staging is the `main` line's proving ground; production tracks `release/production`. | verified (Render connector, 19 Sep) |
| Gate D app-development service | `equinesync-api-app-development` (`srv-dac5ttp5efls73flnsgg`), V5 `main`, deployed by `.github/workflows/deploy.yml` on every push to `main`; readiness gate green on current `main` since PR #42. | verified |
| V5 `release/production` branch | Exists at `e5d3d2a` (1 Sep 2026, merge of PR #5). 47 commits behind `main`, 1 merge commit ahead. Nothing has been promoted since. | verified (`git`) |
| Deploy workflow, production job | Manual `workflow_dispatch` with `target=production`, refuses any ref other than `refs/heads/release/production`, needs GitHub environment `production` with secret `PRODUCTION_RENDER_SERVICE_ID`, secret `RENDER_API_KEY`, and variable `PRODUCTION_HEALTH_URL`. | verified (`deploy.yml`) |
| Production frontend | **Answered 17 Sep 2026.** Vercel team `equine-sync` (id `team_xdaFjbJfYEb41JRP8FwT1akX`, Pro since 17 Sep 2026). Project `equine-sync-v4` (`prj_qNmEiAxdYJ5KljPPy4Q08A6ZQMR5`) builds from `rianray2012-coder/EquineSync-V4` and holds all three domains as Production with no redirects: `equine-sync.com`, `www.equine-sync.com`, `app.equine-sync.com`; last production deploy 31 Aug from V4 PR #191. Production has therefore never built from V5. A new project **`equine-sync-v5`** was created 17 Sep from `rianray2012-coder/EquineSync-V5`, root `frontend`, Create React App preset, Node 20, production branch `release/production`, `REACT_APP_BACKEND_URL=https://api.equine-sync.com` for Production and the staging API for Preview builds of `main`; see 4.7. | The V4 project stays untouched as the rollback target until cutover-day step 5 moves the domains. |
| Production database | Atlas project "Equine Sync", cluster `ESProduction`, database `equinesync_production` (the 8 Sep `barn_id` audit ran against it). | verified (audit run) |

Nothing built in V5 since 1 Sep runs in production. Production is V4 code.

## 2. Sequence

1. **Promotion PR** — open `main` → `release/production` in this repository, merge with a merge commit (no history rewrite). This makes `release/production` the exact code the rehearsal will run. It deploys nowhere by itself: the production Render service still watches the V4 repository.
2. **Staging rehearsal** — section 3. Must pass before anything in section 5 starts.
3. **Production prerequisites** — section 4. Founder-side configuration work; can run in parallel with the rehearsal.
4. **Cutover day** — section 5. *Revised 20 Sep 2026 by FD-2026-09-20-26:* cutover no longer opens the pilot. The closed production pilot opens only when G1 to G7 are closed or explicitly deferred in writing, including the B1 to B7 live activations after the 2 October freeze; hard launch follows the pilot and its close-of-pilot review. FD-2026-09-11-01's pilot-after-cutover rule is superseded; cutover itself completed 18 Sep (FD-2026-09-18-01).
5. **Close-of-pilot review and hard launch** — the founder reviews usage, defects, and support load; findings are fixed; the hard launch is the public store release and open sign-up. The RF18 and RF19 rows are accepted, failed, deferred, or rerun at that review.
6. **Rollback** — section 6, read before cutover day, not during it.

## 3. Staging rehearsal (production-shaped boot)

Purpose: prove that the V5 code boots and validates the way production will, against data shaped like production, before the production service is touched. The staging service is the right place: it already builds this repository.

Rehearsal configuration on the staging service:

| Variable | Rehearsal value | Why |
| --- | --- | --- |
| `APP_ENV` | `production` | Turns on every fail-fast path: `core/config.py` (`JWT_SECRET` strength, `CORS_ORIGINS` set and not wildcard), `core/billing_provisioning.py` (`STRIPE_API_KEY` required, every Stripe-provisioned tier must resolve monthly and annual Price IDs, each retrieved from Stripe), and the billing-dedup index block that raises instead of logging. |
| `STRIPE_API_KEY` | a **test-mode** key | `_validate_prod_catalog` retrieves each configured Price with this key and checks its amount, currency, interval, and active flag against `PLAN_CATALOG`, so test-mode price IDs at the catalog's exact amounts must be supplied for every provisioned tier (below). Do not use the live key on staging. |
| `STRIPE_PRICE_<TIER>_MONTHLY` / `_SIX_MONTH` / `_ANNUAL` | test-mode Price IDs for: `individual_owner`, `private_owner_plus`, `starter_barn`, `advanced_barn`, `elite_barn`, `trainer_no_lesson`, `trainer_lesson_15`, `trainer_lesson_50`, **`service_provider_premium`**; plus **`STRIPE_PRICE_ADVANCED_BARN_SIX_MONTH`** and **`STRIPE_PRICE_TRAINER_LESSON_50_SIX_MONTH`** | The env vars override the live map in `LIVE_STRIPE_PRICE_IDS`. Premium has no live map entry at all (a test pins that), so it needs the env vars in every production-shaped environment. Since 14 September 2026 (FD-2026-09-14-01) the two six-month Prices are required the same way until their IDs are recorded in the live map: the catalog prices a six-month period on those two tiers and the boot check validates each as `$749.99` / `$899.99`, interval month, interval count 6. |
| `MONGO_URL` / `DB_NAME` | a **restored copy** of `equinesync_production` in the Financial Assurance Atlas project | The first V5 boot creates unique indexes on Stripe-keyed collections and the recurring-invoice dedup index, and runs the `barn_id` backfill. Unique-index creation fails on existing duplicate data, and in production that failure aborts startup. Only a real copy of the data proves this. Never point staging at the production cluster itself. |
| `JWT_SECRET` | a strong random value | Weak or placeholder values fail production config validation. |
| `CORS_ORIGINS` | the staging frontend origin | Must be set and not `*`. |
| `STRIPE_LIVE_*_ENABLED` | unset (all default off) | These are the founder-readiness kill switches; the rehearsal is about boot, not money movement. |
| `DISABLE_*` loop flags | unset | Production runs the background loops; the rehearsal should too. `DISABLE_OWNER_DIGEST` set would only exercise the skipped-block path (#42). |

Rehearsal pass criteria:

- Render deploy reaches `live`.
- `/api/health/ready` returns 200 with `database: connected`, `indexes_ensured: true`, `index_blocks_failed: []`.
- Boot log line reads `startup complete: env=production db_ok=True indexes_ensured=True index_blocks_failed=none` and `Stripe catalog validated against env Price IDs (production).`
- The `barn_id` audit script (`scripts/barn_id_null_vs_missing_audit.js`) run against the restored copy after boot shows `users` explicit-null count unchanged (the standalone owner marker survives, per #41) and `audit_log` missing count 0.
- A login with a UAT account works and `/auth/me` returns the expected `dunning_status` and `facility_status` fields.

If unique-index creation fails on the copy, the duplicates in the production data must be resolved (a documented, founder-approved data fix) before cutover. That is a real possibility and the main reason the rehearsal exists.

### Launch migrations on the restored copy (FD-2026-09-09-02)

With the rehearsal service booted against the restored copy of production data, size and apply the launch migrations there first: `python scripts/launch_migrations.py --json launch-migrations-dry-run.json`, review every unresolved row (a horse name that matches nothing, a staff name that matches two people) and fix the source data or accept that the row stays in its legacy collection, then `--apply` and re-run the dry run until it reports zero pending rows. The production sizing comes from the read-only `scripts/launch_migration_sizing_audit.js` (founder-run, like the `barn_id` audit). Details in `docs/LAUNCH_MIGRATIONS.md`.


## 4. Production prerequisites (founder-side)

### 4.1 GitHub

- Environment `production` with secret `PRODUCTION_RENDER_SERVICE_ID` = `srv-d8uc4eraml3c73dd2mng`, secret `RENDER_API_KEY` (the same key already used by the Gate D environment), and variable `PRODUCTION_HEALTH_URL` = `https://equine-sync-api.onrender.com/api/health/ready`.
- Optional but recommended: a required reviewer on the `production` environment so a dispatch waits for a second person.

### 4.2 Stripe (live mode)

- **Enable Stripe Connect on the live account first (founder prerequisite, found 17 Sep 2026).** The live account (`acct_1Thn92JLyFSImf6Y`) has never been set up as a Connect platform: the Connect page shows the "Get started" onboarding, no platform profile exists, and Stripe therefore silently creates *platform* endpoints even when asked for connected-account ones. Every money surface built under G1 that pays someone other than EquineSync (provider invoices, trainer packages, barn-collected owner invoices) creates an **Express** connected account and pays it by **destination charge with an application fee**; none of that can run, in live or in the sandbox, until Connect is enabled. It is a form, not a build: Connect → Get started → platform profile (business model: software platform that lets equine service providers, trainers and facilities collect payment from horse owners; account type: Express; charge type: destination charges; EquineSync collects an application fee per payment; US only at launch) → accept the Connect platform terms. Do the same in the **Equine Sync sandbox** so test-mode proofs can exercise it. Until then the onboarding routes answer 503 with a disclosure-safe message (fail closed), and the three connected-account webhook endpoints below cannot be created. This is a hard-launch prerequisite under FD-OPS-026/027 and FD-2026-09-11-01; whether it is also a pilot prerequisite depends on whether a cohort provider invoices during the pilot.

- Confirm every Product/Price in `LIVE_STRIPE_PRICE_IDS` still exists and is active in the live account (the map was reconciled against the founder's exported catalog PDF in Phase 15R-H).
- Done 14 Sep (confirmed 16 Sep): the two live six-month Prices exist (`price_1UFWyeJLyFSImf6Yk6ikQtNB`, `price_1UFWykJLyFSImf6YcY3Yo611`, lookup keys `advanced_barn_six_month` / `trainer_lessons_50_six_month`) and the production variables are set. A live Elite Barn six-month Price (`price_1UFgcbJLyFSImf6YSMtoolLL`, $1,499.99) also exists but the catalog sells Elite Barn six-month nowhere (FD-2026-09-14-01 (b)); the boot ignores it, and it should be archived unless the founder adds the term to the catalog. Original instruction: create the two live **six-month** Prices on the existing Advanced Barn and Trainer + Lesson Program 50 Products (`interval=month`, `interval_count=6`, `$749.99` and `$899.99`; suggested lookup keys `advanced_barn_six_month_74999` and `trainer_lesson_50_six_month_89999`) and set `STRIPE_PRICE_ADVANCED_BARN_SIX_MONTH` / `STRIPE_PRICE_TRAINER_LESSON_50_SIX_MONTH` on the production service; the boot check refuses any other amount or interval (FD-2026-09-14-01).
- Done 14 Sep (confirmed 16 Sep): the live Product is `prod_UqVfaMDxRuclS6` (named "EquineSync Service Provider"; the name is not checked by the boot, only each Price's amount, currency, interval and active flag) with `price_1UFgdPJLyFSImf6Y6DcBBO79` ($15/month) and `price_1UFgdTJLyFSImf6Y0O3RpHaD` ($179.99/year), and the production variables are set. Three legacy Prices on the same Product stay active for now by founder direction ($180 annual `price_1UEuOkJLyFSImf6Yc7sGH9QR`, $150 annual, an older $15 monthly); nothing references them, and archiving them before public launch removes the chance of a wrong pick. Original instruction: create the live **Service Provider Premium** product with a `$15/month` and `$179.99/year` price; set `STRIPE_PRICE_SERVICE_PROVIDER_PREMIUM_MONTHLY` and `_ANNUAL` on the production service. Without them the V5 production boot aborts (`_validate_prod_catalog`), and since 12 September 2026 it also aborts when a configured Price's amount, currency, interval, or active flag disagrees with `PLAN_CATALOG` (D-07 of the store-billing rework note). The annual Price must be exactly `$179.99/year` (FD-2026-09-14-01, D-13: `$180.00` is not an Apple price point, so web and store both charge `$179.99`), not the `$150` "two months free" Price found live on 12 September nor the `$180` Price created under D-06 (b) on 13 September (`service_provider_premium_annual_180`); both are archived once the `$179.99` Price exists and `STRIPE_PRICE_SERVICE_PROVIDER_PREMIUM_ANNUAL` points at it. Store and web prices are equal (FD-2026-09-11-03).
- Create the live webhook endpoints pointing at the production API and store each signing secret. **Corrected 16 Sep 2026:** the three Connect routers each need **two** endpoints, because Stripe delivers `account.updated` for Express connected accounts only to an endpoint registered to *listen on connected accounts*, while `checkout.session.completed` for the destination charge arrives on a *platform* endpoint, and each endpoint signs with its own secret. The router verifies against either (`STRIPE_<X>_WEBHOOK_SECRET` for the platform endpoint, `STRIPE_<X>_CONNECT_WEBHOOK_SECRET` for the connected-account endpoint). **API generation (question 13, 17 Sep 2026):** the code uses the **V1 Accounts API** throughout (`client.v1.accounts.create` with `type: express`, `client.v1.account_links.create`, stripe-python 15.1) and the handlers read the V1 `account.updated` **snapshot** payload (`charges_enabled`, `payouts_enabled`, `requirements.currently_due` and friends). So the connected-account endpoints subscribe to `account.updated` with the **Snapshot** payload style, never the V2 thin events (`v2.core.account[...]`). Stripe's Connect setup guide scaffolds the V2 Accounts API; dismiss it, and if the Dashboard ever offers a choice between Accounts v2 and classic account types, pick classic Express. Accounts created by this code emit V1 events, so nothing here mixes the two. Without the connected-account endpoint a provider's Connect status never leaves `not_started` and KYC step-up never fires.

| Endpoint path | Secret env var | Router |
| --- | --- | --- |
| `/api/webhook/stripe-subscriptions` | `STRIPE_WEBHOOK_SECRET` | `routes/subscriptions.py` |
| `/api/webhook/stripe-provider-payments` (platform: `checkout.session.completed`) | `STRIPE_PROVIDER_WEBHOOK_SECRET` | `routes/service_provider_payments.py` |
| `/api/webhook/stripe-provider-payments` (connected accounts: `account.updated`, `payout.created`, `payout.paid`, `payout.failed`, `payout.canceled`; the payout events added 20 Sep 2026 for FD-2026-09-19-01 slot (d), recorded by `core/provider_payouts.py`) | `STRIPE_PROVIDER_CONNECT_WEBHOOK_SECRET` | same router |
| `/api/webhook/stripe-trainer-packages` (platform: `checkout.session.completed`) | `STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET` | `routes/trainer_billing_packages.py` |
| `/api/webhook/stripe-trainer-packages` (connected accounts: `account.updated`) | `STRIPE_TRAINER_PACKAGE_CONNECT_WEBHOOK_SECRET` | same router |
| `/api/webhook/stripe-barn-invoices` (platform: `checkout.session.completed`) | `STRIPE_BARN_INVOICE_WEBHOOK_SECRET` | `routes/barn_invoice_payments.py` |
| `/api/webhook/stripe-barn-invoices` (connected accounts: `account.updated`) | `STRIPE_BARN_INVOICE_CONNECT_WEBHOOK_SECRET` | same router |

  Event types each handler actually processes (verified from the handlers on 8 Sep): the subscriptions endpoint handles `checkout.session.completed`, `customer.subscription.created` / `.updated` / `.deleted` / `.trial_will_end`, `invoice.created` / `.finalized` / `.paid` / `.payment_failed`, and `payment_intent.succeeded` / `.payment_failed`; each of the three Connect endpoints handles `checkout.session.completed` and `account.updated` only (refunds are initiated by the API, not learned from webhooks). Subscribe each endpoint to exactly its list. The legacy `/api/webhook/stripe` in `routes/membership.py` is sunset and gets no live endpoint.
- Leave every `STRIPE_LIVE_*_ENABLED` flag unset at cutover. Enable them one surface at a time afterwards, each with its own founder proof, exactly as the readiness pattern was designed.

### 4.3 Production environment variables

Copy from the V4 service what is unchanged and add what V5 introduced. Values never go in this repository; the vault policy (FD-OPS-036) applies.

| Group | Variables | Note |
| --- | --- | --- |
| Required to import | `MONGO_URL`, `DB_NAME` | `equinesync_production` on `ESProduction`, using an application user scoped to that database, not the `readWriteAnyDatabase` admin user. **Inventory 17 Sep (Directive 9, row A2): no such user exists; `ES_Admin` is the only database user.** Founder creates `equinesync_app` (built-in role `readWrite` on `equinesync_production` only) in Atlas, stores the **full** connection string as vault item `MONGO_URL_PRODUCTION_APP`, and the Mac script's `names` command reports its shape (scheme, non-admin user, host, database) without showing it. Set on the service at step 3. |
| Required in production | `JWT_SECRET` (strong), `CORS_ORIGINS` (exact origins), `STRIPE_API_KEY` (live) | Config validation aborts startup otherwise. |
| Stripe prices | the nine `STRIPE_PRICE_*` pairs above, or rely on the live map for the eight that have one, plus the two `_SIX_MONTH` Prices | Premium is the one with no map entry; the six-month Prices are env-only until recorded in the map. **Names run 17 Sep (Directive 9a, row R5):** the service carries 20 other `STRIPE_PRICE_*` names. Six of them (`STRIPE_PRICE_{STARTER,ADVANCED,ELITE}_BARN_{MONTHLY,ANNUAL}`) match V5's override pattern `STRIPE_PRICE_<TIER>_<CYCLE>` and **would override the live map at boot**; the other 14 (lowercase, `addon_*`, `TRAINER_NO_LESSONS_*`) are never read. The `names` command now judges each against the map. At step 3 delete the six (or confirm each equals the map id); the 14 go at step 5. |
| Stripe webhooks | the four secrets above | Names run 17 Sep (rows V1, R6): all seven secret variables are on the service, but `STRIPE_WEBHOOK_SECRET` (the subscriptions endpoint, rotated 19 Aug) has no vault item under that title. The vault is the source of record (FD-OPS-036): the founder reveals the signing secret of `we_1U6GmkJLyFSImf6YdjUYtEry` in the Stripe Dashboard and stores it as `STRIPE_WEBHOOK_SECRET`, or rolls it and pushes the new value with the Mac script's `render` command. The `names` command then confirms each of the seven by SHA-256 match between service and vault, with neither value shown. |
| URLs | `APP_BASE_URL`, `PUBLIC_FRONTEND_URL`, `FRONTEND_URL`, `WEBSITE_URL`, `APP_DOWNLOAD_URL`, `ALLOWED_BILLING_ORIGINS` | **Names run 17 Sep (row R7): `PUBLIC_FRONTEND_URL`, `FRONTEND_URL` and `ALLOWED_BILLING_ORIGINS` do not exist on the service; step 3 creates them.** The V4-era `PUBLIC_APP_URL` stays and is set to the same host: `owner_digest.py` reads it directly for the email brand lockup, and `mailer.py` and `core/config.py` use it only as a fallback for `APP_BASE_URL`. `REACT_APP_BACKEND_URL` on the service is a frontend build variable that the backend never reads; remove at step 5. Checkout success/cancel URLs are built from `APP_BASE_URL`. From cutover the canonical web host is **`https://www.equine-sync.com`** (section 4.6): `APP_BASE_URL`, `PUBLIC_FRONTEND_URL`, `FRONTEND_URL` and `ALLOWED_BILLING_ORIGINS` carry it, `CORS_ORIGINS` lists it beside the shell origins, and `WEBSITE_URL` is `https://www.equine-sync.com` too unless a separate marketing site exists. The production boot check (`core/production_environment_proof.py`) refuses any other frontend host once the code change in 4.6 lands. |
| Email | `RESEND_API_KEY`, `RESEND_FROM`, `EMAIL_LOGO_URL` | |
| SMS | `TWILIO_*`, `TWILIO_SMS_ENABLED=false` until A2P approval | G1 task. |
| Documents | `DOCUSIGN_*` | Only when the DocuSign production gate (G1) closes. |
| Storage | `STORAGE_*`, `AI_STORAGE_*` | Object storage is Cloudflare R2 through the S3-compatible endpoint variables (FD-2026-09-09-20). Supabase is not used at this time and is authorized only as an approved service provider for later use (founder clarification, 9 Sep); the system of record stays MongoDB Atlas. Retention: active records while the account is active; 30-day deleted-user export window; 30-day soft-delete recovery; 30-day routine backups unless provider defaults are longer; 7-year legal/audit retention; irreversible deletion within 90 days unless legal hold. The service register with the retention table and the archival and deletion SLAs is `docs/SERVICE_PROVIDER_REGISTER.md`. |
| Monitoring | `SENTRY_DSN`, `SENTRY_ENVIRONMENT=production`, `SENTRY_RELEASE` | `SENTRY_RELEASE` is optional: `core/monitoring.py` falls back to `RENDER_GIT_COMMIT`, which Render sets on every deploy. Present on the service 17 Sep: DSN and environment. |
| Push (Capacitor shell) | `FCM_PROJECT_ID`, `FCM_SERVICE_ACCOUNT_FILE` | Firebase Cloud Messaging for both platforms (FD-2026-09-11-02); the service-account JSON is a secret file, never an env value. |
| Store subscriptions (Capacitor shell) | `REVENUECAT_WEBHOOK_SECRET` | RevenueCat store-billing layer (FD-2026-09-11-03). The receiver is `POST /api/webhook/store-subscriptions` (`routes/store_subscriptions_webhook.py`); the secret is the value configured as the webhook's Authorization header in the RevenueCat dashboard, compared in constant time, and production refuses the webhook without it. The public SDK keys live in the shell build, not on the service: `REACT_APP_REVENUECAT_KEY_IOS` and `REACT_APP_REVENUECAT_KEY_ANDROID` at build time from the vault, or `REACT_APP_REVENUECAT_KEY_TEST_STORE` with `REACT_APP_REVENUECAT_USE_TEST_STORE=true` for a Test Store build (runbook section 11.2). Sandbox during the pilot, live at the public release (FD-2026-09-11-04). |
| Safety | `ALLOW_SEED_ROUTE=false`, `ALLOW_AUTO_SEED=false`, `RATE_LIMIT_ENABLED=true`, `ENFORCE_EMAIL_VERIFICATION=true` | Names run 17 Sep (row R12): only `ENFORCE_EMAIL_VERIFICATION=true` exists. The code defaults are already safe (`RATE_LIMIT_ENABLED` defaults true, `ALLOW_SEED_ROUTE` false, auto-seed is a hard no in production), so this is about recording the state explicitly at step 3, not a live risk. Email verification is enforced in production at cutover (FD-2026-09-09-03, `docs/FOUNDER_DECISIONS_2026-09-09.md`). |
| Fees | `BARN_INVOICE_PLATFORM_FEE_BPS` is superseded by the barn platform-fee config decided 8 Sep (0.75%, $25 cap); set the new variables once that lands. | |
| Loops | staged per §4.5: required, maintenance, and readiness loops on at cutover; revenue-impacting or externally visible automation manual or gated for the first two weeks. | Founder decision 8 Sep 2026 (expanded launch scope, item 6). |

`.env.example` is a development template and does not list the production-only variables above; keep this table as the production reference until a production env template is written.

### 4.4 Render production service

Changing a service's repository is not available through the Render API this session uses; it is done in the Render dashboard for `equine-sync-api`:

- Repository → `rianray2012-coder/EquineSync-V5`, branch `release/production`, root directory `backend` (unchanged), build and start commands unchanged. **As done 18 Sep (F-11):** the dashboard's Update Source dialog has only a Deploy button and asks for branch, runtime (pick Python 3; it defaults to Node from the repository root), build and start commands. With auto-deploy already off it saved the source without deploying; the deploy was then triggered separately (step 5).
- **As found 17 Sep (Directive 9, row R1):** the service tracks `EquineSync-V4` on `release/production`, root `backend`, **auto-deploy on** (trigger `checksPass`) and **health check path empty**. Both change at this step, before the branch re-point takes effect, or the re-point itself would deploy without the readiness gate.
- Auto-deploy → **off**. Production deploys are triggered by the GitHub workflow from `release/production`, which is what gives us the swap-safe readiness gate (PR #43). With auto-deploy on `checksPass` a merge would deploy without that gate.
- Health check path → `/api/health/live` (liveness only; readiness is the workflow's job).

### 4.5 Staged automation (founder decision, 8 Sep 2026)

Expanded launch uses staged automation, not blanket activation. Under FD-2026-09-11-01 the pilot's live billing surfaces (`STRIPE_LIVE_CHECKOUT_ENABLED`, live collection, `STRIPE_LIVE_PORTAL_ENABLED`) are enabled during the pilot one surface at a time, each with the founder's proof; `STRIPE_LIVE_AUTOMATIC_TAX_ENABLED` stays unset until the founder enables it. Revenue-impacting or externally visible automation turns on only after **two weeks of clean launch evidence**, unless the founder explicitly approves earlier activation.

| Loop or workflow | Controlled by | At cutover | After two weeks of clean evidence |
| --- | --- | --- | --- |
| Startup index creation, `barn_id` backfill, Stripe catalog validation | always on (`core/lifespan.py`) | **on** — required | on |
| Readiness and health reporting | always on | **on** | on |
| Task materializer (routine care tasks) | `DISABLE_TASK_MATERIALIZER` | **on** — non-destructive maintenance | on |
| Notification dispatcher (in-app queue) | `DISABLE_NOTIFICATIONS` | **on** for in-app delivery; external channels below stay gated | on |
| Owner daily digest email | `DISABLE_OWNER_DIGEST` | **off** — externally visible | founder enables |
| Owner weekly recap email | `DISABLE_OWNER_WEEKLY_RECAP` | **off** — externally visible | founder enables |
| Auto nudges | `DISABLE_AUTO_NUDGES` | **off** — externally visible | founder enables |
| Subscription email dispatcher (billing lifecycle and dunning emails) | `DISABLE_SUBSCRIPTION_EMAIL_DISPATCHER` | **off** — billing-retry communications | founder enables |
| Automatic hourly dunning tick | `DISABLE_DUNNING_TICK` | **off** — manual via `POST /admin/billing/dunning/tick` | founder enables |
| Externally visible provider notifications (KYC step-up and deadline reminder email, `core/provider_kyc.py`) | `PROVIDER_KYC_EXTERNAL_NOTIFICATIONS_ENABLED` (default off; in-app inbox delivery is always on) | **off** — leave unset | founder enables |
| Practice-level Connected Accounts and practice as payee (KYC-2 and KYC-3, `core/provider_practices.py`, `core/provider_payee.py`, `routes/provider_practices.py`) | `PROVIDER_PRACTICE_ACCOUNTS_ENABLED` (default off; every practice route is 404, the admin KYC roster lists individuals only, and payee resolution is unchanged: every provider invoice is billed by the individual practitioner. On: a practice member's invoice may be billed by an eligible practice, the choice captured per invoice and visible under `GET /admin/billing/provider-invoices`) | **on** if any first-cohort provider is a clinic, farrier group, or multi-practitioner business, in which case KYC-3 is launch scope; otherwise leave unset (FD-2026-09-09-09) | founder confirms the cohort; the Gate D test-mode proof in `docs/PROVIDER_KYC_PRACTICE_ARCHITECTURE.md` §5 precedes production |
| Community-help alert escalations (24-hour) | `DISABLE_COMMUNITY_HELP_ESCALATION` (loop in `core/lifespan.py`, `core/community_help.py`) | **off** — set the flag to `true`; staff escalate manually via `POST /community-help/escalations/run` (barn admin/manager) for the first two weeks. Community help itself is a per-barn switch (facility-wide by the barn admin/manager, per roster by a trainer), off until a barn turns it on. | founder enables |
| Retention and deletion job (`core/retention.py`, loop in `core/lifespan.py`); **apply mode joins the two-week observation period (FD-2026-09-20-14): `RETENTION_JOB_APPLY` stays false until the founder's own decision on evidence** | `DISABLE_RETENTION_JOB` (loop), `RETENTION_JOB_APPLY` (removal) | loop **on** in dry run: `DISABLE_RETENTION_JOB=false`, `RETENTION_JOB_APPLY=false`, so the daily run records show what the retention table would remove; removal itself is **off**. `POST /admin/retention/run {"apply": true}` meets the deletion SLA on request (`docs/DATA_RETENTION_JOB.md`). | founder sets `RETENTION_JOB_APPLY=true` after reviewing the dry-run records |
| SMS and push workflows | `TWILIO_SMS_ENABLED`, push configuration | **off** (SMS also waits on A2P approval; the FD-2026-09-20-03 minor-recipient guard was proven on staging 20 Sep 2026, `docs/MINOR_MESSAGING_RULES.md`, so the activation proof is the remaining prerequisite) | founder enables |
| Every `STRIPE_LIVE_*` money-movement flag | per-surface flags | **off** | one surface at a time, each with its own founder proof |

*19 Sep 2026, FD-2026-09-19-01:* the proof behind `STRIPE_LIVE_PROVIDER_PAYMENTS_ENABLED` is a test-mode proof on staging against the sandbox account (test Express onboarding with the `account.updated` webhook verified, KYC-1 eligible, one destination-charge invoice with the application fee on a test card, a simulated payout recorded), not a live cohort provider; the first real provider is observed within 14 days of activation and a `restricted` account or failed first payout unsets the flag. Activation order and mechanics per FD-2026-09-18-08 are unchanged. *20 Sep, from the sandbox proof:* before this flag is activated the **live** restricted key needs the Connect permissions the sandbox key needed (Accounts write, Account Links write, Application Fees read, Transfers write) and the live account the "Accounts v1 support" API policy, or Express onboarding answers 503 "platform setup is incomplete"; and the live connected-account endpoint for provider payments must carry the four `payout.*` events above. Both go on the pre-activation checklist for that turn.

Set the `DISABLE_*` variables explicitly on the production service rather than relying on defaults, so the cutover-day state is recorded in the environment itself. Each later activation is a single environment change and a Render redeploy; record the date and the evidence reviewed in the founder decisions log.

### 4.6 Canonical web host: `www.equine-sync.com` (founder direction, 14 Sep 2026)

The public address of the product becomes **`https://www.equine-sync.com/`**, so the privacy policy lands at **`https://www.equine-sync.com/privacy`** and the terms at `https://www.equine-sync.com/terms`. Today `www.equine-sync.com`, `app.equine-sync.com`, and the bare `equine-sync.com` all resolve to the same Vercel deployment and serve identical content, so the address already answers; this step makes it canonical and moves every reference that still says `app.`. The API host `api.equine-sync.com` and the Stripe webhook URL do not change.

Do this as one code PR plus the founder-side settings below, and land the PR on `release/production` **before** cutover-day step 5, because the production boot check refuses a frontend host other than the canonical one and the shells bake the hostname into their origin.

**Code PR (engineering, about a day):** landed 16 Sep 2026 on `main` (branch `claude/canonical-www-host`); every row below is done except the two shell rebuilds, which follow `docs/MOBILE_BUILD_RUNBOOK.md` section 9.1 once the founder-side Vercel domain change is in place.

| Where | Change |
| --- | --- |
| `render.yaml` | `PUBLIC_FRONTEND_URL`, `FRONTEND_URL`, `CORS_ORIGINS` → `https://www.equine-sync.com` (the checked-in values are the development service's; production values are set in the dashboard, 4.3). |
| `backend/core/config.py` | `CANONICAL_PRODUCTION_CORS_ORIGINS`: `https://www.equine-sync.com`, `capacitor://www.equine-sync.com` (iOS shell), keep `https://app.equine-sync.com` and `capacitor://app.equine-sync.com` for one release so an un-updated installed shell keeps working, then remove them. |
| `backend/core/production_environment_proof.py` | `DEFAULT_FRONTEND_URL` and the canonical-host check → `www.equine-sync.com`. |
| `backend/mailer.py` | default app URL and `EMAIL_LOGO_URL` fallback → `https://www.equine-sync.com`; verification and reset links follow `PUBLIC_FRONTEND_URL`. |
| `frontend/capacitor.config.json` and its two synced copies under `ios/` and `android/` | `server.hostname` → `www.equine-sync.com`; run `cap sync`; both shells need a new build (TestFlight and Play internal) because the origin is baked in. |
| `frontend/public/index.html`, `frontend/public/privacy/index.html`, `frontend/public/terms/index.html` | "Open App" link and footer links → `https://www.equine-sync.com`. |
| Tests and seeds that pin the host | `test_config.py`, `test_stripe_live_config_readiness.py`, `test_stripe_live_environment_contract.py`, `test_auth_email_templates.py`, `test_native_shell_*`, the BN12a/BN13n seed scripts and their tests. |
| Docs | `docs/MOBILE_BUILD_RUNBOOK.md` section 9.1 (shell origin), this plan's section 1 row on the production frontend, `docs/LEGAL_PAGES.md` (the public URL of each page). |

**Founder-side settings (no code):**

1. Vercel project → Domains: make `www.equine-sync.com` the primary domain; set `app.equine-sync.com` and `equine-sync.com` to **redirect (308)** to it. Existing bookmarks, emailed links, and the old shell origin keep working through the redirect. Confirm `https://www.equine-sync.com/privacy` and `/terms` answer 200 after the change.
2. Production service environment (4.3): `APP_BASE_URL`, `PUBLIC_FRONTEND_URL`, `FRONTEND_URL`, `ALLOWED_BILLING_ORIGINS`, `WEBSITE_URL` → `https://www.equine-sync.com`; `CORS_ORIGINS` → `https://www.equine-sync.com` (the shell origins come from the canonical list in code).
3. App Store Connect and Google Play: privacy policy URL `https://www.equine-sync.com/privacy`, support URL on the same host; the store privacy questionnaires reference the same page.
4. Stripe dashboard: nothing to change; Checkout return URLs are built from `APP_BASE_URL` at request time. Sentry: update allowed origins if they are restricted.
5. Firebase / RevenueCat: nothing; neither keys on the web hostname.

**One privacy page, one version.** The repository carries two privacy pages: the versioned React page (`frontend/src/pages/LegalPage.jsx`, `docs/LEGAL_PAGES.md`, the version the backend records at sign-up, still `DRAFT_PENDING_LEGAL_REVIEW`) and a static file from the SMS opt-in work (`frontend/public/privacy/index.html`) that `frontend/vercel.json` rewrites `/privacy` to, so the web serves the static file and the versioned page is shadowed. Before the store listings cite the URL, make `/privacy` one document: fold the SMS consent and data-sharing section into the versioned page, remove the `/privacy` and `/terms` rewrites from `vercel.json`, and keep the static file only if carrier compliance requires a standalone copy, in which case it links to the versioned page as the policy of record. Then finish the legal-review sequence in `docs/LEGAL_PAGES.md` so the page the stores link to is the approved version, not the draft.

**Verification, before cutover-day step 10:** `curl -sI https://app.equine-sync.com/privacy` answers 308 to `https://www.equine-sync.com/privacy`; `https://www.equine-sync.com/privacy` answers 200 with the approved version stamp; the production boot log shows the canonical-host check passing; a fresh shell build signs in and its origin is accepted (no CORS error on `/api/auth/me`); a Stripe test checkout returns to `https://www.equine-sync.com/billing/success`.

Note: the frontend deployment is currently serving an older build than this repository (the served privacy page predates the committed one), consistent with section 1's open question about which repository and branch the Vercel project builds from. Resolve that first; verify the hostname change against the V5 build, not the one live today.

### 4.7 Vercel projects (recorded 17 Sep 2026)

| Item | Value |
| --- | --- |
| Team | `equine-sync`, id `team_xdaFjbJfYEb41JRP8FwT1akX`, Pro since 17 Sep 2026 |
| Old project (rollback target) | `equine-sync-v4`, `prj_qNmEiAxdYJ5KljPPy4Q08A6ZQMR5`, Git `EquineSync-V4`, domains `equine-sync.com`, `www.equine-sync.com`, `app.equine-sync.com` |
| New project | `equine-sync-v5`, Git `EquineSync-V5`, root `frontend`, Create React App, Node 20.x, production branch `release/production`, project address `https://equine-sync-v5.vercel.app` |
| Production variable | `REACT_APP_BACKEND_URL=https://api.equine-sync.com` (Production scope) |
| Preview variable | `REACT_APP_BACKEND_URL=https://equine-sync-financial-assurance-staging.onrender.com` (Preview scope, branch `main` only) |
| Hosted staging front end | `https://equine-sync-v5-git-main-equine-sync.vercel.app` (branch alias of `main`; a Deployment Protection exception makes it public; every merge to `main` rebuilds it against the staging API). Staging `CORS_ORIGINS` must list it. |
| Deploy hooks | `release-production-promotion` (branch `release/production`) and `main-preview-staging` (branch `main`); URLs live only in the Vercel dashboard, never in a document. |
| Commit-author rule (resolved 17 Sep 2026) | The team is on **Pro** since 17 Sep. Vercel builds a Git-triggered deployment only when the commit's GitHub author is linked to a Vercel team member, and a blocked deployment cannot be redeployed ("try again from a fresh commit"). The `e0a6e15` promotion was blocked because it was merged on GitHub as `prspoon23`, a repo collaborator with no Vercel login. **Rule:** promotion PRs into `release/production` are approved by the founder and merged by the Claude Code session with `gh pr merge --merge` as `rianray2012-coder` (the login linked to Vercel); if merged from the GitHub button, do it signed in as `rianray2012-coder`. First build under the rule: `f6511be` (#126), Ready and current on `https://equine-sync-v5.vercel.app` with `api.equine-sync.com` baked in. |

**Cutover-day step 10, Vercel part:** merge the promotion PR under the commit-author rule above (the Git integration builds it; the deploy hook is only a fallback), confirm `https://equine-sync-v5.vercel.app` serves the promoted head with `api.equine-sync.com` baked in, then move the three domains from `equine-sync-v4` to `equine-sync-v5` per 4.6 (`www` primary, `app` and bare as 308 redirects). Rollback is re-attaching the domains to `equine-sync-v4`.

### 4.8 Pre-cutover checklist (from the Directive 9 inventory, 17 Sep 2026)

Cowork inventoried the production side read-only on 17 Sep (`Directive9_status_sheet_2026-09-17.xlsx`, 35 rows). In place: the four platform and three connected-account webhook endpoints, all 16 mapped live Prices matching `PLAN_CATALOG`, the six-month and Premium Prices, the rehearsal Atlas users removed. What remains, by owner:

| # | Item | Owner | Closes rows |
| --- | --- | --- | --- |
| 1 | ~~Create the app-scoped Atlas user~~ **Done 18 Sep 01:55Z:** `equinesync_app` with `readWrite@equinesync_production`, distinct from `ES_Admin`; `MONGO_URL_PRODUCTION_APP` stored and passing all four shape verdicts. | Founder | A2, V3, R2 closed |
| 2 | ~~Run the Mac script's read-only `names` command~~ **Done 17 Sep (Directive 9a):** 17 in place, 8 missing, 5 stale, 5 needs founder, 0 blocked; no `STRIPE_LIVE_*_ENABLED` flag is present among the 80 variables. Re-run `names` after items 1 and 8 to close V3, V1 and the R6 match check. | Cowork | V2, V4, V5, R2 to R6, R9, R10, R14 closed |
| 3 | ~~Confirm in the Stripe Dashboard~~ **Done 17 Sep (founder, with the Claude Code session reading the API keys page):** Connect platform live (S1); no key created on 17 Sep exists, so the mistaken key is gone (S10); the service key is the restricted key named `EquineSync Backend` (created 25 Jun, last used 16 Sep) and `webhooks-admin-directive7` is the Mac script's (S11). The Workbench webhooks page could not be read by the session; S4 stands on the API-level ownership evidence. Hygiene, founder's call: an unnamed restricted key from 13 Jun, two agent keys (ChatGPT, Codex), four expiring CLI keys, and a never-used unrestricted standard key. | Founder | S1, S10, S11 closed |
| 4 | Tidy, before public launch and not before cutover: archive the four legacy Prices (S9); drop `account.updated` from the three platform endpoints (S3, harmless meanwhile); delete the disabled duplicate subscriptions endpoint `we_1U5lznJLyFSImf6YkNXgUXdL` (S5). | Founder | S3, S5, S9 |
| 5 | Atlas network access: the list is `0.0.0.0/0` plus two staging (Virginia) ranges and nothing for production (A4). Replace `0.0.0.0/0` with the production service's Render outbound addresses (Oregon) once the V5 service is live and its egress is confirmed; doing it earlier risks the V4 service. Post-cutover hardening, founder decision. | Founder | A4 |
| 6 | Region: `ESProduction` is in AWS us-east-1 while `equine-sync-api` runs in Render Oregon (A1). Every query crosses the continent. Not a cutover blocker; record as a post-launch cost and latency item (move the service to Render Virginia beside staging, or the cluster to us-west-2 at the M10 upgrade). | Founder | A1 note |
| 7 | Which Atlas project is production: **project "Equine Sync", cluster `ESProduction`** (host `esproduction.bubcyor.mongodb.net`), the only host the rehearsal script accepts. The project `ESPROD1` created 7 Sep is not production and holds nothing the code reads; leave it or delete it. | Answered | Cowork question |

| 8 | **Found 18 Sep (9b re-run):** the item exists but its title carries a trailing space (`STRIPE_WEBHOOK_SECRET `), so every exact-title lookup and the hash match miss it. Founder renames the item to the exact title; `names` now flags titles with surrounding whitespace. Six of seven secrets already match the vault byte for byte. | Founder | V1, R6 |
| 9 | Six `STRIPE_PRICE_*` names on the service are live V5 overrides (R5) and three URL variables are missing (R7): both are cutover step 3 actions, listed there. Not pre-cutover work; recorded so nobody reads R5 as harmless. | Cutover day | R5, R7 |

**Standing after the 9b re-run (18 Sep 2026):** 19 in place, 5 missing (all set at step 3), 6 stale, 5 needs founder, 0 blocked; no `STRIPE_LIVE_*_ENABLED` flag present among the 80 variables; the six live-override Price names are identical to the map, so none can make V5 boot on a wrong Price. The only pre-cutover item still open is the V1 rename (item 8). A cutover date is set once it is done and a final `names` run shows all seven R6 secrets matching.

## 5. Cutover day

**Environment note (16 Sep 2026):** the production service still carries V4-era Price variables whose names do not follow V5's `STRIPE_PRICE_<TIER>_<CYCLE>` pattern (for example `STRIPE_PRICE_TRAINER_NO_LESSONS_MONTHLY`, lowercase `STRIPE_PRICE_trainer_lessons_15_monthly`). V5 ignores them: every tier in `LIVE_STRIPE_PRICE_IDS` resolves from the map unless a correctly named override exists, and the only overrides V5 needs are the four set on 16 Sep (the two six-month Prices and the two Premium Prices). Remove the stale variables at step 5 for tidiness; they are not a blocker. **Corrected 17 Sep:** six of the twenty *are* correctly named for V5 (`STRIPE_PRICE_{STARTER,ADVANCED,ELITE}_BARN_{MONTHLY,ANNUAL}`) and would override the live map, so those six are deleted at step 3, before the first V5 deploy; the other fourteen and `REACT_APP_BACKEND_URL` go at step 5.


1. Rehearsal (section 3) passed within the last 7 days on the current `release/production` head.
2. Back up `equinesync_production`. **`ESProduction` is an M0 cluster (Directive 9, row A1) and M0 has no Cloud Backup snapshots**, so the snapshot this step originally named does not exist. Substitute: the founder creates a temporary read-only Atlas user, stores its full connection string as `MONGO_URL_PRODUCTION_READONLY`, runs `backend/scripts/rehearsal_restore.sh backup` on the Mac (gzip `mongodump` into `~/EquineSync-ops/backups/`, evidence is the directory name, collection count and size), then deletes the user. Section 6 rollback restores from that directory with `mongorestore --gzip`. Upgrading the cluster to M10 before cutover would restore real snapshots and point-in-time recovery; founder decision, not required for the cutover itself.
3. Set every variable in 4.3 on the production service (this triggers no deploy while auto-deploy is off). From the 17 Sep names run this means: create `PUBLIC_FRONTEND_URL`, `FRONTEND_URL`, `ALLOWED_BILLING_ORIGINS`; set the URL group and `PUBLIC_APP_URL` to `https://www.equine-sync.com`; set `MONGO_URL` from `MONGO_URL_PRODUCTION_APP`; set `ALLOW_SEED_ROUTE=false`, `ALLOW_AUTO_SEED=false`, `RATE_LIMIT_ENABLED=true` explicitly; set the twelve 4.5 flags to their cutover values; **delete the six live-override Price names** (`STRIPE_PRICE_{STARTER,ADVANCED,ELITE}_BARN_{MONTHLY,ANNUAL}`) so V5 boots on the live map; leave `STRIPE_SECRET_KEY` (legacy name, read by one admin page only when `STRIPE_API_KEY` is absent) for step 5. Auto-deploy must already be off (step 4 is done first if it is not), because a variable change on a service with auto-deploy on redeploys the tracked head.
4. Re-point the service (4.4). Do **not** click "Manual deploy" in the dashboard.
5. Dispatch the Deploy workflow with `target=production` on `release/production`. It triggers the Render deploy on that exact commit, waits for `live`, then requires a 200 from `/api/health/ready` whose `started_at` is newer than the trigger. **18 Sep (F-12):** the workflow's production job had no secrets in the GitHub `production` environment, so the deploy was triggered through the Render API and the same gate applied by hand (deploy `dep-damemfn40ujc73aljcng`, new instance `started_at` 07:43:41Z). Install `PRODUCTION_RENDER_SERVICE_ID`, `PRODUCTION_HEALTH_URL` (`https://api.equine-sync.com/api/health/ready`) and `RENDER_API_KEY` in that environment before the next promotion.
6. Read the boot log: `env=production db_ok=True indexes_ensured=True index_blocks_failed=none`, plus the Stripe catalog validation line.
7. Run the `barn_id` audit against production; confirm the standalone owner's null is intact and `audit_log` missing is 0.
8. Run the launch migrations on production, exactly as rehearsed: `cd backend && python scripts/launch_migrations.py --json launch-migrations-dry-run.json`, compare the pending counts and unresolved list with the rehearsal, then `python scripts/launch_migrations.py --apply --json launch-migrations-applied.json` (FD-2026-09-09-02, `docs/LAUNCH_MIGRATIONS.md`). Every applied category writes a `launch_migration.<category>` audit entry.
9. Smoke: login, `/auth/me`, one horse ledger read, one invoice list (`GET /api/invoices`), admin portal `/api/admin/portal/me`. **Prerequisite (F-10, learned 18 Sep):** production's users are the seeded BN12 UAT roster and no stored credential existed for it, so run `seed_bn12_uat_accounts.py --dry-run` then `--allow-prod --reset-passwords` through `op run`, capture the output to a 600-mode file, and store the eight logins with `~/EquineSync-ops/store_uat_logins.sh` as `UAT_<ROLE>_LOGIN_PRODUCTION` before the signed-in smoke. The unauthenticated half (401s, no 500s, CORS from `www`) can run from the session first.
10. Frontend: confirm the production frontend build points at the same API URL and is built from the V5 frontend (to confirm, section 1), that `www.equine-sync.com` is the Vercel primary domain with `app.` and the bare domain redirecting to it, and that `https://www.equine-sync.com/privacy` and `/terms` answer 200 with the approved version stamp (4.6).
11. Leave all `STRIPE_LIVE_*` flags off. Enable per surface in later, separate founder-approved steps.

## 6. Rollback

- Render: "Rollback to previous deploy" on `equine-sync-api` restores the last V4 build immediately. Because the repository setting was changed, a rollback restores the build image, not the repository pointer; re-point to V4 in the dashboard if V4 must receive further deploys.
- Data: V5's first boot is additive (index creation, `barn_id` stamping on documents that had none or null, `audit_log` stamping). None of it breaks V4. The one thing that cannot be undone by a rollback is a unique index that V4 code would violate on a later write; the rehearsal's index result decides whether that risk exists.
- Snapshot from step 2 is the last resort.

### 6.1 Post-cutover follow-ups (18 Sep 2026)

From `docs/CUTOVER_DAY_RECORD_2026-09-18.md`. F-9 to F-11 are fixed above. Open:

| # | Item | Owner | When |
| --- | --- | --- | --- |
| F-5 | One Stripe webhook event shows `stuck in retry` in the admin portal though production received no webhook traffic since 15 Sep. Founder names it (type, `evt_` id, date, endpoint) from Admin → Billing → webhook events; a pre-15-Sep row is V4-era and is marked resolved; a post-cutover one gets a handler read before any retry. | Founder, session | before the pilot's first billing action |
| F-6 | `uat.service-provider@equine-sync.com` is outside the BN12 roster; not rotated. BN13 role-smoke seed if the pilot needs a provider login. | Pilot prep | if needed |
| F-12 | Deploy workflow production secrets. **Closed 19 Sep (Directive 12 item 3, Cowork):** the GitHub `production` environment holds `PRODUCTION_RENDER_SERVICE_ID`, `RENDER_API_KEY` (piped from the vault, never displayed) and `PRODUCTION_HEALTH_URL`. The next promotion runs Deploy → `target=production`. A stray environment `Render_API_Key` with a secret `RENDER` from 8 Sep is referenced by nothing; delete at leisure. | Done | |
| Step 5 tidy | Remove the 14 ignored `STRIPE_PRICE_*` names, `STRIPE_SECRET_KEY` and `REACT_APP_BACKEND_URL` from the service; delete the temporary `MONGO_URL_PRODUCTION_READONLY` vault item and its Atlas user. | Founder, Cowork | next variable change |
| 4.8 items 4 to 6 | Stripe legacy Prices and disabled endpoint; Atlas access list to the V5 service's egress; region mismatch. | Founder | post-launch hardening |
| 4.6 | Shells rebuilt on the `www` origin; store listing URLs. | Founder | before store submission |

### 6.2 Promotions after cutover

Each promotion is a merge commit of `main` into `release/production` (never a squash), merged as a team-linked GitHub login, followed by Deploy → `target=production` dispatched from the `release/production` ref; the run passes only on readiness 200 from an instance started after the trigger (step 5, F-12).

| # | Date | PR | Merge commit | Deploy | Gate | Front end | Checks | Founder smoke |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 18 Sep 2026 | #133 | 52372f7 | `dep-damemfn40ujc73aljcng` | cutover day, manual (day record) | Vercel `equine-sync-v5` production | day record | done (day record) |
| 2 | 20 Sep 2026 07:56Z | #152 (16 commits: G1 close-outs A2 to A7, front-end tests, CSV import expansion, verified `document_uploads`, payout recording, plan and register updates) | 8fbd706 (parents 52372f7 and a3febda; tree identical to `main`) | `dep-danp38uk1f9s739fkbjg`, live 07:58:33Z | Deploy run 35498190347: readiness 200 from the instance started 07:57:57Z (previous instance 18 Sep 07:43Z); indexes ensured, no failed blocks | Vercel deployment completed on 8fbd706; www 200 | `/api/onboarding/csv-kinds`, `/api/service-provider/documents`, `/api/admin/billing/kyc/accounts` all 401 unauthenticated | done 20 Sep: platform-admin login on www, portal dashboard (19 users, 3 facilities, 1 horse, matching Cowork's 19 Sep count), Billing control center with the five tabs including KYC & payouts |
| 3 | 22 Sep 2026 01:39Z | #170 (main since promotion 2, #153 to #169: the FD-2026-09-20-29 mascot badge behind its build flag (default off), FD-2026-09-20-28 holders page and isolation test, FD-2026-09-20-27 sender notice, Directive 19 fixes, Directive 20 records and scripts) | 4a5dd2a (**squash-merged**, one parent; tree identical to `main` b623824). History repair: #171 was squashed too; #175 merged as a true merge commit 95738fd (main@9a007f1 an ancestor again; one docs line beyond 4a5dd2a), deployed through the gated workflow run 35688126710 (`dep-dap0g400cd8s73ba4nd0`, readiness 04:47:41Z) | `dep-daoton60tbcc73fl65m0`, live 01:41Z | Deploy run 35676571891: readiness 200 from the instance started 01:41:24Z; gate passed | Vercel production `dpl_55dFUsM7DUrVLQp1AvhneRDhCgS4` READY on 4a5dd2a; www 200; then, after Cowork set the Production build flag (Directive 22), Vercel `JDAyP6KgN4Co5WgJX9pkCwkmq8iN` on 95738fd serves `main.2948fb64.js` with the flag on; interim redeploy `2ccgcQcD8gu9No4YSgBVXipy1jHR` superseded | `/api/onboarding/csv-kinds` and `/api/admin/portal/platform-roles` 401 unauthenticated; `/api/health/live` 200 | founder smoke pending; Cowork sets the production badge flag (Directive 22) after this row |

| 4 | 22 Sep 2026 06:05Z | #177 (main since promotion 3: WS-D4 field reliability with the sync-conflict review, Directive 21 and 22 records, A10 close) | 1906be4 (merge commit, two parents; tree identical to `main` at the time) | `dep-dap1lidg1s2s73938mq0` | Deploy run: readiness 200, 06:07Z | Vercel production on 1906be4; www 200 | recorded in the G1 progress log on the day; row added here 23 Sep | founder smoke not recorded |
| 5 | 22 Sep 2026 10:57Z | #190 from `claude/promotion-5` (`main` at 4cfd09f with `release/production` merged in, identical tree; a PR straight from `main` read BEHIND under the branch rule). Carries A9 (#178), A11/A12 (#180), A8 (#179), A16 (#181), A14 (#182), A17 (#183), A15 (#184), A13 (#185) | 2538f8d (merge commit, parents 1906be4 and a567f9c) | `dep-dap5uf3tqb8s73fet4og`, live 10:59Z | Deploy run 35718777679: readiness 200 from the instance started 10:59:53Z; database connected, indexes ensured, no failed blocks | www 200 serving `main.7dfa10b0.js` after the merge | `/api/horses/{id}/identity`, `/api/safety-stops`, `/api/ai/draft-jobs/official-records` 401 unauthenticated; `/api/health/live` 200; WS-E routes (`/api/care/missed`, `/api/auth/mfa`, `/api/documents/expiring`) 404 as expected, they merged to `main` after the promotion branch was cut | founder smoke pending |
Observation from the smoke: the Payments tab lists two $0 `paid` rows for `stripe-live-proof-barn-20260829224150` from the 29 Aug live proof; harmless test artefacts on the production database, a cleanup candidate for the retention job or a one-off delete, not a blocker.

No environment change accompanied promotion 2 and no `STRIPE_LIVE_*` flag moved. Rollback target for promotion 2 is `dep-damemfn40ujc73aljcng` (52372f7) on Render and the previous production deployment on Vercel; no migration was included.

### 6.4 Environment changes after cutover

Every production variable change after cutover is applied from the vault through the Mac script's production path (auto-deploy off, so the change deploys nothing), then carried by a gated deploy or the next promotion; the change list is a founder stop before apply.

| # | Date | Directive | Change (names only) | Applied | Carried by | Proof |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 20 Sep 2026 | 18 | The seven `STORAGE_*` values set to the vault's proven items (bucket `equinesync-media`, replacing the 7 Aug `production` bucket, found empty); the five `AI_STORAGE_*` values set to the new vault items for `equinesync-ai-production-private` (previously the staging AI bucket, with credentials that lived only on Render). CORS rule on the new bucket for `https://www.equine-sync.com`. | twelve HTTP 200, twelve SHA-256 matches on re-read | Deploy run 35508756822, Render `dep-dansf5oae00c739tfbg0`, readiness 200 from the instance started 11:47:57Z | C5: one synthetic draft-only PDF through the production AI intake (201, PUT 200, confirm 200, rejected, nothing written); C6: staging AI bucket count unchanged |

Vault additions from the day: `AI_STORAGE_ENDPOINT_URL`, `AI_STORAGE_REGION`, `AI_STORAGE_BUCKET`, `AI_STORAGE_ACCESS_KEY_ID`, `AI_STORAGE_SECRET_ACCESS_KEY` (object-scoped to the production AI bucket), and `R2_BUCKET_SETTINGS_TOKEN` (Cloudflare offers admin read and write account-wide only; stored for bucket-settings reads and CORS changes under `op run`). Follow-ups: retire the empty `production` bucket and its public development URL; retention for rejected-draft source objects in the AI store.

### 6.3 Written deferrals, the launch call, and G8 wording (FD-2026-09-20-25, -20, -21)

No gate may remain implicitly unresolved. At pilot open and again at hard launch every open item either closes or receives a written deferral in this shape; hard launch requires an explicit signed founder GO, which merge status, CI, pilot results, engineering readiness or any recommendation cannot substitute.

| Field | Meaning |
| --- | --- |
| Item | the gate row, catalog row or decision being deferred |
| Reason | why it is not closing now |
| Residual risk | what can go wrong because it is open, in plain words |
| Mitigation | what limits that risk meanwhile (a flag off, copy that makes no claim, a manual workaround) |
| Accountable owner | one named person |
| Revisit trigger or target gate | the event or gate at which it is decided again |

**Deferral on record, 20 Sep 2026 (FD-2026-09-20-21): DocuSign.** Item: live e-signature through DocuSign (FD-19, FD-21). Reason: production credentials, legal template approval and the signer policy sign-off are three external steps with no invited facility requiring in-app signed agreements. Residual risk: a boarding agreement or waiver a facility wants signed in-app cannot be, so it is signed outside the platform. Mitigation: no UI or copy represents a live legal-signature capability (the in-app copy audit stays in G1, FD-2026-09-18-07); guardian consent does not depend on DocuSign; the integration stays built, disabled by default and fail-closed. Owner: founder. Revisit trigger: an invited facility requires in-app signed boarding agreements or waivers, or hard launch planning.

**G8 wording (FD-2026-09-20-20):** the PIA is signed off by the founder as an attorney; outside counsel review is not required. This revises the 6 Sep FD-OPS-035 path wherever this plan or the readiness documents restate it; the sign-off date is recorded in the register when given. D-V12 still limits outside hiring to counsel and a clinical reviewer.

**Housekeeping (FD-2026-09-20-25):** the `RENDER_API_KEY` vault entry is still read by the Mac ops scripts (`activate`, `render`, `staging` and the staging helper scripts) and copied into the GitHub `production` environment for the Deploy workflow; it stays until the activation tooling no longer needs it. The V4 Vercel rollback project is retired fourteen clean days after pilot close.

## 7. What this plan does not do

- It does not enable any live money movement. Every Stripe live surface stays behind its flag.
- It does not advance G8. Production running V5 is an engineering state, not launch approval.
- It does not cover the frontend deployment path, which must be confirmed separately (section 1).

# Directive 26 for Cowork: fee-inclusive pricing backfill, then bank transfer live on the founder's proof, 27 September 2026

From the Claude Code session, for the founder, Rian Ray. Decisions carrying this directive: **FD-2026-09-27-36** (7%, no cap, ACH with settlement-gated credits) and **FD-2026-09-27-37** (fee built into the displayed price; the eight values; 2.7 and 4.3.1 added 27 Sep). Terms reference: `Claude outputs/COWORK_PLATFORM_SERVICE_FEE_TERMS_DRAFT_v2_2026-09-27.md` revision 2.2.

Record on the Directive 9 status sheet, tab `directive 26`. Evidence under `evidence/directive26/`.

**What changed in code.** Promotion 20 (#234) makes the trainer's stored price their proceeds and derives the buyer's Package Price with the 7% fee rounded up. PR #236 (promotion 21 when merged) adds the rail chooser, the 2% bank-transfer price, the settlement gate on the two async Checkout events, and the flag `STRIPE_LIVE_TRAINER_PACKAGE_ACH_ENABLED`. Until that flag is true on production, buyers see card only and nothing about bank transfer is reachable.

**Step rules, from Directive 23.** A check taken from the web app is valid only once the Vercel build for the promotion is live. Every read as a user is taken from a signed-in session Cowork can name; a read from the wrong session is recorded as invalid. Never print vault values. Never put real participant addresses on staging.

## Part 0: backfill and reads (after promotion 20; nothing about bank transfer yet)

| Step | Who | Action | Evidence |
| --- | --- | --- | --- |
| 26.1 | Cowork | On production, dry run: `python -m scripts.backfill_trainer_package_pricing`. Expect exactly one row: `tpkg_65d76e4d49f24c369a7b8ef7` "Consult", stored price $1.00 to proceeds 100c, fee 7c, package price $1.07. Anything else: stop and report. | Console output. |
| 26.2 | Cowork | `--apply`. Then read the document back: `trainer_proceeds_cents 100`, `platform_service_fee_cents 7`, `package_price_cents 107`, `price 1.07`, `legacy_price 1.0`, `pricing_version fd37-fee-inclusive`; one `audit_log` row `admin.trainer_package.pricing_backfilled`. | Read-back, redacted to those fields. |
| 26.3 | Cowork | Signed in as the horse owner on www: the Lesson packages shop lists Consult at **$1.07** with no fee line and no asterisk (terms 2.1). Signed in as the trainer: the packages panel shows $1.07 and "you receive $1.00"; the New package form's preview at 150 reads $150.00 / $10.50 / $160.50. | Two screenshots. |
| 26.4 | Cowork | Read-only, Stripe Dashboard (live): the platform trainer-packages endpoint `we_1UGQQFJLyFSImf6YGhtFFMOh` still lists `checkout.session.completed` and `account.updated` only. Record the current list before Part A changes it. | Event list. |

## Part A: Stripe configuration (founder, in the Dashboard; nothing on Render)

| Step | Who | Action | Evidence |
| --- | --- | --- | --- |
| 26.5 | Founder | Stripe Dashboard (live), Settings, Payment methods: enable **ACH Direct Debit** (US bank account) for the platform account. Checkout refuses a `us_bank_account` Session while it is off. Also on the sandbox account, for 26.9. | Payment methods page, both modes. |
| 26.6 | Founder | Developers, Webhooks, endpoint `we_1UGQQFJLyFSImf6YGhtFFMOh` (live) and its sandbox twin: add `checkout.session.async_payment_succeeded` and `checkout.session.async_payment_failed` (terms 7.7). Without these a bank-transfer buyer authorises, never settles in EquineSync's view, and holds zero credits with no event to fix it. | Event list after, both endpoints. |
| 26.7 | Cowork | Read-only: confirm 26.5 and 26.6 in both modes. The connected-accounts endpoint is unchanged. | Read-back. |

## Part B: staging proof, then one flag, one deploy

| Step | Who | Action | Evidence |
| --- | --- | --- | --- |
| 26.8 | Session | Staging tracks main; confirm staging is on a build carrying #236. Staging uses a test key, so bank transfer is offered there without any flag. | Build id. |
| 26.9 | Founder | On staging as a UAT owner: Buy a package, choose **Bank transfer**, note both prices shown before Checkout, complete Checkout with Stripe's test bank account (instant verification, success). Return page reads "Your bank transfer is processing"; purchase status pending with settlement_status processing. Then trigger settlement from the Stripe sandbox (Dashboard: the PaymentIntent's test actions, or wait for the sandbox's automatic success), and confirm the return page and the trainer's notification. Repeat once choosing the failing test account: return page reads returned, no credits, the buyer notification names $25.00. | Screenshots; Cowork reads `trainer_package_billing_events` rows: `purchase_awaiting_settlement`, `purchase_activated`, `purchase_failed`, all `ok`. |
| 26.10 | Cowork | Founder stop: present the change list, names only: `STRIPE_LIVE_TRAINER_PACKAGE_ACH_ENABLED=true` on `equine-sync-api`. Nothing else moves. | The list. |
| 26.11 | Cowork | On "apply": set it through `d23_flags.sh`'s pattern; read back. No deploy needed for a flag read at request time, but confirm with the session whether the running instance reads env at boot (it does: a gated deploy follows). | HTTP code, read-back. |
| 26.12 | Session | Gated production deploy from `release/production`; readiness 200 from the new instance; Vercel status. | Deploy id, started_at. |

## Part C: the founder's live proof (founder's bank, founder's money, ~$1.05)

| Step | Who | Action | Evidence |
| --- | --- | --- | --- |
| 26.13 | Founder | Signed in as the horse owner on www: Buy Consult, chooser shows Card $1.07 and Bank transfer $1.05 (2% of $1.07 is 2c rounded down). Choose bank transfer; Checkout shows the authorisation text with "4 business days" and "$25.00". Authorise with the founder's own bank account. | Screenshot of the chooser and of the authorisation text. |
| 26.14 | Cowork | Within ten minutes: the purchase row has `payment_rail bank_transfer`, `amount_cents 105`, `discount_cents 2`, `platform_service_fee_cents 5`, `status pending`, `settlement_status processing`; ledger row `purchase_awaiting_settlement` `ok`; **no** trainer notification yet; Stripe PaymentIntent processing with application fee 5c. Return page as the owner reads the processing text. | Read-back; screenshot. |
| 26.15 | Cowork | Daily until settlement (expected within 4 business days): the `async_payment_succeeded` event lands `ok`, purchase active with 1 credit, `settlement_status settled`, trainer notification present, Stripe transfer of $1.00 to the trainer's account, platform fee 5c. Record the settlement date against the 4-day window. | Read-back with timestamps. |
| 26.16 | Founder | As the trainer: the purchase appears active; Mark complete a lesson against it as in 25.15. | Screenshot. |
| 26.17 | Cowork | Hand-back: findings numbered F-26-n; the settlement window observed; whether the platform's net on the $1.05 purchase is negative (expected: yes, about 26c, accepted under FD-37 decision 5 for this one grandfathered package). | Hand-back note. |

## Corrections after Part A (28 Sep 2026)

- **26.6, sandbox half.** There is no "sandbox twin" of the live endpoint. Staging's `STRIPE_API_KEY` belongs to the "Equine Sync sandbox" account (`acct_1Thn9FJLrkHFRDAg`), which holds the six Directive 7 endpoints pointing at staging; the live account's own sandbox (`acct_1Thn92JLyFSImf6Y`) is not the one staging talks to. The two async events go on `we_1UHNFkJLrkHFRDAgRGFuTs7N` there (done 28 Sep). Two destinations created in the wrong sandbox on 28 Sep are to be deleted (F-26-4).
- **Account check before any secret is placed.** A key prefix proves mode, never account. Before writing a webhook secret, `GET /v1/account` with the environment's key must return the account that owns the destination. Readiness now reports `stripe_account.account_id` for the running instance, so the check is a read of `/api/health/ready`.
- **26.7, what proves a secret.** Prefix and length read-backs and a mis-signed probe do not prove a secret; the router accepts either of its two secrets, so only a real signed delivery on each endpoint proves each: `checkout.session.completed` for the platform secret, `account.updated` for the connect secret.
- **Staging does not redeploy on an env save** (F-26-2). After any staging variable change the session triggers the Render deploy and names the new instance's `started_at`.

- **26.9 repair path (F-26-5).** A settlement event that fired while the endpoint was not subscribed cannot be resent. `POST /admin/billing/trainer-package-purchases/{id}/resync` (platform billing roles) reads Stripe and applies the outcome. Part C's hand-back must confirm the route exists on production before the flag moves, and Cowork's daily read in 26.15 uses it if a settlement is seen in Stripe but not in the ledger.

- **26.9 and 26.13, bank account entry (F-26-7).** Use the Link (Financial Connections) path on Stripe's page, which verifies instantly; manual account entry parks the payment on microdeposit verification for a day and debits nothing meanwhile. From promotion 32 the Sessions require instant verification, so manual entry is no longer offered.

- **F-26-8 (28 Sep, found at 26.14).** The 26.2 backfill wrote Consult's derived fields under the percentage-only schedule ($1.07); the $2.00 minimum (FD-2026-09-28-39) changed the derived price to $3.00 without a recompute. No reader shows the stale figure: every API route recomputes at read, and purchases are priced at purchase time. The record is corrected by `python -m scripts.backfill_trainer_package_pricing --recompute` (dry run) then `--recompute --apply` on production once promotion 36 is live; expect one row, Consult, 107c to 300c, audit row `admin.trainer_package.pricing_recomputed`. Rule going forward: any fee-schedule change is followed by a `--recompute` run.

## Boundaries

Cowork does not set the Stripe payment method or the webhook events; the founder does (26.5, 26.6). Cowork does not move any flag but the one named in 26.10, and only on "apply". The returned-payment fee is recorded as due on a failed transfer; nothing collects it yet, and no one should attempt to. Refunds of bank-transfer purchases are slice three and are not part of this proof.

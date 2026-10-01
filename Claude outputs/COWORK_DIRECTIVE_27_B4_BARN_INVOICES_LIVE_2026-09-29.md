# Directive 27 for Cowork: B4, barn invoice collection live on the founder's proof, 29 September 2026

From the Claude Code session, for the founder, Rian Ray. Decisions carrying this directive: **FD-2026-09-24-34** (B3 then B4, each under its own go), **FD-2026-09-28-39** (one fee schedule: barn invoices 5% owner-paid, $2.00 minimum, bank transfer 2% of the price out of the fee, no cap), **FD-2026-09-29-40** (B4 before the catalogue; card first, bank transfer as Part D; SR-04). The G1 plan's B4 row predates FD-39; this directive supersedes its "0.75%/$25 fee" wording.

Record on the Directive 9 status sheet, tab `directive 27`. Evidence under `evidence/directive27/`.

**What B4 is.** A barn invoices an owner for board or services; the owner pays from their portal through Stripe Checkout; the money goes to the barn's own Express account; the platform service fee (5% of the invoice total, rounded up, minimum $2.00) is paid by the owner on top and taken as the application fee, so the barn receives its total exactly. Today the whole path exists behind `STRIPE_LIVE_BARN_INVOICES_ENABLED`: staff create an invoice on the Billing page (new, promotion 37 or later), the owner sees it on the billing card with Pay, the chooser shows the breakdown, the return page shows the receipt, and the webhook marks it paid and the fee collected. Refunds run through `/invoices/{id}/stripe-refund` (barn tier) and the admin override.

**Standing rules that apply.** SR-01 (secrets projected out at the query), SR-02 (Cowork moves secrets sight-unseen; the founder holds the vault), SR-03 (account identity check before any secret is placed: `GET /v1/account` must return the account that owns the destination; readiness reports `stripe_account.account_id`), SR-04 (production writes only from `release/production` at a deployed commit). Step rule 1: a web-app check is valid only on the matching Vercel build. Step rule 2: every read names the signed-in session.

## Part 0: reads and the barn's payout onboarding (nothing on production changes but the barn's Connect account)

| Step | Who | Action | Evidence |
| --- | --- | --- | --- |
| 27.1 | Cowork | Read-only: readiness on production names the deployed commit's instance and `acct_1Thn92JLyFSImf6Y`. The two live barn-invoice endpoints for `/api/webhook/stripe-barn-invoices` exist on that account: platform (`checkout.session.completed` today) and connected accounts (`account.updated`); record their ids and event lists; signing secrets masked. | Endpoint ids and events. |
| 27.2 | Cowork | Read-only on production: the UAT barn (`bn12`-style id from Directive 25) has `stripe_connect_account_id` unset or a non-active status; `STRIPE_LIVE_BARN_INVOICES_ENABLED` and `STRIPE_LIVE_BARN_INVOICE_ACH_ENABLED` are absent on `equine-sync-api`. | Read-back. |
| 27.3 | Founder | Signed in as the UAT barn's admin or owner on www, Billing page, "Set up payouts" (barn surface): live Express onboarding with the founder's own identity and bank, as in 25.10. | Screenshot of the eligible status. |
| 27.4 | Cowork | Within ten minutes: `account.updated` delivered on the connected-accounts endpoint, `ok`, `account_synced`; the barn's `stripe_connect_status active`. This proves the barn connect secret. | Ledger row and barn read-back. |
| 27.5 | Founder | Signed in as the same barn staff: Billing page, New invoice: bill to the UAT horse owner (`uat.owner@equine-sync.com`), horse optional, one line "B4 proof" at the smallest amount the founder will move (the minimum fee makes the owner's price amount plus $2.00; at $1.00 the owner pays $3.00), due date a week out. | Invoice id from the list. |
| 27.6 | Cowork | Read-only: the invoice row `status open`, `total` as entered, no fee fields yet; `GET /invoices/{id}/fee-preview` as the owner reads `fee_cents 200`, `buyer_price_cents` = total + 200, `net_to_barn_cents` = total, `collectable true`. | Read-back. |

## Part A: one flag, one deploy

| Step | Who | Action | Evidence |
| --- | --- | --- | --- |
| 27.7 | Cowork | Founder stop: the change list, names only: `STRIPE_LIVE_BARN_INVOICES_ENABLED=true` on `equine-sync-api`. Nothing else moves; `STRIPE_LIVE_BARN_INVOICE_ACH_ENABLED` stays absent until Part D. | The list. |
| 27.8 | Cowork | On "apply": the single-variable Render write, read back by key; no restart follows an API write. | HTTP code, changed-key list. |
| 27.9 | Session | Gated production deploy from `release/production`; readiness 200 from the new instance; Vercel status. | Deploy id, `started_at`. |

## Part B: the founder's proof (founder's card, founder's identity, founder's bank)

| Step | Who | Action | Evidence |
| --- | --- | --- | --- |
| 27.10 | Founder | Signed in as the UAT horse owner on www, owner portal, Billing card: the invoice shows Pay. Pay: the breakdown reads the barn's total, "EquineSync platform service fee $2.00", "You pay" total plus $2.00; only Card is offered. Continue; pay on Stripe's page with the founder's card. | Screenshot of the breakdown. |
| 27.11 | Cowork | Within ten minutes: invoice `status paid`, `paid_via stripe_connect`, `platform_fee_status collected`, `platform_fee_collected_cents 200`, `amount_charged_cents` = total + 200, `payment_rail card`, `pricing_version fd39-fee-inclusive`; ledger `invoice_paid` `ok`; PaymentIntent succeeded with `application_fee_amount 200` and the transfer to the barn's account; the owner's return page reads paid with the receipt. | Read-back; screenshot. |
| 27.12 | Cowork | Admin, Billing: the barn platform-fee revenue report counts one live invoice, collected 200c. | Screenshot. |
| 27.13 | Founder | As barn staff: the invoice shows paid on the Billing page. | Screenshot. |

## Part C: findings and hand-back for card

| Step | Who | Action | Evidence |
| --- | --- | --- | --- |
| 27.14 | Cowork | Hand-back: findings numbered F-27-n; the flag stays on unless a finding says otherwise; cutover 6.4 gets the flag row. | Hand-back note. |

## Part D: bank transfer on barn invoices (after Part C is clean)

| Step | Who | Action | Evidence |
| --- | --- | --- | --- |
| 27.15 | Founder | Stripe Dashboard, live: add `checkout.session.async_payment_succeeded` and `checkout.session.async_payment_failed` to the barn-invoices platform endpoint from 27.1. Sandbox: the same on the "Equine Sync sandbox" account's barn-invoices endpoint (SR-03: the sandbox staging's key belongs to, `acct_1Thn9FJLrkHFRDAg`). | Event lists after. |
| 27.16 | Cowork | Read-back of both; then the change list: `STRIPE_LIVE_BARN_INVOICE_ACH_ENABLED=true`, nothing else. On "apply", write and read back; the session deploys and names the instance. | Read-backs, deploy id. |
| 27.17 | Founder | A second invoice as in 27.5; as the owner, Pay, choose Bank transfer (at $1.00 the zero-saving rule shows the same price; at $150 it shows 2% off), Link path with the founder's own bank. | Screenshot of the chooser and the authorisation text. |
| 27.18 | Cowork | Within ten minutes: `settlement_status processing`, ledger `invoice_awaiting_settlement`, PaymentIntent processing with no `next_action` (F-26-7 on this surface). Daily until settlement: `invoice_paid` `ok`, `settlement_status settled`, fee collected. Hand-back as 27.14. | Read-backs with timestamps. |

## Boundaries

Cowork writes the two flags only on "apply", one at a time, through the single-variable endpoint. Cowork does not touch Stripe payment methods or endpoints; the founder does (27.15). No refund is part of this proof. SR-04 applies to any script touched during the directive.

## Amendment 1 (30 Sep 2026): the flag goes on before the barn's onboarding

The founder's 27.3 attempt answered "requires approval". That is the app's own gate, not Stripe: `POST /billing/connect/onboarding-link` runs `_require_live_barn_invoices_guard()` before it creates the Express account, exactly as the trainer and provider onboarding routes do, and Directive 25 turned `STRIPE_LIVE_TRAINER_PACKAGES_ENABLED` on and restarted the API (25.6 to 25.9) before the trainer onboarded (25.10). The order in this directive as first written was wrong on the session's side. Corrected order, replacing the tables above where they differ:

| Step | Who | Action | Evidence |
| --- | --- | --- | --- |
| 27.1, 27.2 | Cowork | Done 30 Sep 02:xxZ: endpoints `we_1UGQPaJLyFSImf6YpDGYEKWk` (platform: completed, account.updated) and `we_1UGZAaJLyFSImf6YTLocWVzt` (connect: account.updated); no barn holds a Connect account; both barn flags absent. | Recorded. |
| 27.7 | Cowork | Founder stop: change list, names only: `STRIPE_LIVE_BARN_INVOICES_ENABLED=true` on `equine-sync-api`. `STRIPE_LIVE_BARN_INVOICE_ACH_ENABLED` stays absent. | The list. |
| 27.8 | Cowork | On "apply": the single-variable write, read back by key. An API env write does not restart the service (F-26-2). | HTTP code, changed-key list. |
| 27.9 | Session | Restart: a Render deploy of the current `release/production` commit (123caee or later); readiness 200 from the new instance. This is the 26.12 shape, not a code promotion. | Deploy id, `started_at`. |
| 27.3 | Founder | Only after 27.9 is named: signed in as the UAT barn manager (`UAT_MANAGER_LOGIN_PRODUCTION`) on www at `/billing`, the payouts panel, "Start onboarding"; complete Stripe's Express form with the founder's own identity and bank. Never run it twice: a second Express account for the same barn is a support incident. | Screenshot of the panel state after return. |
| 27.4 | Cowork | As written. | |
| 27.5, 27.6 | Founder, Cowork | As written; the New invoice form sits below the payouts panel on the same page. | |
| 27.10 to 27.14 | | As written (Part B proof and Part C hand-back). The flag is already on, so no second change list precedes the owner's payment. | |
| Part D | | As written; the async event pair on the barn platform endpoint precedes the ACH flag. | |

The exposure created by turning the flag on before any barn has a Connect account is nil: the payment route also requires the barn's `stripe_connect_status == "active"`, so no invoice becomes payable until 27.3 completes, and only the UAT barn will complete it.

## Amendment 2 (1 Oct 2026): step 27.15 moves to Cowork by API

By the founder's instruction on 1 Oct, the four-event update on the barn-invoices platform endpoints is Cowork's by API rather than the founder's in the Dashboard, replacing the boundary line "Cowork does not touch Stripe payment methods or endpoints". Rules for the write: SR-03 account check first (`GET /v1/account` must return `acct_1Thn92JLyFSImf6Y` on the live key, `acct_1Thn9FJLrkHFRDAg` on the sandbox key); read the endpoint before writing and confirm it is the platform endpoint (`application` null, url ending `/api/webhook/stripe-barn-invoices`); one `POST /v1/webhook_endpoints/{id}` carrying all four `enabled_events[]` values (`checkout.session.completed`, `account.updated`, `checkout.session.async_payment_succeeded`, `checkout.session.async_payment_failed`) and no other field, because Stripe replaces the list on update; read back exactly four. Live endpoint `we_1UGQPaJLyFSImf6YpDGYEKWk`; the connect endpoint `we_1UGZAaJLyFSImf6YTLocWVzt` is not touched. If the live key lacks webhook write permission, the founder does the live save in the Dashboard with all four ticked at once. 27.16 onward unchanged. Also recorded: promotion 40 (`dep-dave428u01pc73edungg`, d4499db) carries F-27-4 for Cowork's re-read; F-27-6 (the reminder tick's recipients for a barn, #286) rides promotion 41.

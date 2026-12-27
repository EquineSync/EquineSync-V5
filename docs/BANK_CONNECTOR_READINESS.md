# Bank connector readiness and rail differences (FF-40-R006)

Source: `main` at `854ad6d1`, 27 December 2026. The capability matrix and the three
synthetic walkthroughs below were drafted by Reliability on #1822 (4 December 2026). Finance
agreed them the same day, on collection and settlement, with no material
discrepancy. The product answer of 1 December 2026 approves planning this work. It grants no
bank access, provider activation or collection authority.
`backend/tests/test_bank_connector_readiness.py` pins the code facts here.

## What the code has today

| Piece | On `main` | What it can establish |
| --- | --- | --- |
| Bank connector code | None. No Plaid or Stripe Financial Connections client, route, token or screen anywhere in `backend/` or `frontend/src` | Nothing about any bank connector |
| The only bank rail | Stripe Checkout's `us_bank_account` method with `verification_method: instant` (`backend/core/platform_service_fee.py`). Stripe runs the verification inside its hosted Checkout page; EquineSync requests no account-data permission and reads no account data | That Checkout offered a bank debit. Payment is recorded only as the settle rule below allows |
| Settling a Checkout payment | `backend/core/checkout_settle.py` `differences()`: the session must read `paid`, its PaymentIntent must be the session's, name the invoice, read `succeeded`, and match amount, currency and destination | A payment Stripe reports as succeeded for that exact invoice. A verified bank alone settles nothing |
| Integrations inventory | `GET /api/integrations/placeholders` (`backend/routes/backlog.py`) lists stripe, quickbooks, google_calendar, push_notifications, wearables, qr_horse_id and document_scanning. None is a bank connector | Internal preparation only |
| Prepare | `POST /api/integrations/{provider}/prepare` writes one audit row and answers `configuration_ready` for any provider name, a bank name included | That someone asked. Never a provider grant, a collection rail or an accounting sync |
| Integrations screen | `frontend/src/pages/Integrations.jsx` offers the same providers. "Record Connected" sets a status by hand | A person's note, unrelated to any real grant |

## Capability matrix

The public documentation was reviewed on 4 December 2026. For **all six rows**:
- EquineSync's contractual permission and its actual grants are **unknown**;
- provider sandbox execution is **unobserved**;
- production readiness is **unverified**.

The public column describes product coverage only. A readiness claim needs a dated,
authorized sandbox run, and separate account-specific production evidence.

| Capability | Documented geography, eligibility and evidence | What the account owner still owes |
| --- | --- | --- |
| **Plaid Auth** | US, Canada and supported European markets including the UK, subject to institution and method. Eligible checking, savings and cash management accounts by default. Bank details or an eligible processor handoff can support verification and payment setup. Collection needs an authorized payment processor and the payer's authorization | Auth entitlement and approved use, institution and account type, verification method, the actual account selection and data grant. For a processor handoff, the separately permitted partner and rail |
| **Plaid Balance** | The same markets, subject to institution and paired Plaid product. Current and, when supplied, available balances are observations at a point in time. Collection and settlement need independent evidence | Balance entitlement, the approved paired product and endpoint, the applicable consent, and an environment-labelled observation with its retrieval time |
| **Plaid Identity** | The same markets. Institution-held owner information on a supported linked account can support an ownership check. Identity Match and Identity Verification have separate terms | Identity entitlement and permitted purpose, the account and owner fields actually granted, coverage and handling terms. Separate permission for Match or any other identity product |
| **Plaid Transactions** | The same markets. Supported accounts return transaction history. Pending or posted items can support investigation and reconciliation. Invoice payment, settlement and ledger posting need separate evidence | Transactions entitlement and permitted use, selected accounts, approved history, refresh and retention, environment-specific sync behaviour, and separate authorization for accounting writes |
| **Plaid Transfer** | US only. An approved program moves money on its permitted rails. Authorization, submission, posting, settlement, available funds, returns and sweeps are different observations | An approved Transfer contract, the originator or platform role, funding account, enabled rail, direction, limits and payer mandate. Sandbox lifecycle evidence and production approval, each dated and labelled |
| **Stripe Financial Connections** | Businesses in Stripe's listed markets can link eligible US and Canadian bank accounts. Consent grants the applicable `payment_method`, `balances`, `ownership` or `transactions` permissions. A successful connection establishes that connection and that access. Collection by ACH Direct Debit or Canadian PAD needs separate eligibility and payer authorization | The exact Stripe account, business country and terms, enabled use case, linked-account eligibility, the actual permission grant and environment. For collection, the payment capability and mandate of the exact merchant or connected account |

## Three synthetic walkthroughs

Each starts from an open invoice with USD 100 due, no payment or settlement entry,
and no outbound money or sync call. These are design examples, labelled synthetic.
The quoted sentences are proposed wording: no screen shows them today, and any that
reaches a screen goes through the words card first.

| Attempt | Expected action and the missing capability | Evidence needed later |
| --- | --- | --- |
| Bank verified, Transfer unavailable: **collect by bank transfer** | Keep the synthetic verification's date, environment and masked account reference. Block collection: the fixture has no Transfer entitlement. Proposed wording: "Bank verified. Transfer is unavailable for this account." | Rail authorization and payer permission. Match the original successful debit to invoice, payee, amount and currency. Trace the same debit to its dated settlement and any return. A claimed bank deposit also needs the sweep or payout and the posted deposit, with fees and batching |
| A Cash App screenshot: **apply the receipt to the invoice** | Keep who supplied it, when, its reference and the claimed amount, as an unverified claim. Block applying it: there is no Cash App collection adapter and no recipient-side evidence. Proposed wording: "Receipt saved for review. No Cash App collection adapter is configured." | The authorized recipient's original completed transaction (id, recipient, amount, currency), an unambiguous invoice match and an approved accounting reconciliation. For settlement, the recipient's settled balance, then any claimed payout traced to the bank deposit |
| An unknown provider reply: **confirm collection, or retry** | Keep the original operation id, any provider reference, the source, time and observed status. Block both until the original attempt is reconciled. Proposed wording: "Payment outcome unknown. Reconcile the original attempt before retrying." | An authorized lookup or authenticated event for that same attempt, establishing success and matching invoice, payee, amount and currency. Settlement and any return or reversal, with one linked accounting entry. Pending, unreadable or mismatched evidence leaves the invoice open |

For all three, the state after the attempt is the same: **open, USD 100 due, no new payment or settlement entry, and no outbound money or sync call**. The verification, the unverified receipt claim or the diagnostic may be kept.

## What this does not establish

- That any provider product is enabled, granted, tested or approved for EquineSync.
- That a bank verification, a balance, a connection or an imported receipt can collect money, mark an invoice paid or prove settlement. None can.
- One switch cannot authorize a separate product, a live rail or a direct accounting sync. Each provider test or activation needs its own authority, for that product, account and environment.

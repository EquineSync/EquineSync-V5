# Trainer program agreements, invoices and authority

Updated 14 October 2026. Source authority: accepted BIL-R004–008, R041, R046–049/R067 and BA-AC008, the existing trainer agreement companion, and `FOUNDER_DECISIONS_2026-10-14.md`. This describes current source implementation and local tests; production activation and original acceptance execution remain separate.

## Accepted source and account boundaries

A program has an issuer ID separate from its host facility. An exact adult payer must accept the immutable agreement version, including its payer, horse/rider/student beneficiary, price, currency, cadence, allowance and effective period. Riders need no horse. A minor beneficiary requires the existing verified guardian relationship and payment consent checks. An intake profile, creator role, package name, checkbox or signature flag does not establish billing authority. Recorded source review does not claim a DocuSign signing ceremony.

Trainer agreements is available through authorized role navigation, page search, Billing and My bills. A pending or accepted adult party can discover the agreement independently of payment entitlement. Current read, write, payment and historical-disclosure permissions remain distinct. Account/facility/lifecycle changes clear private displays and fence late responses.

## Invoice and schedule actions

`trainer_invoice_operations` issues the exact accepted amount for one full calendar month, anchored week, one-off date or complete contractual period. Dates crossing versions or requiring unsupported proration stay held. A deterministic program/agreement/period invoice ID prevents duplicate billing. The invoice records the exact issuer, adult payer, beneficiary, accepted version/hash, original currency, trainer payee, service period and due date. Invoice commitment precedes notices; inbox creation, email provider acceptance and unknown delivery remain distinct states. A failed notification never creates a second invoice or triggers an automatic resend during receipt reconciliation.

Optional monthly schedules have separate explicit activation and current revision checks. The global `ENABLE_TRAINER_INVOICE_AUTOMATION` switch defaults to false; the existing `DISABLE_BARN_RECURRING_AUTOMATION=true` worker switch also prevents scheduled execution. Neither a deployment nor creation of a program activates a scheduled run. Every run rechecks the actor's current issuer/recurrence authority and accepted terms under the program lock. Amended, revoked or expired authority holds the run. An authorized issuer can disable the exact current schedule even when its old agreement is no longer issuable. Disabling never rewrites its source terms or previous invoices.

## Approved collection surface

The Founder decision of 14 October 2026 applies the existing trainer calculation to separate agreement invoices: 7%, $2 minimum, no cap, included in the displayed buyer price, with the existing bank-transfer discount. `trainer_agreement_invoices` is a distinct pricing surface and pays the original trainer Connect destination. It never creates prepaid package credits or pays the host barn by inference.

Every new agreement version stores its exact fee policy, service amount and fee-inclusive quote in its immutable source hash. Adult acceptance stores the corresponding disclosure hash. Issuance and checkout require that exact accepted disclosure; older ambiguous accepted versions require source review and fresh acceptance rather than a silent fee addition. Invoice cards, billing summaries and sent-invoice notices distinguish service proceeds from the full payment price. The author enters ordinary currency text; conversion to integer minor units happens only after validation on explicit submission. Valid older cents-based private drafts migrate without multiplying their amount; malformed older text remains visible for review.

The payer must review current invoice pricing and payout readiness before checkout. The exact current adult payer/guardian, program authority and original payee are rechecked at commitment. Both invoice and program claims serialize financial changes; an unknown provider result stays held. Signed trainer-webhook events use distinct agreement metadata and an independent event ledger. Exact session, amount, currency, invoice and trainer identity are required before recording settlement. Checkout completion without payment remains pending. Returned transfers record their governed fee independently from service debt. Browser redirects never establish payment success.

Live activation is gated by `STRIPE_LIVE_TRAINER_AGREEMENT_INVOICES_ENABLED`; bank transfer has a separate `STRIPE_LIVE_TRAINER_AGREEMENT_ACH_ENABLED` gate. This implementation does not enable either switch or demonstrate live provider readiness.

## Delegation, history and reconciliation

Program owners can grant, revise, revoke and regrant named financial actions to current adult staff. Prior grant versions remain immutable history; a grant cannot confer facility authority. Program locks serialize grants, agreement changes, issuance, scheduled runs, allocations and processor refunds. Durable domain proof can release only its exact request/actor/action lock after a lost response; GET receipt checks do not repeat financial effects or notices.

An append-only invoice allocation ledger records reviewed external payments, credits, refunds, returns and returned-fee resolution. Processor refunds require an exact confirmed original payment and separate preview/confirmation, including proportional fee reversal. Pending refunds are reconciled by retrieving their saved provider refund ID; no second create is sent. Legacy allocation authoring must explain the recorded source amounts and preserve the original snapshot. Unknown processor outcomes cannot be relabeled as settled bookkeeping.

Historical invoice disclosure grants a named verified adult read access to one immutable issued record. It does not change the payer, enable payment, or restore facility membership. Revocation and expiry remain separate from outstanding billing responsibility.

Legacy trainer records require explicit original payee, beneficiary, period, amount and currency evidence before reviewed association with an accepted agreement. Missing or conflicting evidence stays held. The association preserves original invoice identity, totals, currency, payee and financial records; it does not infer a ledger, reprice a historical payment or move money.

## Evidence boundaries

Focused real-Mongo and component tests cover accepted issuance, duplicate periods, current authority, independent trainer destinations, no package-credit creation, exact callback proof, ledger arithmetic, historical disclosure, pending refunds, recovery and selected concurrency failures. Local test artifacts are indexed in the Item2 finance checkpoint. All original unexecuted BILL/BA and hosted/provider acceptance cases remain **Not run**. No production rollout, provider activation, payment delivery, Founder acceptance or launch authority is implied.

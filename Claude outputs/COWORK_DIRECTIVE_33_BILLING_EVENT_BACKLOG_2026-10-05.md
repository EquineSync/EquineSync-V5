# Cowork Directive 33: the billing-event backlog (F-32-1)

Issued 5 October 2026 by the engineering session, on Cowork's billing-event
read. Standing rules SR-01 to SR-05 apply. No payloads, no customer details:
event ids, types, statuses, dates and the ids of the records they name.

## What the read found, and the cause

Twelve of 33 `billing_events` are not `ok`. For every live one-time checkout
(27 Sep, 1 Oct, 2 Oct, 5 Oct) there is a retryable `payment_intent.succeeded`
beside a permanently failed `checkout.session.completed`, each with no barn.

Stripe delivers every platform event of a subscribed type to every endpoint
subscribed to it. The subscriptions endpoint therefore also receives the
checkout session and payment intent of a barn invoice or a lesson package,
which are one-time Connect payments handled by their own endpoints. The
subscriptions handler:

- recorded the session as `metadata_missing_permanent` and answered 200;
- could not match the payment intent to a subscription, recorded
  `metadata_missing_retryable` and answered **503**, so Stripe retried it for
  up to three days.

So the working reading is: these payments were taken and reconciled on their
own surfaces, and the subscriptions ledger held refusals for events that were
never its own. Part A tests that reading event by event. It is not assumed.

The fix (the session names the promotion): a payment intent with no invoice
that carries a transfer destination or an application fee, and a checkout
session in `mode: payment`, are acknowledged with 200 and recorded as
`not_subscription_event`.

## Part A: read-only, run now

- 33.1 For each of the twelve rows: `stripe_event_id`, `event_type`,
  `processing_status`, `retry_count`, `created`, `updated_at`, `livemode`.
- 33.2 **The reconciliation test.** For each `payment_intent.succeeded` row,
  take the payment intent id from the event and find the record that owns it:
  `invoices` (`stripe_payment_intent_id`), `trainer_package_purchases`,
  `provider_invoices`. Report for each: which collection, the record's id,
  its status (`paid`, `processing`, ...), and whether its amount matches.
  **Expect every one to resolve to a paid or processing record**: the
  27 September one to the Directive 26 lesson-package purchase, 1 and
  2 October to the Directive 27 barn invoices, and 5 October to a bank
  transfer settling (the Directive 26 purchase or INV-0002). Any payment
  intent that resolves to no record is the real finding: stop and report it.
- 33.3 The two August rows (`customer.subscription.created` and `.deleted`,
  same minute): does the customer or subscription they name exist in
  `subscriptions` or `barns`? They are from the pre-cutover live proof.

## Part B: after the fix is live (the session names the commit)

- 33.4 Stripe is still retrying the 5 October event. After the deploy its
  next delivery should be answered 200 and the row should read
  `not_subscription_event`. Read the row and record it.
- 33.5 The older retryable rows are past Stripe's retry window and will not
  be redelivered. For each that 33.2 resolved to a reconciled record: on the
  founder's "apply", set `processing_status: "not_subscription_event"`,
  guarded on the current value `metadata_missing_retryable`, and append to
  `summary` the text ` · reclassified F-32-1`. One audit row per event in the
  same apply (SR-05): `action: "operator.billing_event_reclassified"`,
  `resource_type: "billing_event"`, `resource_id` the event id,
  `actor_email: "(cowork)"`, `actor_role: "(operator)"`, metadata with the
  before and after status, `finding: "F-32-1"`, and the id of the record
  that reconciled the payment. Do the same for the six
  `metadata_missing_permanent` session rows whose session is `mode: payment`.
- 33.6 The two August rows: if 33.3 finds nothing they name still exists,
  reclassify them on the same apply to `metadata_missing_permanent` (the
  created row) with `finding: "F-32-1"` and the note "pre-cutover proof
  objects no longer exist". If something does exist, report and hold.
- 33.7 Read back: no `billing_events` row in `metadata_missing_retryable` or
  `retry_502`; the admin portal's subscription health shows zero stuck in
  retry.

## Not to do

Do not replay, resend or delete any event. Do not touch any `invoices`,
purchase or subscription record: Part A only reads them.

# Cowork Directive 33, Part B (final): close out the billing-event backlog

Issued 5 October 2026 by the engineering session. This replaces Part B of
Directive 33 as first written. Finding: **F-32-1**.

**Founder decision, 5 October 2026:** "I approve recommendation to close
items out." That covers the two August rows (33.6) and is the decision this
directive carries out. Each write below still follows the usual pattern: show
the change list with before-values, hold for the founder's "apply", write,
read back.

Standing rules SR-01 to SR-05 apply. No payloads and no customer details in
any record: event ids, types, statuses, dates and record ids only. These are
hand writes, so each carries its own audit row in the same apply (SR-05).

Runs against production at `release/production` `a9a568e` (promotion 61,
deploy `dep-db1ta79srm7s73d606a0`, readiness 16:51:11Z on 5 October), which
carries the code fix: a one-time Connect payment's events are acknowledged at
the subscriptions endpoint and recorded as `not_subscription_event`.

## What Part A established

- The four retryable `payment_intent.succeeded` rows each belong to a payment
  recorded on its own surface: two barn invoices (paid) and two lesson-package
  purchases. No payment is unreconciled.
- A fifth retryable row, the 29 August `customer.subscription.created`, is a
  genuine subscription event from the pre-cutover live proof. Its
  subscription `sub_1U9uhdJLyFSImf6YeAkSrjFk` is `canceled` on Stripe and has
  no row in `subscriptions`, `barns` or `users`.
- Six `checkout.session.completed` rows are `metadata_missing_permanent`.

## 33.4 The event still inside Stripe's retry window (read only)

The 5 October event `evt_3UL3ITJLyFSImf6Y0liXqqbq`. After promotion 61 its
next delivery should be answered 200 and the row should read
`not_subscription_event`. Read the row now.

- If it already reads `not_subscription_event`: record it. It needs no write
  and is left out of 33.5.
- If it still reads `metadata_missing_retryable`: record Stripe's next
  scheduled attempt if you can see it, and include the row in 33.5. The
  guard on its before-value means a delivery that lands first simply makes
  the 33.5 write a no-op for that row; report it as skipped, not failed.

## 33.5 The one-time payment rows (write, on "apply")

**Rows:** the `payment_intent.succeeded` rows still reading
`metadata_missing_retryable` (three, or four if 33.4 has not resolved), and
those of the six `metadata_missing_permanent` `checkout.session.completed`
rows whose session is `mode: payment`. Confirm the mode of each session
before including its row; a session that is `mode: subscription` stays as it
is and is reported.

**Change, per row:**

- `processing_status` → `not_subscription_event`, guarded on the before-value
  you read (`metadata_missing_retryable` or `metadata_missing_permanent`);
- `summary` → the existing text with ` · reclassified F-32-1` appended;
- `updated_at` → the time of the write.

Nothing else on the row changes. `retry_count` is left as it is: it is the
record of what happened.

**Audit row, one per changed event, same apply:**

- `action: "operator.billing_event_reclassified"`
- `resource_type: "billing_event"`, `resource_id`: the Stripe event id
- `barn_id: "platform"`
- `actor_email: "(cowork)"`, `actor_role: "(operator)"`
- `outcome: "success"`, `ts`: the time of the write
- `metadata`: `{"directive": "33", "step": "33.5", "finding": "F-32-1",
  "fields": {"processing_status": {"before": ..., "after":
  "not_subscription_event"}}, "event_type": ..., "reconciled_by":
  {"collection": ..., "id": ...}, "evidence":
  "evidence/directive33/d33_part_a.md"}`. For a session row, `reconciled_by`
  is the record its payment intent resolved to in Part A.

## 33.6 The August subscription row (write, on "apply")

The founder has approved closing these out.

- **`customer.subscription.created`** (29 August): `processing_status` →
  `metadata_missing_permanent`, guarded on `metadata_missing_retryable`;
  `summary` with ` · reclassified F-32-1: subscription canceled on Stripe,
  no local record (pre-cutover proof)` appended; `updated_at` set.
- **`customer.subscription.deleted`** (same minute): already
  `metadata_missing_permanent`. No write. Record it as left as found.
- **Audit row** for the one changed event: as in 33.5, with
  `"step": "33.6"`, `"fields": {"processing_status": {"before":
  "metadata_missing_retryable", "after": "metadata_missing_permanent"}}`,
  and in place of `reconciled_by`:
  `"stripe_subscription": "sub_1U9uhdJLyFSImf6YeAkSrjFk",
  "stripe_status": "canceled", "local_record": "none"`.

Before writing, re-read the subscription on Stripe. If it is anything other
than `canceled`, stop and report: the decision was made on that state.

## 33.7 Read back

- No `billing_events` row reads `metadata_missing_retryable` or `retry_502`.
- Count by `processing_status` across all 33 rows, before and after.
- One audit row per changed event, and no audit row for an unchanged one.
- No row in `invoices`, `trainer_package_purchases`, `provider_invoices` or
  `subscriptions` was written.
- The admin portal's subscription health shows zero stuck in retry and zero
  failed in the last 24 hours. If either is non-zero, name the rows.
- The older purchase `tpp_987c5a67...`: its amount is in `price` (dollars)
  and `package_price_cents`; `amount_cents` exists only on newer purchases.
  Record whether it matches the 100 cents Stripe shows.

Then F-32-1 closes.

## Not to do

Do not replay, resend or delete any event. Do not modify any invoice,
purchase, subscription or Stripe object. Do not change the `(cli)` rows from
earlier directives.

## Hand-back

Append to `evidence/directive33/d33_part_a.md` as Part B: the 33.4 reading,
the change list as applied with before and after values and times, the
status counts, and the read-back.

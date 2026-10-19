# D01 independent delta-2 review

Head: `9c7a108ccfdf061668b7fa902d51ffb5c876c36c`.

**R-461-D01 is resolved. No new blocking finding in the reviewed ID persistence delta.**

`_ref_id` at `backend/routes/subscriptions_webhook_handlers.py:158-168` keeps string IDs, extracts a nonempty string `id` from expanded dictionaries, and rejects missing/malformed references as `None`. The six persistence sites at lines 741, 805, 894, 945, 1063 and 1164 all call it. The expanded Customer remains available to discount projection before persistence. `core/subscription_records.py` is unchanged; its real synchronization now receives the string ID.

## Independent reproduction

`d2_id_probe.py` passed twelve cases, covering string and expanded Customer inputs at each of the six persistence sites: checkout, subscription-created, subscription-updated bootstrap, subscription-updated existing-row, invoice upsert and failed-invoice mirror. For the four subscription paths it exercised real account synchronization, lookup by the original string customer ID and the actual billing-detail endpoint body. Every stored customer ID remained a string; no synthetic email/metadata sentinel leaked; billing detail completed normally.

The resync/bootstrap/checkout cases use the pinned Stripe 15.1.0 SDK with a custom local HTTP transport. Serialized requests carry API version `2026-04-22.dahlia` and the declared three expansions. These are local request/response integration receipts, not Stripe server acceptance. Nine helper shape controls passed. All database collections are in-memory fakes; only dunning is replaced. No provider or database network requests, staging changes, repair or backfill occurred.

Evidence: `d2_id_probe.json`, `d2_id_probe.py`, `d2_id_original_probe.py`, `d2_id_write_inventory.json`.

## Non-blocking record correction

The handoff and build record (`docs/admin_portal/evidence/P01-F/P01-F_BUILD_RECORD_2026-10-19.md:67`) claim **seven** writes and include a payment-intent mirror. There are **six** `stripe_customer_id` persistence writes in this module; payment-intent mirrors do not write that field. Update this inventory on the next substantive records touch. This does not invalidate the runtime correction or require a standalone commit.

## Unchanged boundary

The invoice/payment-intent fallback queries still read raw `obj.customer` when resolving by customer alone (`_resolve_invoice_barn`, `_h_payment_intent`); that code predates this change and subscription retrieval does not feed expanded invoice/payment-intent objects into it. No new regression is established here. Likewise, historical malformed rows are not repaired by this review or packet; the approved correction governs new/reprojected subscription writes.

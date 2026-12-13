"""FF-33-R001 PR 4: a provider invoice's exact expired session releases its hold, as barn invoices already do.

The provider checkout records the session it opens on the invoice (`provider_checkout_record`), and from then on the
projection holds the invoice ("A prior payment attempt needs confirmation.") so it is not paid twice. Until this change
nothing cleared that session: the provider webhook ignored `checkout.session.expired`, so an abandoned session held the
invoice for good. Now Stripe's expiry of exactly the recorded session, unpaid, clears the session and records the
expiry, as the barn webhook does (`routes/barn_invoice_payments.py`), and the invoice can be paid again. Any other
expiry is recorded as failed and the invoice is left as it was.

Behind FINANCE_FEATURES=provider_checkout_lookup, the provider lookup's switch (Q36 on #1714; the row's "same switch").
Switched off, the event is ignored exactly as before. Real loopback Mongo replica set (PAYER_TEST_MONGO_URL); Stripe is
always a fake that never leaves the process.
"""
from types import SimpleNamespace

import pytest

import routes.service_provider_payments as spp
from audit_test_support import capture_audit
from core.billing_projection import project_provider_invoice
from test_provider_checkout_lookup import (WEBHOOK, _checkout, _event, _expired_days_ago, _issue, _lookup, _lose_reply,
                                           run)

# What the release writes, and nothing else: as the barn webhook's expiry, less the PaymentIntent, which a provider
# invoice must not record for the release to act. It also removes `checkout_payer`, which these invoices do not record
# (payer designation is off) except where a test says so.
RELEASED = ("stripe_checkout_session_id", "settlement_status", "payment_attempt_status",
            "last_expired_checkout_session_id")
HELD = "A prior payment attempt needs confirmation."


async def _opened(c, world, rail="card"):
    """An ordinary checkout: Stripe answers, and the invoice records the session it opened."""
    world.fake.lose_reply = False
    row = await _issue(c, world)
    r = await _checkout(c, row, rail)
    assert r.status_code == 200, r.text
    session = world.fake.sessions[-1]
    assert r.json()["stripe_checkout_session_id"] == session["id"]
    return row, session


def _expiry(session, row, event_id="evt_expired", **fields):
    """Stripe's `checkout.session.expired` for this session: Stripe expires only an open session, which is unpaid."""
    session.update(status="expired")
    return _event(event_id, "checkout.session.expired", session, row,
                  **{"status": "expired", "payment_status": "unpaid", **fields})


async def _delivery(db, event_id="evt_expired"):
    row = await db.provider_billing_events.find_one({"id": event_id}, {"_id": 0})
    return row["processing_status"], row["summary"], row["resource_id"]


async def _stored(db, row):
    return await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})


@pytest.mark.parametrize("switches", ["", "checkout_lookup"], ids=["off", "barn_switch_only"])
def test_switched_off_an_expiry_is_ignored_and_the_invoice_stays_held(monkeypatch, switches):
    """The switch-off path is today's: the event is recorded as ignored, nothing is written, and the invoice stays held.
    The barn lookup's switch does not turn it on (Q36 on #1714). A delivery recorded as ignored is answered as a
    duplicate when Stripe resends it, even once the switch is on: the release acts on expiries delivered after."""
    async def check(c, world):
        db = world.db
        row, session = await _opened(c, world)
        held = await _stored(db, row)
        r = await c.post(WEBHOOK, json=_expiry(session, row))
        assert r.status_code == 200 and r.json() == {"ok": True}, r.text
        assert await _delivery(db) == ("ignored", "ignored checkout.session.expired", None)
        assert await _stored(db, row) == held
        again = await _checkout(c, row)
        assert again.status_code == 409 and HELD in again.text, again.text
        monkeypatch.setenv("FINANCE_FEATURES", "provider_checkout_lookup")
        resent = await c.post(WEBHOOK, json=_expiry(session, row))
        assert resent.json() == {"ok": True, "duplicate": True}, resent.text
        assert await _stored(db, row) == held
    run(check, monkeypatch, features=switches)


@pytest.mark.parametrize("status", ["open", "overdue"])
@pytest.mark.parametrize("rail", ["card", "bank_transfer"])
def test_the_recorded_sessions_unpaid_expiry_releases_the_invoice(monkeypatch, rail, status):
    """The release: the session cleared, the expiry recorded, as the barn webhook records it; every other field as it
    was. A bank transfer's session records `awaiting_authorization` until the payer authorises it, and Stripe expires
    it unauthorised, so that is cleared too. The invoice is then payable again, and a new checkout pays it."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row, session = await _opened(c, world, rail)
        if status == "overdue":
            await db.provider_invoices.update_one({"id": row["id"]}, {"$set": {"status": "overdue"}})
        held = await _stored(db, row)
        assert held["settlement_status"] == ("awaiting_authorization" if rail == "bank_transfer" else None)
        assert project_provider_invoice(held)["collection_hold"] in (HELD, "Payment confirmation is pending; do not "
                                                                           "pay again.")
        r = await c.post(WEBHOOK, json=_expiry(session, row))
        assert r.status_code == 200 and r.json() == {"ok": True}, r.text
        assert await _delivery(db) == ("ok", f"invoice_checkout_expired {row['id']}", row["id"])
        stored = await _stored(db, row)
        assert {k: stored.get(k) for k in RELEASED} == {
            "stripe_checkout_session_id": None, "settlement_status": None, "payment_attempt_status": "expired",
            "last_expired_checkout_session_id": session["id"]}
        assert ({k: v for k, v in stored.items() if k not in RELEASED}
                == {k: v for k, v in held.items() if k not in RELEASED})
        projection = project_provider_invoice(stored)
        assert projection["collectable"] and projection["collection_hold"] is None, projection
        if status == "overdue":  # the checkout pays an open invoice only; the projection above is what it reads
            return
        r = await _checkout(c, row, rail)
        assert r.status_code == 200, r.text
        fresh = fake.sessions[-1]
        assert fresh["id"] != session["id"] and r.json()["stripe_checkout_session_id"] == fresh["id"]
        reopened = await _stored(db, row)
        assert reopened["stripe_checkout_session_id"] == fresh["id"]
        assert [p["provider_id"] for p in reopened["financial_effects"]] == [session["id"], fresh["id"]]
        if rail == "card":
            fake.pay(fresh, "pi_fresh")
            paid = _event("evt_paid", "checkout.session.completed", fresh, row, payment_status="paid",
                          payment_intent="pi_fresh")
            assert (await c.post(WEBHOOK, json=paid)).status_code == 200
            done = await _stored(db, row)
            assert (done["status"], done["stripe_payment_intent_id"]) == ("paid", "pi_fresh")
    run(check, monkeypatch)


_REFUSED = {
    # The event: Stripe's expiry of exactly the recorded session, unpaid, for the amount and currency it was charged.
    "another_session": ("event", lambda s: {"id": "cs_another"}),
    "still_open": ("event", lambda s: {"status": "open"}),
    "complete": ("event", lambda s: {"status": "complete"}),
    "paid": ("event", lambda s: {"payment_status": "paid"}),
    "no_payment_status": ("event", lambda s: {"payment_status": None}),
    "amount_differs": ("event", lambda s: {"amount_total": s["amount_total"] + 1}),
    "amount_not_whole_cents": ("event", lambda s: {"amount_total": float(s["amount_total"])}),
    "amount_missing": ("event", lambda s: {"amount_total": None}),
    "currency_differs": ("event", lambda s: {"currency": "eur"}),
    # The invoice: open or overdue, no other change held, nothing authorised, returned, settled or paid on it.
    "change_held": ("invoice", lambda s: {"financial_effect": {"id": "fx_other", "kind": "refund",
                                                              "state": "pending"}}),
    "authorised": ("invoice", lambda s: {"settlement_status": "processing"}),
    "returned": ("invoice", lambda s: {"settlement_status": "returned"}),
    "settled": ("invoice", lambda s: {"settlement_status": "settled"}),
    "intent_recorded": ("invoice", lambda s: {"stripe_payment_intent_id": "pi_recorded"}),
    "paid_invoice": ("invoice", lambda s: {"status": "paid"}),
    "void": ("invoice", lambda s: {"status": "void"}),
    "draft": ("invoice", lambda s: {"status": "draft"}),
}


@pytest.mark.parametrize("case", sorted(_REFUSED))
def test_only_the_exact_unpaid_expiry_of_the_recorded_session_releases(monkeypatch, case):
    """Anything but the recorded session's own unpaid expiry, on an invoice holding nothing else, is recorded as failed
    for reconciliation (so a resend of it is processed again) and changes nothing, as the barn webhook answers it."""
    async def check(c, world):
        db = world.db
        row, session = await _opened(c, world)
        where, change = _REFUSED[case]
        if where == "invoice":
            await db.provider_invoices.update_one({"id": row["id"]}, {"$set": change(session)})
            event = _expiry(session, row)
        else:
            event = _expiry(session, row, **change(session))
        held = await _stored(db, row)
        r = await c.post(WEBHOOK, json=event)
        assert r.status_code == 200 and r.json() == {"ok": True}, r.text
        assert await _delivery(db) == ("failed", f"invoice_expiry_requires_reconciliation {row['id']}", row["id"])
        assert await _stored(db, row) == held
    run(check, monkeypatch)


def test_the_release_forgets_the_expired_attempts_payer(monkeypatch):
    """With payer designation on, the checkout records who opened the payment (FF-27-R010), so a returned transfer
    reaches them. A later checkout, which the release lets be made, records its own payer only while designation is on,
    so the release removes the expired attempt's: a later attempt's returned transfer never tells someone who did not
    open it (the fourth review). The expired attempt's payer is another user than the owner who opens the later one,
    seeded as the payer-side tests seed one."""
    async def check(c, world):
        monkeypatch.setenv("PROVIDER_FEATURES", "payer_designation")
        db, fake = world.db, world.fake
        row, session = await _opened(c, world, "bank_transfer")
        assert (await _stored(db, row))["checkout_payer"]["by"] == "owner"
        await db.provider_invoices.update_one({"id": row["id"]}, {"$set": {"checkout_payer": {
            "kind": "user", "id": "payer_one", "basis_ref": "seeded", "by": "payer_one"}}})
        assert (await c.post(WEBHOOK, json=_expiry(session, row))).status_code == 200
        assert await _delivery(db) == ("ok", f"invoice_checkout_expired {row['id']}", row["id"])
        released = await _stored(db, row)
        assert "checkout_payer" not in released and released["last_expired_checkout_session_id"] == session["id"]
        monkeypatch.setenv("PROVIDER_FEATURES", "")
        assert (await _checkout(c, row, "bank_transfer")).status_code == 200
        assert "checkout_payer" not in await _stored(db, row)
        later = fake.sessions[-1]
        later.update(status="complete", payment_status="unpaid", payment_intent="pi_later")
        returned = _event("evt_returned", "checkout.session.async_payment_failed", later, row,
                          payment_status="unpaid", payment_intent="pi_later")
        assert (await c.post(WEBHOOK, json=returned)).status_code == 200
        assert await _delivery(db, "evt_returned") == ("ok", f"invoice_payment_returned {row['id']}", row["id"])
        told = {n["user_id"] async for n in db.notifications.find({"event_type": "provider_invoice.payment_returned"})}
        assert told and "payer_one" not in told, told
    run(check, monkeypatch)


def test_an_expiry_for_no_provider_invoice_changes_nothing(monkeypatch):
    """Stripe sends this endpoint the platform's expiries for other surfaces too: one naming no provider invoice is
    ignored, as the endpoint's other checkout events are; one naming an invoice that does not exist is recorded as
    failed."""
    async def check(c, world):
        db = world.db
        row, session = await _opened(c, world)
        held = await _stored(db, row)
        barn = _expiry(session, row, "evt_barn", metadata={"equinesync_invoice_id": "inv_barn"})
        assert (await c.post(WEBHOOK, json=barn)).status_code == 200
        assert await _delivery(db, "evt_barn") == ("ignored", "checkout_without_invoice_metadata", None)
        gone = _expiry(session, row, "evt_gone", metadata={"provider_invoice_id": "inv_gone"})
        assert (await c.post(WEBHOOK, json=gone)).status_code == 200
        assert await _delivery(db, "evt_gone") == ("failed", "invoice_missing inv_gone", "inv_gone")
        assert await _stored(db, row) == held
    run(check, monkeypatch)


def test_an_expiry_already_applied_is_answered_as_applied_and_changes_nothing(monkeypatch):
    """A delivery whose write landed but whose record did not finish is replayed by Stripe. The invoice already records
    that session's expiry, so the replay is answered as applied and writes nothing: just after the release, once a later
    checkout has recorded a session of its own, and once that session has paid the invoice (the first review)."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row, session = await _opened(c, world)
        event = _expiry(session, row)
        assert (await c.post(WEBHOOK, json=event)).status_code == 200
        for later in ("none", "recorded", "paid"):
            if later == "recorded":
                assert (await _checkout(c, row)).status_code == 200
            if later == "paid":
                fresh = fake.sessions[-1]
                fake.pay(fresh, "pi_fresh")
                paid = _event("evt_paid", "checkout.session.completed", fresh, row, payment_status="paid",
                              payment_intent="pi_fresh")
                assert (await c.post(WEBHOOK, json=paid)).status_code == 200
            now = await _stored(db, row)
            assert now["last_expired_checkout_session_id"] == session["id"]
            assert now["stripe_checkout_session_id"] != session["id"]
            assert (now["status"] == "paid") == (later == "paid"), now
            await db.provider_billing_events.update_one({"id": "evt_expired"},
                                                        {"$set": {"processing_status": "failed"}})
            replay = await c.post(WEBHOOK, json=event)
            assert replay.status_code == 200 and replay.json() == {"ok": True}, replay.text
            assert await _delivery(db) == ("ok", f"invoice_checkout_expired {row['id']}", row["id"])
            assert await _stored(db, row) == now
    run(check, monkeypatch)


def test_an_earlier_sessions_expiry_replayed_after_a_later_ones_is_answered_failed_and_changes_nothing(monkeypatch):
    """Once a later checkout's session has expired too, the invoice records that later expiry, not the earlier one. A
    replay of the earlier session's expiry is then neither applied (it names a session the invoice no longer records)
    nor recorded as this release's: it is answered as failed and writes nothing (the third review of PR 4)."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row, first = await _opened(c, world)
        earlier = _expiry(first, row)
        assert (await c.post(WEBHOOK, json=earlier)).status_code == 200
        assert (await _checkout(c, row)).status_code == 200
        second = fake.sessions[-1]
        assert second["id"] != first["id"]
        assert (await c.post(WEBHOOK, json=_expiry(second, row, "evt_expired_later"))).status_code == 200
        assert await _delivery(db, "evt_expired_later") == ("ok", f"invoice_checkout_expired {row['id']}", row["id"])
        now = await _stored(db, row)
        assert now["last_expired_checkout_session_id"] == second["id"] and now["stripe_checkout_session_id"] is None
        assert project_provider_invoice(now)["collectable"], now
        await db.provider_billing_events.update_one({"id": "evt_expired"}, {"$set": {"processing_status": "failed"}})
        replay = await c.post(WEBHOOK, json=earlier)
        assert replay.status_code == 200, replay.text
        assert await _delivery(db) == ("failed", f"invoice_expiry_requires_reconciliation {row['id']}", row["id"])
        assert await _stored(db, row) == now
    run(check, monkeypatch)


def test_two_deliveries_of_one_expiry_at_once_are_both_answered_as_applied(monkeypatch):
    """The ledger lets a delivery still processing be delivered again, so two deliveries of one expiry can both read
    the invoice before either writes. The one whose write then matches nothing finds the expiry it carries already
    recorded and is answered as applied, not as failed (the first review)."""
    async def check(c, world):
        db = world.db
        row, session = await _opened(c, world)
        released = {"stripe_checkout_session_id": None, "settlement_status": None, "payment_attempt_status": "expired",
                    "last_expired_checkout_session_id": session["id"]}
        other_delivery = SimpleNamespace(provider_invoices=_WriteAfterRead(db.provider_invoices, released))
        obj = _expiry(session, row)["data"]["object"]
        assert (await spp.expire_provider_checkout(other_delivery, row["id"], obj)
                == ("ok", f"invoice_checkout_expired {row['id']}", row["id"]))
        stored = await _stored(db, row)
        assert {k: stored.get(k) for k in RELEASED} == released
    run(check, monkeypatch)


class _WriteAfterRead:
    """The provider invoices collection, where another write lands on the invoice just after the release reads it."""

    def __init__(self, collection, change):
        self.collection, self.change = collection, change

    async def find_one(self, *args, **kwargs):
        row = await self.collection.find_one(*args, **kwargs)
        if row is not None:
            await self.collection.update_one({"id": row["id"]}, {"$set": self.change})
        return row

    def __getattr__(self, name):
        return getattr(self.collection, name)


@pytest.mark.parametrize("change", [
    {"settlement_status": "processing", "stripe_payment_intent_id": "pi_authorised"},  # the payer authorised it
    {"financial_effect": {"id": "fx_void", "kind": "void", "state": "pending"}},  # another change claimed it
    {"status": "void"},
], ids=["authorised", "claimed", "voided"])
def test_an_invoice_that_changes_while_the_release_runs_keeps_the_change(monkeypatch, change):
    """The release writes only to the invoice as it read it (`_provider_event_scope`): a write that lands in between is
    kept, and the delivery is recorded as failed, so a resend of it is processed again against the invoice as it is
    now (the webhook answers it 200, so Stripe does not retry it by itself: the second review)."""
    async def check(c, world):
        db = world.db
        row, session = await _opened(c, world)
        racing = SimpleNamespace(provider_invoices=_WriteAfterRead(db.provider_invoices, change))
        obj = _expiry(session, row)["data"]["object"]
        status, summary, resource = await spp.expire_provider_checkout(racing, row["id"], obj)
        assert (status, summary, resource) == ("failed", f"invoice_changed_during_expiry {row['id']}", row["id"])
        stored = await _stored(db, row)
        assert {k: stored.get(k) for k in change} == change
        assert stored["stripe_checkout_session_id"] == session["id"] and "payment_attempt_status" not in stored
    run(check, monkeypatch)


@pytest.mark.parametrize("later", ["released", "checkout_after", "checkout_lost", "voided", "voided_with_claim",
                                   "overdue"])
@pytest.mark.parametrize("rail", ["card", "bank_transfer"])
def test_a_session_the_lookup_bound_is_released_by_its_expiry(monkeypatch, rail, later):
    """FF-33-R001 PR 3's bind records the session as the checkout would have, so its expiry releases the invoice the
    same way, a bank transfer's too (the first review). The bind's marker stays as the record of that lookup; a new
    checkout then pays the invoice as any other. The settle step then answers that the bound checkout was released by
    its own events, as the barn's does, never that it was not bound (the second review); but where a later checkout's
    own reply was lost and its claim is held, that checkout is not one its own events settle, and the step answers that
    another claim holds the invoice (the third review). Its answer names the expiry alone, the only write that clears
    a provider invoice's session, and an invoice voided since, a later claim held or not, is answered as void, as the
    barn's is, while an overdue one is answered as an open one (the fourth review and its follow-up)."""
    from core import checkout_settle as settle
    from test_provider_checkout_settle import _settle

    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row, rail)
        capture_audit(monkeypatch, [])
        bound = await _lookup(db, row)
        assert bound.status_code == 200 and bound.json()["verdict"] == "bound", bound.text
        assert "an expiry releases the invoice" in bound.json()["next_step"]
        session = fake.sessions[-1]
        marked = await _stored(db, row)
        assert marked["settlement_status"] == ("awaiting_authorization" if rail == "bank_transfer" else None)
        r = await c.post(WEBHOOK, json=_expiry(session, row))
        assert r.status_code == 200, r.text
        assert await _delivery(db) == ("ok", f"invoice_checkout_expired {row['id']}", row["id"])
        stored = await _stored(db, row)
        assert {k: stored.get(k) for k in RELEASED} == {
            "stripe_checkout_session_id": None, "settlement_status": None, "payment_attempt_status": "expired",
            "last_expired_checkout_session_id": session["id"]}
        assert stored["checkout_lookup_bind"] == marked["checkout_lookup_bind"]
        assert project_provider_invoice(stored)["collectable"]
        if later == "checkout_after":
            fake.lose_reply = False
            assert (await _checkout(c, row, rail)).status_code == 200
        if later in ("checkout_lost", "voided_with_claim"):
            await _lose_reply(c, world, row, rail)
            assert (await _stored(db, row))["financial_effect"]["kind"] == "checkout"
        if later in ("voided", "voided_with_claim", "overdue"):  # an admin void reads neither claim nor session
            await db.provider_invoices.update_one({"id": row["id"]}, {"$set": {
                "status": "overdue" if later == "overdue" else "void"}})
        before = await _stored(db, row)
        r = await _settle(db, row)
        void = "This invoice is void, so it is not settled here; nothing was read or changed."
        answer = {"checkout_lost": settle.other_claim("checkout"), "voided": void, "voided_with_claim": void
                  }.get(later, settle.RELEASED_BY_EXPIRY)
        assert r.status_code == 409 and r.json()["detail"] == answer, r.text
        assert "returned" not in settle.RELEASED_BY_EXPIRY
        assert await _stored(db, row) == before
    run(check, monkeypatch)


def _never_promised(step):
    """An answer for a session whose expiry is recorded as ignored: no release by an event promised, no resend asked, no limit or
    deadline named."""
    from core import invoice_checkout_lookup as shared
    assert "releases the invoice" not in step and "resend that event" not in step, step
    assert "resend its events" not in step and "resend them" not in step, step
    assert shared.RESEND_LIMIT not in step and "30 days" not in step and "settle step" not in step, step


@pytest.mark.parametrize("cause", ["switched_off", "before_deployed"])
def test_an_expired_session_whose_expiry_was_ignored_is_not_bound(monkeypatch, cause):
    """The first and second reviews of PR 4: an expiry delivered before this release was in effect (while the switch
    was off, or with it on before this release was deployed, when the webhook ignored every expiry) is recorded as
    ignored, and the ledger answers its resend as a duplicate, so it cannot release the invoice. Binding that expired
    session would leave the invoice held with no way out, Q32's reason for not binding a session expired more than 30
    days ago (`invoice_checkout_lookup`), so the lookup does not bind it: the claim stays held, where the checkout
    release step acts (FF-33-R001 PR 5), and the answer names it. A lookup again answers the same."""
    from core import provider_checkout_lookup as plookup

    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        session = fake.sessions[-1]
        await _expired_days_ago(db, row, session, days=1)
        event = _expiry(session, row)
        if cause == "before_deployed":  # the webhook as it was before this release: every expiry ignored
            await db.provider_billing_events.insert_one({
                "id": "evt_expired", "type": "checkout.session.expired", "object_id": session["id"],
                "processing_status": "ignored", "summary": "ignored checkout.session.expired", "received_at": "x"})
        else:
            assert (await c.post(WEBHOOK, json=event)).status_code == 200
            assert await _delivery(db) == ("ignored", "ignored checkout.session.expired", None)
            monkeypatch.setenv("FINANCE_FEATURES", "provider_checkout_lookup")
        held = await _stored(db, row)
        sink = []
        capture_audit(monkeypatch, sink)
        for attempt in ("first", "again"):
            r = await _lookup(db, row)
            assert r.status_code == 200, r.text
            body = r.json()
            assert (body["verdict"], body["bound"], body["bound_session"]) == (plookup.EXPIRY_IGNORED, False,
                                                                                None), body
            assert body["next_step"] == plookup.EXPIRY_IGNORED_STEP, body["next_step"]
            assert "stays held" in body["next_step"] and "release it with the checkout release step" in body["next_step"]
            _never_promised(body["next_step"])
            assert await _stored(db, row) == held
        rows = await db.billing_actions.find({"action": plookup.LEDGER_ACTION}, {"_id": 0}).to_list(10)
        assert [(x["verdict"], x["session_id"]) for x in rows] == [(plookup.EXPIRY_IGNORED, None)] * 2
        resent = await c.post(WEBHOOK, json=event)
        assert resent.json() == {"ok": True, "duplicate": True}, resent.text
        assert await _stored(db, row) == held
    run(check, monkeypatch, features="" if cause == "switched_off" else "provider_checkout_lookup")


@pytest.mark.parametrize("status", ["expired", "open"])
def test_an_expiry_ignored_during_the_bind_is_answered_held(monkeypatch, status):
    """An expiry recorded as ignored after the lookup read the session but before it read the record again (an instance
    from before this release answering meanwhile): the session is bound, and the bind's answer says the invoice stays
    held for the checkout release step (FF-33-R001 PR 5), asking for no resend. Stripe can expire a session it listed open at the read during
    the bind too, and the record then shows that it did (the third review of PR 4)."""
    from core import provider_checkout_lookup as plookup

    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        session = fake.sessions[-1]
        if status == "expired":
            await _expired_days_ago(db, row, session, days=1)
        assert session["status"] == status
        # An expired session is checked for an ignored expiry before the bind as well as after it; an open one after.
        record_at = 2 if status == "expired" else 1
        real, calls = plookup.expiry_ignored, []

        async def ignored_meanwhile(db_, session_id):
            calls.append(session_id)
            if len(calls) == record_at:
                await db_.provider_billing_events.update_one(
                    {"id": "evt_expired"}, {"$setOnInsert": {
                        "type": "checkout.session.expired", "object_id": session_id, "processing_status": "ignored",
                        "summary": "ignored checkout.session.expired", "received_at": "x"}}, upsert=True)
            return await real(db_, session_id)
        monkeypatch.setattr(plookup, "expiry_ignored", ignored_meanwhile)
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        step = r.json()["next_step"]
        said = ("Stripe reports it expired. " if status == "expired" else
                "Stripe listed it open, but has since expired it unpaid. ")
        assert step == "The session is recorded on the invoice. " + said + plookup.IGNORED_EXPIRY, step
        _never_promised(step)
        assert len(calls) == record_at
        # Asked about again, the same invoice is answered the same way: held, with no resend asked.
        again = await _lookup(db, row)
        assert again.status_code == 409, again.text
        assert again.json()["detail"]["next_step"] == "Stripe expired this session unpaid. " + plookup.IGNORED_EXPIRY
    run(check, monkeypatch)


def test_a_bound_sessions_expiry_ignored_later_is_answered_held(monkeypatch):
    """A session the lookup bound while it was open, whose expiry then came while the release was not in effect (the
    switch turned off again, or an instance from before this release still answering): a lookup again finds that
    expiry recorded as ignored and says the invoice stays held for the checkout release step (FF-33-R001 PR 5), asking
    for no resend."""
    from core import provider_checkout_lookup as plookup

    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        capture_audit(monkeypatch, [])
        bound = await _lookup(db, row)
        assert bound.status_code == 200 and bound.json()["verdict"] == "bound", bound.text
        session = fake.sessions[-1]
        monkeypatch.setenv("FINANCE_FEATURES", "")
        event = _expiry(session, row)
        assert (await c.post(WEBHOOK, json=event)).status_code == 200
        assert await _delivery(db) == ("ignored", "ignored checkout.session.expired", None)
        monkeypatch.setenv("FINANCE_FEATURES", "provider_checkout_lookup")
        held = await _stored(db, row)
        again = await _lookup(db, row)
        assert again.status_code == 409, again.text
        detail = again.json()["detail"]
        assert detail["code"] == "already_bound_by_lookup" and detail["events_to_resend"] == [], detail
        step = detail["next_step"]
        assert step == "Stripe expired this session unpaid. " + plookup.IGNORED_EXPIRY, step
        assert "stays held" in step and "release it with the checkout release step (FF-33-R001 PR 5" in step
        _never_promised(step)
        assert await _stored(db, row) == held
        assert project_provider_invoice(held)["collection_hold"] == HELD
    run(check, monkeypatch)


@pytest.mark.parametrize("where", ["before_the_bind", "after_the_bind", "lookup_again"])
def test_a_webhook_record_that_cannot_be_read_is_never_taken_for_none_ignored(monkeypatch, where):
    """The second review: the record is read for an ignored expiry at three points. Before binding an expired session,
    a failure answers 503 and writes nothing (the lookup is run again). After the bind, and on a lookup again, the
    answer says the record could not be read and what a resend of an ignored expiry does."""
    from core import provider_checkout_lookup as plookup

    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        session = fake.sessions[-1]
        await _expired_days_ago(db, row, session, days=1)
        capture_audit(monkeypatch, [])
        real = plookup.expiry_ignored
        calls = []

        async def failing(db_, session_id):
            calls.append(session_id)
            if (where == "before_the_bind" and len(calls) == 1) or (where == "after_the_bind" and len(calls) == 2) \
                    or where == "lookup_again" and len(calls) == 3:
                raise RuntimeError("webhook record unreadable")
            return await real(db_, session_id)
        monkeypatch.setattr(plookup, "expiry_ignored", failing)
        held = await _stored(db, row)
        r = await _lookup(db, row)
        if where == "before_the_bind":
            assert r.status_code == 503 and r.json()["detail"] == plookup.RECORD_UNREADABLE, r.text
            assert await _stored(db, row) == held and await db.billing_actions.count_documents({}) == 0
            return
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        if where == "after_the_bind":
            body = r.json()
            assert body["events_to_resend"] is None and "could not be read" in body["next_step"], body
            assert plookup.IGNORED_UNREAD in body["next_step"], body["next_step"]
            return
        again = await _lookup(db, row)
        assert again.status_code == 409, again.text
        detail = again.json()["detail"]
        assert detail["events_to_resend"] is None and "could not be read" in detail["next_step"], detail
        assert plookup.IGNORED_UNREAD in detail["next_step"], detail["next_step"]
    run(check, monkeypatch)


def test_only_this_sessions_ignored_expiry_counts(monkeypatch):
    """The second review: the record is read for this session's own expiry recorded as ignored. Another session's
    ignored expiry, or another event of this session recorded as ignored, does not stop the bind."""
    from core import provider_checkout_lookup as plookup

    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        session = fake.sessions[-1]
        await _expired_days_ago(db, row, session, days=1)
        await db.provider_billing_events.insert_many([
            {"id": "evt_other_session", "type": "checkout.session.expired", "object_id": "cs_other",
             "processing_status": "ignored", "received_at": "x"},
            {"id": "evt_other_type", "type": "checkout.session.async_payment_failed", "object_id": session["id"],
             "processing_status": "ignored", "received_at": "x"},
            {"id": "evt_not_ignored", "type": "checkout.session.expired", "object_id": session["id"],
             "processing_status": "ok", "received_at": "x"}])
        assert not await plookup.expiry_ignored(db, session["id"])
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        assert plookup.IGNORED_EXPIRY not in r.json()["next_step"]
    run(check, monkeypatch)


def test_an_expiry_delivered_before_the_bind_releases_the_invoice_when_resent(monkeypatch):
    """An expiry that arrives while the lost reply's claim is held matches no recorded session, so it is recorded as
    failed. The lookup then binds that expired session, lists the delivery as not applied, and asks for it to be resent;
    resent, it releases the invoice."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        session = fake.sessions[-1]
        await _expired_days_ago(db, row, session, days=1)
        held = await _stored(db, row)
        assert "last_expired_checkout_session_id" not in held
        event = _expiry(session, row)
        assert (await c.post(WEBHOOK, json=event)).status_code == 200
        assert await _delivery(db) == ("failed", f"invoice_expiry_requires_reconciliation {row['id']}", row["id"])
        assert await _stored(db, row) == held
        capture_audit(monkeypatch, [])
        bound = await _lookup(db, row)
        assert bound.status_code == 200, bound.text
        body = bound.json()
        assert body["verdict"] == "bound" and [e["id"] for e in body["events_to_resend"]] == ["evt_expired"]
        assert "resend them from Stripe" in body["next_step"] and "evt_expired" in body["next_step"]
        resent = await c.post(WEBHOOK, json=event)
        assert resent.status_code == 200 and resent.json() == {"ok": True}, resent.text
        assert await _delivery(db) == ("ok", f"invoice_checkout_expired {row['id']}", row["id"])
        stored = await _stored(db, row)
        assert stored["stripe_checkout_session_id"] is None
        assert stored["last_expired_checkout_session_id"] == session["id"]
        assert project_provider_invoice(stored)["collectable"]
    run(check, monkeypatch)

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
# invoice must not record for the release to act.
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
    "change_held": ("invoice", lambda s: {"financial_effect": {"id": "fx_other", "kind": "refund", "state": "pending"}}),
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
    for reconciliation (so Stripe may replay it) and changes nothing, as the barn webhook answers it."""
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
    that session's expiry, so the replay is answered as applied and writes nothing, also once a later checkout has
    recorded a session of its own."""
    async def check(c, world):
        db = world.db
        row, session = await _opened(c, world)
        event = _expiry(session, row)
        assert (await c.post(WEBHOOK, json=event)).status_code == 200
        released = await _stored(db, row)
        assert released["last_expired_checkout_session_id"] == session["id"]
        for _ in range(2):
            await db.provider_billing_events.update_one({"id": "evt_expired"}, {"$set": {"processing_status": "failed"}})
            replay = await c.post(WEBHOOK, json=event)
            assert replay.status_code == 200 and replay.json() == {"ok": True}, replay.text
            assert await _delivery(db) == ("ok", f"invoice_checkout_expired {row['id']}", row["id"])
            assert await _stored(db, row) == released
            if released.get("stripe_checkout_session_id") is None:  # a later checkout records its own session
                assert (await _checkout(c, row)).status_code == 200
                released = await _stored(db, row)
                assert released["stripe_checkout_session_id"] not in (None, session["id"])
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
    kept, and the delivery is recorded as failed, so Stripe may replay it against the invoice as it is now."""
    async def check(c, world):
        db = world.db
        row, session = await _opened(c, world)
        racing = SimpleNamespace(provider_invoices=_WriteAfterRead(db.provider_invoices, change))
        status, summary, resource = await spp.expire_provider_checkout(racing, row["id"], _expiry(session, row)["data"]["object"])
        assert (status, summary, resource) == ("failed", f"invoice_changed_during_expiry {row['id']}", row["id"])
        stored = await _stored(db, row)
        assert {k: stored.get(k) for k in change} == change
        assert stored["stripe_checkout_session_id"] == session["id"] and "payment_attempt_status" not in stored
    run(check, monkeypatch)


def test_a_session_the_lookup_bound_is_released_by_its_expiry(monkeypatch):
    """FF-33-R001 PR 3's bind records the session as the checkout would have, so its expiry releases the invoice the
    same way. The bind's marker stays as the record of that lookup; a new checkout then pays the invoice as any other."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        capture_audit(monkeypatch, [])
        bound = await _lookup(db, row)
        assert bound.status_code == 200 and bound.json()["verdict"] == "bound", bound.text
        assert "an expiry releases the invoice" in bound.json()["next_step"]
        session = fake.sessions[-1]
        marked = await _stored(db, row)
        r = await c.post(WEBHOOK, json=_expiry(session, row))
        assert r.status_code == 200, r.text
        assert await _delivery(db) == ("ok", f"invoice_checkout_expired {row['id']}", row["id"])
        stored = await _stored(db, row)
        assert stored["stripe_checkout_session_id"] is None and stored["payment_attempt_status"] == "expired"
        assert stored["checkout_lookup_bind"] == marked["checkout_lookup_bind"]
        fake.lose_reply = False
        assert (await _checkout(c, row)).status_code == 200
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
        assert (stored["stripe_checkout_session_id"], stored["last_expired_checkout_session_id"]) == (None, session["id"])
        assert project_provider_invoice(stored)["collectable"]
    run(check, monkeypatch)

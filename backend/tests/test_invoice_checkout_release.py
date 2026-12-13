"""FF-33-R001 PR 5 (Q4 on #1670): a barn invoice's checkout hold is released on a complete negative answer from Stripe.

The barn half of the release (the provider half is `test_provider_checkout_release.py`, whose docstring gives the
rulings). A held claim whose Stripe reply was lost is released when Stripe's list of the attempt's window, read to its
end, holds no session for the invoice that can still take a payment (none, or only sessions it expired unpaid, such as
one past the 30 days to resend, `expired_past_resend`). A recorded session, bound by the lookup or recorded by an ordinary
checkout, is released when Stripe reports it expired and unpaid and no delivery of its events is still being
processed, by the barn webhook's own rule for an expiry (`expiry_applies`), and what that expiry writes. Behind
FINANCE_FEATURES=checkout_lookup.

Real loopback Mongo (PAYER_TEST_MONGO_URL); Stripe is always a fake that never leaves the process.
"""
import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone

import pymongo
import pytest
import stripe

from audit_test_support import capture_audit
from core.invoice_checkout_lookup import window as stripe_window
from privileged_session_support import proven_verdict
from test_designated_adult_payers import scenario
from test_invoice_checkout_lookup import (BILLING_ADMIN, _admin, _checkout, _event, _hooks, _lookup, _lose_reply,
                                         _paid_events, _setup)
from test_invoice_checkout_settle import _Paid, _settle

RELEASE = "/api/admin/billing/invoices/{}/checkout-release"
WEBHOOK = "/api/webhook/stripe-barn-invoices"
CHECKOUT_URL = "https://checkout.stripe.com/c/test"  # the URL the fake gives every session it makes
AUDIT = "admin.billing.invoice.checkout_release"
LEDGER = "invoice.checkout_release"
REASON = {"reason": "Stripe holds no payment for this attempt; the payer needs to pay again"}
RELEASE_STEP = "the checkout release step (FF-33-R001 PR 5, Q4 on #1670)"
# What a recorded session's release writes on the invoice, as the barn webhook's expiry writes it, with the claim.
EXPIRY_FIELDS = ("stripe_checkout_session_id", "stripe_payment_intent_id", "settlement_status",
                 "payment_attempt_status", "last_expired_checkout_session_id", "financial_command")


# A lost reply's claim is released only once its attempt's window in Stripe's list has closed (an hour after it
# started): until then a session its checkout request made may still appear (the first review of PR 5). Each case runs
# the release on a clock an hour ahead of the claim's start, so its window has closed; the cases about an open window
# set the clock back.
WINDOW_OPEN = "the last second it covers has not passed, so a session its checkout request made may still appear"
AN_HOUR_ON = timedelta(hours=1)


@pytest.fixture(autouse=True)
def _window_closed(monkeypatch):
    monkeypatch.setattr("core.checkout_release.now", lambda: datetime.now(timezone.utc) + AN_HOUR_ON)


def test_the_release_clock_is_the_utc_wall_clock(monkeypatch):
    """The clock the cases set (`_window_closed`) is, unset, the UTC wall clock."""
    monkeypatch.undo()
    from core import checkout_release
    before = datetime.now(timezone.utc)
    read = checkout_release.now()
    assert read.tzinfo is not None and before <= read <= datetime.now(timezone.utc), read


class _Stripe(_Paid):
    """The settle tests' fake (sessions readable by id), and something that can land while the sessions are listed."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.while_list = None
        self.checkout.sessions.list = self._list_while

    def _list_while(self, params=None, options=None):
        meanwhile, self.while_list = self.while_list, None
        if meanwhile:
            meanwhile()
        return self._list(params, options)


async def _release(db, row, body=REASON, user=None):
    async with _admin(db, user) as admin:
        return await admin.post(RELEASE.format(row["id"]), json=body)


async def _stored(db, row):
    return await db.invoices.find_one({"id": row["id"]}, {"_id": 0})


async def _receipts(db, row):
    return await db.invoice_financial_commands.find({"invoice_id": row["id"]}).sort("started_at", 1).to_list(20)


async def _rows(db):
    return await db.billing_actions.find({"action": LEDGER}, {"_id": 0}).to_list(20)


def _outcomes(sink):
    return [a for a in sink if a["action"] == AUDIT]


def _expire(session, *, days=0):
    session.update(status="expired", payment_status="unpaid", expires_at=int(time.time()) - days * 86400 - 60)


async def _delivery(db, session, status, event_id="evt_recorded"):
    await db.barn_invoice_billing_events.insert_one({
        "id": event_id, "type": "checkout.session.expired", "object_id": session["id"], "processing_status": status,
        "received_at": "2026-12-01T00:00:00+00:00", "summary": f"{status} expiry"})


async def _payable_again(c, db, row, fake, rail):
    fake.lose_reply, fake.make_session = False, True
    r = await _checkout(c, row, rail)
    assert r.status_code == 200, r.text
    fresh = fake.sessions[-1]
    # The payer is offered the replacement session (CodeRabbit round 2 on #1928).
    assert (r.json()["stripe_checkout_session_id"], r.json()["url"]) == (fresh["id"], CHECKOUT_URL), r.text
    stored = await _stored(db, row)
    assert (stored["stripe_checkout_session_id"], stored["payment_rail"]) == (fresh["id"], rail)
    assert (stored["financial_command"]["state"], stored["financial_command"]["session_id"]) == (
        "provider_pending", fresh["id"])
    return fresh


@pytest.mark.parametrize("switches", ["", "provider_checkout_lookup"], ids=["off", "provider_switch_only"])
def test_switched_off_the_release_is_absent_and_the_invoice_stays_held(monkeypatch, switches):
    async def check(c, db, actors, actor):
        fake = _Stripe(make_session=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, features=switches, db=db)
        await _lose_reply(c, db, row)
        held = await _stored(db, row)
        capture_audit(monkeypatch, [])
        r = await _release(db, row)
        assert r.status_code == 404, r.text
        assert fake.list_calls == [] and await _stored(db, row) == held and await _rows(db) == []
    asyncio.run(scenario(check, monkeypatch))


def test_only_platform_billing_authority_with_a_step_up_and_a_reason(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe(make_session=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        held = await _stored(db, row)
        capture_audit(monkeypatch, [])
        support = {"id": "support-1", "platform_role": "support_admin", "role": "admin", "barn_id": "barn"}
        for who in (support, {**actors["issuer"]}):
            assert (await _release(db, row, user=who)).status_code == 403, who
        stale = {**BILLING_ADMIN, "_privileged_session": proven_verdict(step_up=False)}
        r = await _release(db, row, user=stale)
        assert r.status_code == 403 and "Step-up verification required" in r.text, r.text
        assert (await _release(db, row, body={})).status_code == 422
        assert (await _release(db, row, body={"reason": "x"})).status_code == 422
        assert fake.list_calls == [] and await _stored(db, row) == held
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("rail, again", [("card", "bank_transfer"), ("bank_transfer", "card")])
def test_a_lost_reply_stripe_has_no_session_for_is_released_and_paid_on_the_other_rail(monkeypatch, rail, again):
    """The claim and its receipt are released together with the release's row; nothing else on the invoice changes.
    The payer can then pay again, here on the other rail."""
    async def check(c, db, actors, actor):
        fake = _Stripe(make_session=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row, rail)
        held = await _stored(db, row)
        command = held["financial_command"]
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _release(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["verdict"], body["released"], body["hold"], body["session_id"], body["sessions"]) == (
            "released", True, "claim", None, [])
        stored = await _stored(db, row)
        assert stored["financial_command"] is None
        assert ({k: v for k, v in stored.items() if k != "financial_command"}
                == {k: v for k, v in held.items() if k != "financial_command"})
        [receipt] = await _receipts(db, row)
        assert (receipt["_id"], receipt["state"], receipt["released_by"]) == (
            command["id"], "released", body["action"]["release_id"])
        assert "session_id" not in receipt
        [entry] = await _rows(db)
        assert entry == body["action"]
        assert (entry["invoice_id"], entry["hold"], entry["command_id"], entry["session_id"], entry["sessions_seen"],
                entry["reason"]) == (row["id"], "claim", command["id"], None, [], REASON["reason"])
        assert [(a["outcome"], a["metadata"]["verdict"]) for a in _outcomes(sink)] == [("success", "released")]
        fresh = await _payable_again(c, db, row, fake, again)
        replacement = (await _stored(db, row))["financial_command"]["id"]
        # The payer completes the replacement on the other rail: its own events settle the invoice and its new claim
        # (CodeRabbit round 2 on #1928).
        fresh.update(status="complete", payment_status="paid", payment_intent="pi_again")
        async with _hooks(db) as hooks:
            for event in _paid_events(fresh, row, again, intent="pi_again"):
                assert (await hooks.post(WEBHOOK, json=event)).status_code == 200
        paid = await _stored(db, row)
        assert (paid["status"], paid["financial_command"]) == ("paid", None), paid
        assert [(kept["_id"], kept["state"]) for kept in await _receipts(db, row)] == [
            (command["id"], "released"), (replacement, "settled")]
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("days", [2, 40], ids=["recent", "past_resend"])
def test_a_lost_reply_whose_every_session_stripe_expired_unpaid_is_released(monkeypatch, days):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        session = fake.sessions[-1]
        _expire(session, days=days)
        capture_audit(monkeypatch, [])
        if days > 30:
            looked = await _lookup(db, row)
            assert looked.json()["verdict"] == "expired_past_resend", looked.text
            assert RELEASE_STEP in looked.json()["next_step"] and "not available yet" not in looked.json()["next_step"]
        r = await _release(db, row)
        assert r.status_code == 200, r.text
        assert [s["id"] for s in r.json()["sessions"]] == [session["id"]]
        assert (await _stored(db, row))["financial_command"] is None
        await _payable_again(c, db, row, fake, "card")
    asyncio.run(scenario(check, monkeypatch))


_STILL_PAYABLE = {
    "open": (lambda fake, s: None, "session_open"),
    "paid": (lambda fake, s: fake.pay(s), "session_complete"),
    "bank_transfer_complete": (lambda fake, s: s.update(status="complete", payment_status="unpaid"),
                               "session_complete"),
}


@pytest.mark.parametrize("case", sorted(_STILL_PAYABLE))
def test_a_lost_reply_whose_session_can_still_pay_is_not_released(monkeypatch, case):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        make, reason = _STILL_PAYABLE[case]
        make(fake, fake.sessions[-1])
        held, receipts = await _stored(db, row), await _receipts(db, row)
        capture_audit(monkeypatch, [])
        r = await _release(db, row)
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert (detail["verdict"], detail["released"], detail["reason"]) == ("held", False, reason), detail
        assert await _stored(db, row) == held and await _receipts(db, row) == receipts and await _rows(db) == []
    asyncio.run(scenario(check, monkeypatch))


def test_an_unread_or_incomplete_stripe_list_releases_nothing(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe(make_session=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        held = await _stored(db, row)
        capture_audit(monkeypatch, [])
        fake.list_error = stripe.APIConnectionError("down")
        r = await _release(db, row)
        assert r.status_code == 502 and "nothing was changed" in r.json()["detail"], r.text
        fake.list_error = None
        later = int(time.time()) + 60
        for n in range(1001):
            fake.add(amount_total=1, created=later, metadata={"equinesync_invoice_id": f"inv_other_{n}"})
        r = await _release(db, row)
        assert r.status_code == 409 and r.json()["detail"]["reason"] == "list_incomplete", r.text
        assert await _stored(db, row) == held and await _rows(db) == []
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("record", ["never_delivered", "failed"])
@pytest.mark.parametrize("rail, again", [("card", "bank_transfer"), ("bank_transfer", "card")])
def test_a_recorded_session_stripe_expired_unpaid_is_released_as_its_expiry_would(monkeypatch, record, rail, again):
    """An ordinary checkout's session Stripe expired unpaid, whose expiry was recorded failed or never delivered: the
    release writes what the barn webhook's expiry writes (the session cleared, its expiry recorded, the claim and its
    receipt released as `expired`), and nothing else. The payer can pay again on the other rail; the old session's
    expiry delivered afterwards changes nothing."""
    async def check(c, db, actors, actor):
        fake = _Stripe(lose_reply=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        assert (await _checkout(c, row, rail)).status_code == 200
        session = fake.sessions[-1]
        _expire(session, days=31)
        if record == "failed":
            await _delivery(db, session, "failed")
        held = await _stored(db, row)
        command = held["financial_command"]
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _release(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["verdict"], body["hold"], body["session_id"]) == ("released", "session", session["id"])
        stored = await _stored(db, row)
        assert {k: stored.get(k) for k in EXPIRY_FIELDS} == {
            "stripe_checkout_session_id": None, "stripe_payment_intent_id": None, "settlement_status": None,
            "payment_attempt_status": "expired", "last_expired_checkout_session_id": session["id"],
            "financial_command": None}
        assert ({k: v for k, v in stored.items() if k not in EXPIRY_FIELDS}
                == {k: v for k, v in held.items() if k not in EXPIRY_FIELDS})
        [receipt] = await _receipts(db, row)
        assert (receipt["_id"], receipt["state"], receipt["session_id"], receipt["released_by"]) == (
            command["id"], "expired", session["id"], body["action"]["release_id"])
        [entry] = await _rows(db)
        assert (entry["hold"], entry["session_id"], entry["command_id"]) == ("session", session["id"], command["id"])
        assert [(a["outcome"], a["metadata"]["verdict"]) for a in _outcomes(sink)] == [("success", "released")]
        fresh = await _payable_again(c, db, row, fake, again)
        async with _hooks(db) as hooks:
            late = await hooks.post(WEBHOOK, json=_event("evt_late", "checkout.session.expired", session, row,
                                                         status="expired", payment_status="unpaid"))
        assert late.status_code == 200, late.text
        assert (await _stored(db, row))["stripe_checkout_session_id"] == fresh["id"]
        # Its expiry already applied, by the release: recorded as applied, not as one needing reconciliation (the
        # first review of PR 5).
        recorded = await db.barn_invoice_billing_events.find_one({"id": "evt_late"}, {"_id": 0})
        assert (recorded["processing_status"], recorded["summary"]) == (
            "ok", f"invoice_checkout_expired {row['id']}"), recorded
    asyncio.run(scenario(check, monkeypatch))


def test_after_a_release_another_sessions_expiry_is_still_recorded_for_reconciliation(monkeypatch):
    """Only the expiry the release applied is answered as applied: an expiry of a session the invoice never recorded is
    recorded for reconciliation, as before, and writes nothing."""
    async def check(c, db, actors, actor):
        fake = _Stripe(lose_reply=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        assert (await _checkout(c, row)).status_code == 200
        _expire(fake.sessions[-1], days=31)
        capture_audit(monkeypatch, [])
        assert (await _release(db, row)).status_code == 200
        released = await _stored(db, row)
        stranger = {"id": "cs_never_recorded", "amount_total": fake.sessions[-1]["amount_total"]}
        async with _hooks(db) as hooks:
            late = await hooks.post(WEBHOOK, json=_event("evt_stranger", "checkout.session.expired", stranger, row,
                                                         status="expired", payment_status="unpaid"))
        assert late.status_code == 200, late.text
        recorded = await db.barn_invoice_billing_events.find_one({"id": "evt_stranger"}, {"_id": 0})
        assert (recorded["processing_status"], recorded["summary"]) == (
            "failed", f"invoice_expiry_requires_reconciliation {row['id']}"), recorded
        assert await _stored(db, row) == released
    asyncio.run(scenario(check, monkeypatch))


def test_switched_off_a_late_expiry_after_a_release_is_answered_as_before(monkeypatch):
    """With the barn switch off, the webhook's answer to an expiry the release already applied is unchanged: one that no
    longer matches the invoice is recorded for reconciliation and writes nothing."""
    async def check(c, db, actors, actor):
        fake = _Stripe(lose_reply=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        assert (await _checkout(c, row)).status_code == 200
        session = fake.sessions[-1]
        _expire(session, days=31)
        capture_audit(monkeypatch, [])
        assert (await _release(db, row)).status_code == 200
        released = await _stored(db, row)
        monkeypatch.setenv("FINANCE_FEATURES", "")
        async with _hooks(db) as hooks:
            late = await hooks.post(WEBHOOK, json=_event("evt_late", "checkout.session.expired", session, row,
                                                         status="expired", payment_status="unpaid"))
        assert late.status_code == 200, late.text
        recorded = await db.barn_invoice_billing_events.find_one({"id": "evt_late"}, {"_id": 0})
        assert (recorded["processing_status"], recorded["summary"]) == (
            "failed", f"invoice_expiry_requires_reconciliation {row['id']}"), recorded
        assert await _stored(db, row) == released
    asyncio.run(scenario(check, monkeypatch))


# After a release, each state in which the invoice does not simply record the expiry it applied, or the delivery is not
# of a session expired unpaid: (the change to the invoice, the fields of the delivered session). The webhook answers
# each as it did before PR 5 (the second review of PR 5: `expiry_already_applied` checks each).
_NOT_APPLIED = {
    "invoice_holds_the_session": (lambda s: {"status": "void", "stripe_checkout_session_id": s["id"]}, {}),
    "claim_holds_the_session": (lambda s: {"status": "void", "financial_command": {
        "id": "cmd_half_released", "kind": "checkout", "state": "provider_pending", "session_id": s["id"]}}, {}),
    "program_bound": (lambda s: {"issuer_kind": "trainer_program"}, {}),
    "paid": (lambda s: {}, {"payment_status": "paid"}),
    "not_expired": (lambda s: {}, {"status": "open"}),
}


@pytest.mark.parametrize("case", sorted(_NOT_APPLIED))
def test_a_late_expiry_the_invoice_does_not_record_as_applied_is_recorded_for_reconciliation(monkeypatch, case):
    """A delivery of the session's expiry after a release is answered applied only while the invoice records that
    expiry and holds nothing of the session, on an invoice that is not program-bound, for a session expired unpaid.
    Otherwise it is recorded for reconciliation, as before, and writes nothing."""
    async def check(c, db, actors, actor):
        fake = _Stripe(lose_reply=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        assert (await _checkout(c, row)).status_code == 200
        session = fake.sessions[-1]
        _expire(session, days=31)
        capture_audit(monkeypatch, [])
        assert (await _release(db, row)).status_code == 200
        change, fields = _NOT_APPLIED[case]
        if change(session):
            await db.invoices.update_one({"id": row["id"]}, {"$set": change(session)})
        before = await _stored(db, row)
        assert before["last_expired_checkout_session_id"] == session["id"], before
        async with _hooks(db) as hooks:
            late = await hooks.post(WEBHOOK, json=_event("evt_late", "checkout.session.expired", session, row, **{
                "status": "expired", "payment_status": "unpaid", **fields}))
        assert late.status_code == 200, late.text
        recorded = await db.barn_invoice_billing_events.find_one({"id": "evt_late"}, {"_id": 0})
        assert (recorded["processing_status"], recorded["summary"]) == (
            "failed", f"invoice_expiry_requires_reconciliation {row['id']}"), recorded
        assert await _stored(db, row) == before
    asyncio.run(scenario(check, monkeypatch))


class _WrittenAfterRead:
    """The invoices collection the barn webhook is given, where another write (the invoice as `meanwhile`) lands just
    after the webhook reads the invoice and before the webhook writes; it counts the webhook's reads (the second and
    third reviews of PR 5)."""

    def __init__(self, collection, meanwhile):
        self.collection, self.meanwhile, self.reads = collection, meanwhile, 0

    async def find_one(self, *args, **kwargs):
        self.reads += 1
        row = await self.collection.find_one(*args, **kwargs)
        meanwhile, self.meanwhile = self.meanwhile, None
        if row is not None and meanwhile is not None:
            await self.collection.replace_one({"id": meanwhile["id"]}, meanwhile)
        return row

    def __getattr__(self, name):
        return getattr(self.collection, name)


class _WebhookDb:
    """The database the barn webhook is given: its invoices as above, everything else the test's own."""

    def __init__(self, db, invoices):
        self._db, self.invoices = db, invoices

    def __getattr__(self, name):
        return getattr(self._db, name)

    def __getitem__(self, name):
        return self._db[name]


_APPLIED, _CHANGED = ("ok", "invoice_checkout_expired {}"), ("failed", "invoice_changed_during_expiry {}")


# What lands between the webhook's read and its write: (the switch, what lands, the answer, the webhook's reads).
_MEANWHILE = {
    "on-released": ("checkout_lookup", "released", _APPLIED, 2),
    "off-released": ("", "released", _CHANGED, 1),
    # Voided while it still holds the session: nothing applied this expiry.
    "on-voided": ("checkout_lookup", "voided", _CHANGED, 2),
    # Another delivery of this expiry wrote its fields but has not released the claim, which still holds the session.
    "on-half_applied": ("checkout_lookup", "half_applied", _CHANGED, 2),
}


@pytest.mark.parametrize("case", list(_MEANWHILE))
def test_a_write_that_lands_while_the_expiry_is_being_applied_is_answered_by_what_it_wrote(monkeypatch, case):
    """Another write lands between the webhook's read of the invoice and its write, so the webhook's write matches
    nothing. With the barn switch on the webhook reads the invoice again: one that now records this expiry and holds
    nothing of the session (the release wrote it) is answered applied, as the provider webhook answers it; anything else
    (a void while it holds the session, another delivery's expiry whose claim is still held) is answered as before.
    Switched off, the answer is as before with no second read. Either way the webhook writes nothing."""
    async def check(c, db, actors, actor):
        switches, lands, recorded, reads = _MEANWHILE[case]
        fake = _Stripe(lose_reply=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        assert (await _checkout(c, row)).status_code == 200
        session = fake.sessions[-1]
        _expire(session, days=31)
        held = await _stored(db, row)
        capture_audit(monkeypatch, [])
        if lands == "released":
            assert (await _release(db, row)).status_code == 200
            meanwhile = await _stored(db, row)
            await db.invoices.replace_one({"id": row["id"]}, held)   # as the webhook reads it, before the release's write
        elif lands == "voided":
            meanwhile = {**held, "status": "void"}
        else:
            meanwhile = {**held, "stripe_checkout_session_id": None, "stripe_payment_intent_id": None,
                         "settlement_status": None, "payment_attempt_status": "expired",
                         "last_expired_checkout_session_id": session["id"]}
        assert meanwhile["financial_command"] is None or meanwhile["financial_command"]["session_id"] == session["id"]
        monkeypatch.setenv("FINANCE_FEATURES", switches)
        invoices = _WrittenAfterRead(db.invoices, meanwhile)
        async with _hooks(_WebhookDb(db, invoices)) as hooks:
            late = await hooks.post(WEBHOOK, json=_event("evt_late", "checkout.session.expired", session, row,
                                                         status="expired", payment_status="unpaid"))
        assert late.status_code == 200, late.text
        stored = await db.barn_invoice_billing_events.find_one({"id": "evt_late"}, {"_id": 0})
        assert (stored["processing_status"], stored["summary"]) == (recorded[0], recorded[1].format(row["id"])), stored
        assert invoices.reads == reads
        assert await _stored(db, row) == meanwhile
    asyncio.run(scenario(check, monkeypatch))


def test_a_recorded_session_whose_delivery_is_being_processed_is_not_released(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe(lose_reply=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        assert (await _checkout(c, row)).status_code == 200
        session = fake.sessions[-1]
        _expire(session)
        await _delivery(db, session, "processing")
        held = await _stored(db, row)
        capture_audit(monkeypatch, [])
        r = await _release(db, row)
        assert r.status_code == 409 and r.json()["detail"]["reason"] == "delivery_processing", r.text
        assert await _stored(db, row) == held and await _rows(db) == []
    asyncio.run(scenario(check, monkeypatch))


_NOT_EXPIRED_UNPAID = {
    **_STILL_PAYABLE,
    # Expired, but not reported unpaid: Stripe's state is not the negative answer the release needs (D-04).
    "expired_not_unpaid": (lambda fake, s: s.update(status="expired", payment_status="no_payment_required"),
                           "session_unknown"),
}


@pytest.mark.parametrize("case", sorted(_NOT_EXPIRED_UNPAID))
def test_a_recorded_session_stripe_does_not_report_expired_unpaid_is_not_released(monkeypatch, case):
    async def check(c, db, actors, actor):
        fake = _Stripe(lose_reply=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        assert (await _checkout(c, row)).status_code == 200
        make, reason = _NOT_EXPIRED_UNPAID[case]
        make(fake, fake.sessions[-1])
        held = await _stored(db, row)
        capture_audit(monkeypatch, [])
        r = await _release(db, row)
        assert r.status_code == 409 and r.json()["detail"]["reason"] == reason, r.text
        assert await _stored(db, row) == held and await _rows(db) == []
    asyncio.run(scenario(check, monkeypatch))


def test_a_session_the_lookup_bound_is_released_once_stripe_expired_it(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        session = fake.sessions[-1]
        capture_audit(monkeypatch, [])
        bound = await _lookup(db, row)
        assert bound.status_code == 200 and bound.json()["verdict"] == "bound", bound.text
        _expire(session, days=31)
        r = await _release(db, row)
        assert r.status_code == 200 and (r.json()["hold"], r.json()["session_id"]) == ("session", session["id"]), r.text
        [receipt] = await _receipts(db, row)
        assert receipt["state"] == "expired" and receipt["bound_by_lookup"]
        # The settle step, asked afterwards, names the release among what ended the bound checkout (the first review).
        settled = await _settle(db, row)
        assert settled.status_code == 409 and 'or the checkout release step (FF-33-R001 PR 5, Q4 on #1670) did once Stripe had expired it unpaid' in settled.text, settled.text
        await _payable_again(c, db, row, fake, "bank_transfer")
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("hold", ["claim", "claim_receipt", "session", "session_expired"])
def test_an_invoice_that_changes_while_stripe_is_read_is_not_released(monkeypatch, hold):
    """The release is conditioned on the invoice and its claim receipt as read before Stripe was asked. `claim_receipt`:
    the checkout's late reply records its session on the receipt, which it writes first, while Stripe is listed.
    `session_expired`: the session's expiry delivery makes its first write (the invoice's fields, before its claim is
    released) while Stripe is read. The refused outcome records the invoice's hold and its claim receipt as they are
    now, not as they were read (CodeRabbit round 2 on #1928, and its review)."""
    async def check(c, db, actors, actor):
        recorded = hold.startswith("session")
        fake = _Stripe(make_session=recorded, lose_reply=not recorded)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        if not recorded:
            await _lose_reply(c, db, row)
        else:
            # A bank transfer's session records `awaiting_authorization` until it is authorised.
            assert (await _checkout(c, row, "bank_transfer" if hold == "session" else "card")).status_code == 200
            _expire(fake.sessions[-1])
        command_id = (await _stored(db, row))["financial_command"]["id"]
        session_id = fake.sessions[-1]["id"] if recorded else None

        def lands():
            import os
            client = pymongo.MongoClient(os.environ["PAYER_TEST_MONGO_URL"], directConnection=True)
            try:
                if hold == "claim_receipt":
                    client[db.name].invoice_financial_commands.update_one(
                        {"_id": command_id}, {"$set": {"state": "provider_pending", "session_id": "cs_late"}})
                elif hold == "session_expired":  # the webhook expiry's first write, before it releases the claim
                    client[db.name].invoices.update_one({"id": row["id"]}, {"$set": {
                        "stripe_checkout_session_id": None, "stripe_payment_intent_id": None,
                        "settlement_status": None, "payment_attempt_status": "expired",
                        "last_expired_checkout_session_id": session_id}})
                else:
                    client[db.name].invoices.update_one({"id": row["id"]}, {"$inc": {"financial_revision": 1}})
            finally:
                client.close()
        if not recorded:
            fake.while_list = lands
        else:
            fake.while_read = lands
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _release(db, row)
        assert r.status_code == 409 and r.json()["detail"]["reason"] == "changed_during_read", r.text
        stored = await _stored(db, row)
        assert stored["financial_command"] is not None and await _rows(db) == []
        [outcome] = _outcomes(sink)
        assert (outcome["outcome"], outcome["metadata"]["verdict"]) == ("refused", "changed_during_read")
        assert outcome["metadata"]["before"]["session_id"] == session_id
        claim_state = "provider_pending" if recorded else "processing"
        assert outcome["metadata"]["after"] == {
            "status": "open", "command_state": claim_state, "command_session_id": session_id,
            "session_id": None if hold == "session_expired" else session_id,
            "settlement_status": "awaiting_authorization" if hold == "session" else None,
            "receipt_state": "provider_pending" if hold == "claim_receipt" else claim_state,
            "receipt_session_id": "cs_late" if hold == "claim_receipt" else session_id}, outcome["metadata"]
    asyncio.run(scenario(check, monkeypatch))


def test_a_refused_release_whose_invoice_cannot_be_read_again_records_its_hold_not_read(monkeypatch):
    """The refused outcome reads the invoice again for its hold; when it cannot, the hold is recorded `not_read`, and
    the refusal and its words stand (CodeRabbit round 2 on #1928). The read itself fails here, once the release's
    write has been refused (its review)."""
    async def check(c, db, actors, actor):
        fake = _Stripe(make_session=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)

        def lands():
            import os
            client = pymongo.MongoClient(os.environ["PAYER_TEST_MONGO_URL"], directConnection=True)
            try:
                client[db.name].invoices.update_one({"id": row["id"]}, {"$inc": {"financial_revision": 1}})
            finally:
                client.close()
        fake.while_list = lands
        from motor.motor_asyncio import AsyncIOMotorCollection

        from core import checkout_release
        write, refused = checkout_release._write, []

        async def noting(db_, apply):
            written = await write(db_, apply)
            refused.append(written is None)
            return written
        monkeypatch.setattr(checkout_release, "_write", noting)
        find_one = AsyncIOMotorCollection.find_one

        def unreadable(self, *args, **kwargs):
            if refused and self.name == "invoices":
                raise pymongo.errors.AutoReconnect("the invoice could not be read")
            return find_one(self, *args, **kwargs)
        monkeypatch.setattr(AsyncIOMotorCollection, "find_one", unreadable)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _release(db, row)
        assert refused == [True], refused
        assert r.status_code == 409 and r.json()["detail"]["reason"] == "changed_during_read", r.text
        assert r.json()["detail"]["next_step"] == checkout_release.CHANGED, r.text
        [outcome] = _outcomes(sink)
        assert outcome["outcome"] == "refused" and outcome["metadata"]["after"] == dict.fromkeys(
            ("status", "command_state", "command_session_id", "session_id", "settlement_status", "receipt_state",
             "receipt_session_id"), "not_read"), outcome
    asyncio.run(scenario(check, monkeypatch))


def test_an_invoice_with_no_hold_has_nothing_to_release_and_a_release_is_not_repeated(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe(make_session=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        capture_audit(monkeypatch, [])
        r = await _release(db, row)
        assert r.status_code == 409 and "nothing to release" in r.json()["detail"], r.text
        await _lose_reply(c, db, row)
        assert (await _release(db, row)).status_code == 200
        again = await _release(db, row)
        assert again.status_code == 409 and "nothing to release" in again.json()["detail"], again.text
        assert len(await _rows(db)) == 1
    asyncio.run(scenario(check, monkeypatch))


REFUSED_UNREAD = {
    "not_held": "This invoice is not held by a checkout; there is nothing to release.",
    "credit_command": "This invoice is held by another change, not a checkout; there is nothing to release.",
    "trainer_program": "Trainer program invoices use their own payee adapter",
    "unknown": "Invoice not found",
    "pending_without_session": "neither waiting on a lost Stripe reply nor recording its session",
    "too_young": WINDOW_OPEN + "; nothing was read or released",
    "window_open": WINDOW_OPEN + "; nothing was read or released",
    "half_written": "the checkout stopped between its two writes, so no webhook can finish it. The checkout release "
                    "step does not cover that",
    "receipt_moved": "claim receipt is missing or has moved on; nothing was read or released",
    "receipt_missing": "claim receipt is missing or has moved on; nothing was read or released",
    "receipt_of_another_invoice": "claim receipt is missing or has moved on; nothing was read or released",
    "session_receipt_settled": "claim receipt is missing or has moved on; nothing was read or released",
    "session_receipt_of_another_session": "claim receipt is missing or has moved on; nothing was read or released",
    # A session recorded with no claim holds only an open or overdue invoice (CodeRabbit on #1928), and only while the
    # payer has not authorised its payment: a payment authorised, settled or returned is not the checkout's to release
    # (`billing_projection`), and Stripe expires only a session never completed (the review of CodeRabbit round 1).
    "no_claim_paid": "This invoice is not held by a checkout; there is nothing to release.",
    "no_claim_authorised": "This invoice is not held by a checkout; there is nothing to release.",
    "no_claim_settled": "This invoice is not held by a checkout; there is nothing to release.",
    "no_claim_returned": "This invoice is not held by a checkout; there is nothing to release.",
    "no_claim_payment_pending": "This invoice is not held by a checkout; there is nothing to release.",
}

_NO_CLAIM = {"no_claim_paid": {"status": "paid"}, "no_claim_authorised": {"settlement_status": "processing"},
             "no_claim_settled": {"settlement_status": "settled"}, "no_claim_returned": {"settlement_status": "returned"},
             "no_claim_payment_pending": {"payment_pending": True}}


@pytest.mark.parametrize("case", list(REFUSED_UNREAD))
def test_a_hold_the_release_does_not_cover_is_refused_before_stripe_is_read(monkeypatch, case):
    """Each is answered from the stored invoice and its claim receipt alone: Stripe is neither listed nor read, and
    nothing is written."""
    async def check(c, db, actors, actor):
        fake = _Stripe(lose_reply=not case.startswith(("session_", "no_claim")))
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        if case in _NO_CLAIM:
            assert (await _checkout(c, row)).status_code == 200
            _expire(fake.sessions[-1])
            await db.invoices.update_one({"id": row["id"]}, {"$set": {"financial_command": None, **_NO_CLAIM[case]}})
        elif case == "credit_command":
            await db.invoices.update_one({"id": row["id"]}, {"$set": {"financial_command": {
                "id": "cmd_x", "kind": "credit", "state": "processing"}}})
        elif case.startswith("session_"):
            assert (await _checkout(c, row)).status_code == 200
            _expire(fake.sessions[-1])
            command_id = (await _stored(db, row))["financial_command"]["id"]
            change = ({"state": "settled"} if case == "session_receipt_settled" else {"session_id": "cs_other"})
            await db.invoice_financial_commands.update_one({"_id": command_id}, {"$set": change})
        elif case != "not_held" and case != "unknown":
            await _lose_reply(c, db, row, age_minutes=0 if case == "too_young" else 6)
            if case in ("too_young", "window_open"):
                monkeypatch.setattr("core.checkout_release.now", lambda: datetime.now(timezone.utc))
            command_id = (await _stored(db, row))["financial_command"]["id"]
            if case == "trainer_program":
                await db.invoices.update_one({"id": row["id"]}, {"$set": {"issuer_kind": "trainer_program"}})
            elif case == "pending_without_session":
                await db.invoices.update_one({"id": row["id"]}, {"$set": {"financial_command.state": "provider_pending"}})
            elif case == "half_written":
                await db.invoices.update_one({"id": row["id"]}, {"$set": {
                    "stripe_checkout_session_id": fake.sessions[-1]["id"]}})
            elif case == "receipt_moved":
                await db.invoice_financial_commands.update_one({"_id": command_id}, {"$set": {"state": "rejected"}})
            elif case == "receipt_missing":
                await db.invoice_financial_commands.delete_one({"_id": command_id})
            elif case == "receipt_of_another_invoice":
                await db.invoice_financial_commands.update_one({"_id": command_id},
                                                               {"$set": {"invoice_id": "inv_other"}})
        held, receipts = await _stored(db, row), await _receipts(db, row)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _release(db, {"id": "inv_missing"} if case == "unknown" else row)
        assert r.status_code == (404 if case == "unknown" else 409), r.text
        assert REFUSED_UNREAD[case] in r.text, r.text
        if case == "half_written":
            detail = r.json()["detail"]
            assert (detail["reason"], detail["hold"], detail["released"]) == ("half_written", "claim", False), detail
            assert "This lookup" not in detail["next_step"], detail
            assert detail["next_step"].endswith("Nothing was released and the invoice stays held."), detail
        assert fake.list_calls == [] and fake.reads == []
        assert await _stored(db, row) == held and await _receipts(db, row) == receipts and await _rows(db) == []
        assert _outcomes(sink) == []
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("started_at", ["2026-12-01T10:00:00+00:00", "2026-12-01T10:00:00.700000+00:00",
                                        "2026-12-01T12:00:00.700000+02:00", "2026-12-01T10:00:00.700000"],
                         ids=["whole_second", "fraction", "another_zone", "no_zone"])
def test_the_window_of_a_literal_start_closes_at_the_second_after_its_last_listed_second(started_at):
    """Literal starts (the third review of PR 5): Stripe's list for each ends with the second 11:00:00 UTC, which it
    takes in whole, so a release is refused until 11:00:01 UTC, named with its date, and not refused from then."""
    from core.checkout_release import window_open
    opens = datetime(2026, 12, 1, 11, 0, 1, tzinfo=timezone.utc)
    refused = window_open(started_at, opens - timedelta(microseconds=1))
    assert refused and WINDOW_OPEN in refused, refused
    assert refused.endswith("Run the release again at or after 2026-12-01 11:00:01 UTC."), refused
    assert window_open(started_at, opens) is None


@pytest.mark.parametrize("instant", ["in_the_last_second_listed", "the_next_second"])
def test_the_window_closes_once_the_last_second_stripe_lists_has_passed(monkeypatch, instant):
    """Stripe's list takes in every session created up to its last second (`created[lte]`) and up to the end of that
    second, so the window closes one second after it: a release in that second is refused and names, with its date,
    when it may run; from the next second the window does not refuse it (the second review of PR 5)."""
    async def check(c, db, actors, actor):
        fake = _Stripe(make_session=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row, age_minutes=6)
        held = await _stored(db, row)
        _, lte = stripe_window(held["financial_command"]["started_at"])
        opens = datetime.fromtimestamp(lte + 1, tz=timezone.utc)
        at = opens - timedelta(microseconds=1) if instant == "in_the_last_second_listed" else opens
        monkeypatch.setattr("core.checkout_release.now", lambda: at)
        capture_audit(monkeypatch, [])
        r = await _release(db, row)
        if instant == "in_the_last_second_listed":
            assert r.status_code == 409, r.text
            assert WINDOW_OPEN in r.text, r.text
            assert f"Run the release again at or after {opens:%Y-%m-%d %H:%M:%S} UTC." in r.text, r.text
            assert fake.list_calls == [] and await _stored(db, row) == held and await _rows(db) == []
        else:
            assert r.status_code == 200, r.text
            assert r.json()["verdict"] == "released", r.text
    asyncio.run(scenario(check, monkeypatch))


# With the release's switch on, a barn checkout asks Stripe for its session only within 45 minutes of taking its claim
# (CodeRabbit on #1928): the checks it runs after the claim can be slow, and a release waits only until the attempt's
# window has closed, so a session asked for later could be created after the last second Stripe lists for it.
CHECKOUT_LATE = "This payment took too long to start, so it was stopped before Stripe was asked; nothing was charged."
UNBOUND = "The payment session could not be recorded on this invoice, so it is not offered"
_LATE = timedelta(minutes=45, seconds=1)


def test_a_checkout_asks_stripe_only_before_45_minutes_from_its_claim():
    from core.checkout_release import checkout_in_time
    start = "2026-12-01T10:00:00.700000+00:00"
    limit = datetime(2026, 12, 1, 10, 45, 0, 700000, tzinfo=timezone.utc)
    assert checkout_in_time(start, limit - timedelta(seconds=1))
    assert not checkout_in_time(start, limit)
    assert not checkout_in_time(start, limit + timedelta(seconds=1))
    # A start with no zone is read as UTC, as the window reads it (`invoice_checkout_lookup.window`).
    assert checkout_in_time("2026-12-01T10:00:00.700000", limit - timedelta(seconds=1))
    assert not checkout_in_time("2026-12-01T10:00:00.700000", limit)


def test_a_session_asked_for_in_time_is_created_inside_the_attempts_window():
    """From the latest instant a checkout may ask Stripe, with the ten minutes of clock difference the window's start
    allows, its one request (`core/stripe_client.py` sets no retries) has more than four minutes to reach Stripe before
    the last second Stripe lists for the attempt (the review of CodeRabbit round 1)."""
    from core.checkout_release import ASK_STRIPE_WITHIN
    for start in ("2026-12-01T10:00:00+00:00", "2026-12-01T10:00:00.999999+00:00"):
        _, lte = stripe_window(start)
        latest = datetime.fromisoformat(start) + ASK_STRIPE_WITHIN + timedelta(minutes=10)
        assert lte - latest.timestamp() > 4 * 60, (start, latest)


@pytest.mark.parametrize("switches", ["checkout_lookup", ""], ids=["on", "off"])
def test_a_checkout_too_slow_to_ask_stripe_in_time_is_stopped_before_it_does(monkeypatch, switches):
    """Its claim is 45 minutes old once its own checks are done. With the release's switch on, it is stopped before
    Stripe is asked and its claim released as rejected, as its other refusals before Stripe are, so the payer can pay
    again. Switched off, it asks Stripe as before."""
    async def check(c, db, actors, actor):
        fake = _Stripe(lose_reply=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, features=switches, db=db)
        monkeypatch.setattr("core.checkout_release.checkout_clock", lambda: datetime.now(timezone.utc) + _LATE)
        r = await _checkout(c, row)
        if not switches:
            assert r.status_code == 200 and len(fake.created) == 1, r.text
            return
        assert r.status_code == 409 and CHECKOUT_LATE in r.text, r.text
        assert fake.created == []
        stored = await _stored(db, row)
        assert stored["financial_command"] is None and not stored.get("stripe_checkout_session_id"), stored
        [receipt] = await _receipts(db, row)
        assert receipt["state"] == "rejected"
        monkeypatch.setattr("core.checkout_release.checkout_clock", lambda: datetime.now(timezone.utc))
        assert (await _checkout(c, row)).status_code == 200 and len(fake.created) == 1
    asyncio.run(scenario(check, monkeypatch))


def test_a_release_that_lands_while_a_checkouts_checks_stall_is_not_undone(monkeypatch):
    """The checks a checkout runs after taking its claim stall past the attempt's window, and meanwhile a release, with
    no session in Stripe's list, releases the claim. The checkout is then stopped before Stripe is asked, so it makes no
    session, and the claim's receipt stays as the release left it (CodeRabbit on #1928)."""
    from routes import billing
    from test_invoice_checkout_lookup import _age
    real = billing.br.require_personal
    released = []

    async def check(c, db, actors, actor):
        fake = _Stripe(lose_reply=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)

        async def stalls(*args, **kwargs):
            stored = await _stored(db, row)
            if stored.get("financial_command") and not released:  # the re-check after the claim
                await _age(db, row, minutes=6)
                r = await _release(db, row)
                assert r.status_code == 200 and r.json()["hold"] == "claim", r.text
                released.append(r.json()["action"]["release_id"])
            return await real(*args, **kwargs)
        monkeypatch.setattr(billing.br, "require_personal", stalls)
        monkeypatch.setattr("core.checkout_release.checkout_clock", lambda: datetime.now(timezone.utc) + _LATE)
        capture_audit(monkeypatch, [])
        r = await _checkout(c, row)
        assert r.status_code == 409 and CHECKOUT_LATE in r.text, r.text
        assert released and fake.created == []
        stored = await _stored(db, row)
        assert stored["financial_command"] is None and not stored.get("stripe_checkout_session_id"), stored
        [receipt] = await _receipts(db, row)
        assert (receipt["state"], receipt["released_by"]) == ("released", released[0])
        assert len(await _rows(db)) == 1
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("switches", ["checkout_lookup", ""], ids=["on", "off"])
def test_a_checkout_whose_claim_is_gone_once_its_session_is_made_offers_no_url(monkeypatch, caplog, switches):
    """The claim is released while Stripe makes the session (not by the release, which lists a session asked for in
    time, but by anything that could). With the release's switch on, the checkout does not offer that session's URL: it
    is not recorded on the invoice, the receipt stays as it was left, and the session it leaves is logged with its claim
    (the review of CodeRabbit round 1). Switched off, it answers as before."""
    caplog.set_level(logging.WARNING, logger="equinesync.billing")
    claims = []

    async def check(c, db, actors, actor):
        fake = _Stripe(lose_reply=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, features=switches, db=db)
        create = fake._create

        def released_meanwhile(params, options=None):
            import os
            client = pymongo.MongoClient(os.environ["PAYER_TEST_MONGO_URL"], directConnection=True)
            try:
                command = client[db.name].invoices.find_one({"id": row["id"]})["financial_command"]
                claims.append(command["id"])
                client[db.name].invoices.update_one({"id": row["id"]}, {"$set": {"financial_command": None}})
                client[db.name].invoice_financial_commands.update_one({"_id": command["id"]},
                                                                      {"$set": {"state": "released"}})
            finally:
                client.close()
            return create(params, options)
        fake.checkout.sessions.create = released_meanwhile
        r = await _checkout(c, row)
        assert len(fake.created) == 1
        if not switches:
            assert r.status_code == 200 and r.json()["url"], r.text
            return
        assert r.status_code == 409 and UNBOUND in r.text and "checkout.stripe.com" not in r.text, r.text
        stored = await _stored(db, row)
        assert stored["financial_command"] is None and not stored.get("stripe_checkout_session_id"), stored
        [receipt] = await _receipts(db, row)
        assert receipt["state"] == "released" and "session_id" not in receipt, receipt
        [logged] = [rec for rec in caplog.records if rec.name == "equinesync.billing" and rec.levelno == logging.WARNING
                    and fake.sessions[-1]["id"] in rec.getMessage()]
        assert claims[0] in logged.getMessage() and row["id"] in logged.getMessage(), logged.getMessage()
    asyncio.run(scenario(check, monkeypatch))
    if not switches:
        assert not [rec for rec in caplog.records if rec.name == "equinesync.billing" and rec.levelno >= logging.WARNING
                    and "not recorded" in rec.getMessage()]


@pytest.mark.parametrize("status, rail", [("open", "card"), ("overdue", "card"), ("open", "bank_transfer")],
                         ids=["open", "overdue", "bank_transfer_not_authorised"])
def test_a_session_recorded_with_no_claim_is_released_as_its_expiry_would(monkeypatch, status, rail):
    """An open or overdue invoice can record its checkout's session with no claim, as invoices did before claims were
    kept: the invoice is held by it (`billing_projection`) and the barn webhook's expiry accepts that shape
    (`webhook_matches`). A bank transfer's session records `awaiting_authorization` until the payer authorises it, and
    Stripe can still expire it. While Stripe reports the session open nothing is released or written; once Stripe
    reports it expired unpaid, the release writes what that expiry writes, with no claim or receipt to release
    (CodeRabbit on #1928)."""
    async def check(c, db, actors, actor):
        fake = _Stripe(lose_reply=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        assert (await _checkout(c, row, rail)).status_code == 200
        session = fake.sessions[-1]
        await db.invoices.update_one({"id": row["id"]}, {"$set": {"financial_command": None, "status": status}})
        assert (await _stored(db, row))["settlement_status"] == (
            "awaiting_authorization" if rail == "bank_transfer" else None)
        receipts = await _receipts(db, row)
        held = await _stored(db, row)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _release(db, row)
        assert r.status_code == 409, r.text
        assert (r.json()["detail"]["reason"], r.json()["detail"]["hold"]) == ("session_open", "session"), r.text
        assert await _stored(db, row) == held and await _receipts(db, row) == receipts and await _rows(db) == []
        _expire(session)
        r = await _release(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["verdict"], body["hold"], body["session_id"]) == ("released", "session", session["id"])
        # No claim froze an attempt to compare the session with, so nothing is shown as differing from one.
        assert [(s["id"], s["differs"]) for s in body["sessions"]] == [(session["id"], [])]
        stored = await _stored(db, row)
        assert (stored["stripe_checkout_session_id"], stored["payment_attempt_status"],
                stored["last_expired_checkout_session_id"], stored["financial_command"]) == (
            None, "expired", session["id"], None)
        assert ({k: v for k, v in stored.items() if k not in EXPIRY_FIELDS}
                == {k: v for k, v in held.items() if k not in EXPIRY_FIELDS})
        assert await _receipts(db, row) == receipts
        [entry] = await _rows(db)
        assert (entry["hold"], entry["command_id"], entry["session_id"]) == ("session", None, session["id"])
        [outcome] = _outcomes(sink)
        assert (outcome["outcome"], outcome["metadata"]["verdict"]) == ("success", "released")
        assert outcome["metadata"]["after"] == {"command_state": None, "session_id": None, "receipt_state": None}
        await _payable_again(c, db, row, fake, "card")
    asyncio.run(scenario(check, monkeypatch))


_RULE_REFUSES = {
    "void": {"status": "void"},
    "another_session_recorded": {"stripe_checkout_session_id": "cs_another"},
}


@pytest.mark.parametrize("case", sorted(_RULE_REFUSES))
def test_a_recorded_session_the_expirys_own_rule_refuses_is_not_released(monkeypatch, case):
    """Stripe reports the session expired unpaid, but the barn webhook's rule for its expiry (`expiry_applies`) does not
    accept the invoice as it is: nothing is written."""
    async def check(c, db, actors, actor):
        fake = _Stripe(lose_reply=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        assert (await _checkout(c, row)).status_code == 200
        _expire(fake.sessions[-1])
        await db.invoices.update_one({"id": row["id"]}, {"$set": _RULE_REFUSES[case]})
        held, receipts = await _stored(db, row), await _receipts(db, row)
        capture_audit(monkeypatch, [])
        r = await _release(db, row)
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert (detail["reason"], detail["hold"]) == ("not_releasable", "session"), detail
        assert "needs manual reconciliation" in detail["next_step"], detail
        assert await _stored(db, row) == held and await _receipts(db, row) == receipts and await _rows(db) == []
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("stopped", ["before_the_receipt", "after_the_receipt"])
def test_an_expiry_whose_release_of_the_claim_stopped_part_way_is_released(monkeypatch, stopped):
    """The barn webhook's expiry clears the session and records its expiry, and the release of the claim that follows
    stops part way (before its receipt is written, or after), so the delivery is recorded failed. Once Stripe can no
    longer resend it, the release finishes what that expiry started: the claim released and its receipt `expired`."""
    from core import invoice_financial_commands as commands
    real, failures = commands.finish_webhook, []

    async def stops(db_, invoice, obj, *, state):
        if not failures and state == "expired":
            failures.append(1)
            if stopped == "after_the_receipt":
                await db_[commands.COLLECTION].update_one({"_id": invoice["financial_command"]["id"]},
                                                          {"$set": {"state": state}})
            raise RuntimeError("connection reset during the release")
        return await real(db_, invoice, obj, state=state)

    async def check(c, db, actors, actor):
        fake = _Stripe(lose_reply=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        assert (await _checkout(c, row)).status_code == 200
        session = fake.sessions[-1]
        command = (await _stored(db, row))["financial_command"]
        monkeypatch.setattr(commands, "finish_webhook", stops)
        async with _hooks(db) as hooks:
            failed = await hooks.post(WEBHOOK, json=_event("evt_expired", "checkout.session.expired", session, row,
                                                           status="expired", payment_status="unpaid"))
        assert failed.status_code == 500, failed.text
        monkeypatch.setattr(commands, "finish_webhook", real)
        half = await _stored(db, row)
        assert half["financial_command"] is not None and half["stripe_checkout_session_id"] is None
        assert half["last_expired_checkout_session_id"] == session["id"]
        _expire(session, days=31)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _release(db, row)
        assert r.status_code == 200, r.text
        assert (r.json()["hold"], r.json()["session_id"]) == ("session", session["id"])
        stored = await _stored(db, row)
        assert stored["financial_command"] is None
        assert ({k: v for k, v in stored.items() if k != "financial_command"}
                == {k: v for k, v in half.items() if k != "financial_command"})
        [receipt] = await _receipts(db, row)
        assert (receipt["_id"], receipt["state"], receipt["released_by"]) == (
            command["id"], "expired", r.json()["action"]["release_id"])
        assert [(a["outcome"], a["metadata"]["verdict"]) for a in _outcomes(sink)] == [("success", "released")]
        await _payable_again(c, db, row, fake, "card")
    asyncio.run(scenario(check, monkeypatch))


def test_a_recorded_session_stripe_cannot_read_releases_nothing(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe(lose_reply=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        assert (await _checkout(c, row)).status_code == 200
        _expire(fake.sessions[-1])
        held = await _stored(db, row)
        fake.read_error = stripe.APIConnectionError("down")
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _release(db, row)
        assert r.status_code == 502 and "nothing was changed" in r.json()["detail"], r.text
        assert await _stored(db, row) == held and await _rows(db) == [] and _outcomes(sink) == []
    asyncio.run(scenario(check, monkeypatch))


def test_a_webhook_record_that_cannot_be_read_releases_nothing(monkeypatch):
    """Whether a delivery of the session's events is still being processed is not known: 503, nothing written."""
    async def check(c, db, actors, actor):
        fake = _Stripe(lose_reply=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        assert (await _checkout(c, row)).status_code == 200
        _expire(fake.sessions[-1])
        held = await _stored(db, row)

        async def unreadable(*_a, **_k):
            raise pymongo.errors.ServerSelectionTimeoutError("record unreachable")
        monkeypatch.setattr("core.checkout_release.delivery_processing", unreadable)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _release(db, row)
        assert r.status_code == 503 and "could not be read" in r.json()["detail"], r.text
        assert "Nothing was released" in r.json()["detail"], r.text
        assert await _stored(db, row) == held and await _rows(db) == [] and _outcomes(sink) == []
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("hold", ["claim", "session"])
def test_a_release_whose_write_cannot_be_confirmed_is_answered_uncertain(monkeypatch, hold):
    """The transaction raises: the answer says it is written whole or not at all, and the audit outcome is uncertain."""
    async def check(c, db, actors, actor):
        fake = _Stripe(make_session=hold == "session", lose_reply=hold == "claim")
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        if hold == "claim":
            await _lose_reply(c, db, row)
        else:
            assert (await _checkout(c, row)).status_code == 200
            _expire(fake.sessions[-1])
        held = await _stored(db, row)

        async def lost(*_a, **_k):
            raise pymongo.errors.AutoReconnect("the commit's reply was lost")
        monkeypatch.setattr("core.checkout_release._write", lost)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _release(db, row)
        assert r.status_code == 500 and "written whole or not at all" in r.json()["detail"], r.text
        assert await _stored(db, row) == held and await _rows(db) == []
        [outcome] = _outcomes(sink)
        assert outcome["outcome"] == "uncertain"
        # The answer names the release's id, by which its billing-actions row (written in the same transaction) is
        # found; it does not read the outcome from whatever holds the invoice now (CodeRabbit on #1928).
        detail = r.json()["detail"]
        assert f"release_id {outcome['metadata']['action_id']}" in detail and "Open the invoice" not in detail, detail
        # A commit whose reply was lost can still land after the answer, so a missing row does not say nothing was
        # written; the release is run again, and its conditioned write lands once (the review of CodeRabbit round 1).
        assert "nothing was written" not in detail and "Once that row is there" not in detail, detail
        # The row is looked for first; a release run again answers for whatever holds the invoice then, on Stripe's
        # answer for it, and says which (CodeRabbit round 2 on #1928, and its review).
        assert "If that row is there, this release was written and needs nothing more." in detail, detail
        assert ("If it is not, run the release again: it releases whatever holds the invoice then, if Stripe's answer "
                "for it is still negative, and only while that hold is still there") in detail, detail
        assert detail.endswith("Its answer names the hold it released and, for a recorded session, that session."), detail
        monkeypatch.setattr("core.checkout_release._write", write)
        assert (await _release(db, row)).status_code == 200
        assert len(await _rows(db)) == 1
    from core.checkout_release import _write as write
    asyncio.run(scenario(check, monkeypatch))


def test_the_lookups_answers_name_the_release(monkeypatch):
    """Where the lookup said the release was not available yet, it names the release step; an invoice its ordinary
    checkout's session holds is told that an expiry releases it, and the release for one whose expiry cannot."""
    async def check(c, db, actors, actor):
        fake = _Stripe(make_session=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "not_found", r.text
        assert RELEASE_STEP in r.json()["next_step"] and "not available yet" not in r.json()["next_step"]
        assert (await _release(db, row)).status_code == 200
        fake.lose_reply, fake.make_session = False, True
        assert (await _checkout(c, row)).status_code == 200
        r = await _lookup(db, row)
        assert r.status_code == 409, r.text
        assert "its own webhooks finish it" in r.json()["detail"] and RELEASE_STEP in r.json()["detail"], r.text
    asyncio.run(scenario(check, monkeypatch))

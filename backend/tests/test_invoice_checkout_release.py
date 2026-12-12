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
import time

import pymongo
import pytest
import stripe

from audit_test_support import capture_audit
from privileged_session_support import proven_verdict
from test_designated_adult_payers import scenario
from test_invoice_checkout_lookup import BILLING_ADMIN, _admin, _checkout, _event, _hooks, _lookup, _lose_reply, _setup
from test_invoice_checkout_settle import _Paid

RELEASE = "/api/admin/billing/invoices/{}/checkout-release"
WEBHOOK = "/api/webhook/stripe-barn-invoices"
AUDIT = "admin.billing.invoice.checkout_release"
LEDGER = "invoice.checkout_release"
REASON = {"reason": "Stripe holds no payment for this attempt; the payer needs to pay again"}
RELEASE_STEP = "the checkout release step (FF-33-R001 PR 5, Q4 on #1670)"
# What a recorded session's release writes on the invoice, as the barn webhook's expiry writes it, with the claim.
EXPIRY_FIELDS = ("stripe_checkout_session_id", "stripe_payment_intent_id", "settlement_status",
                 "payment_attempt_status", "last_expired_checkout_session_id", "financial_command")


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
        await _payable_again(c, db, row, fake, again)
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


@pytest.mark.parametrize("case", sorted(_STILL_PAYABLE))
def test_a_recorded_session_stripe_does_not_report_expired_unpaid_is_not_released(monkeypatch, case):
    async def check(c, db, actors, actor):
        fake = _Stripe(lose_reply=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        assert (await _checkout(c, row)).status_code == 200
        make, reason = _STILL_PAYABLE[case]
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
        await _payable_again(c, db, row, fake, "bank_transfer")
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("hold", ["claim", "session"])
def test_an_invoice_that_changes_while_stripe_is_read_is_not_released(monkeypatch, hold):
    async def check(c, db, actors, actor):
        fake = _Stripe(make_session=hold == "session", lose_reply=hold == "claim")
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        if hold == "claim":
            await _lose_reply(c, db, row)
        else:
            assert (await _checkout(c, row)).status_code == 200
            _expire(fake.sessions[-1])

        def lands():
            import os
            client = pymongo.MongoClient(os.environ["PAYER_TEST_MONGO_URL"], directConnection=True)
            try:
                client[db.name].invoices.update_one({"id": row["id"]}, {"$inc": {"financial_revision": 1}})
            finally:
                client.close()
        if hold == "claim":
            fake.while_list = lands
        else:
            fake.while_read = lands
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _release(db, row)
        assert r.status_code == 409 and r.json()["detail"]["reason"] == "changed_during_read", r.text
        stored = await _stored(db, row)
        assert stored["financial_command"] is not None and await _rows(db) == []
        assert [(a["outcome"], a["metadata"]["verdict"]) for a in _outcomes(sink)] == [("refused", "changed_during_read")]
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

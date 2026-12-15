"""FF-33-R001 PR 5 (Q4 on #1670): a provider invoice's checkout hold is released on a complete negative answer from Stripe.

Q4 (the lead, 23 Nov): yes on evidence, a complete negative answer from Stripe (R-420-D02); an unknown state blocks
(D-04). Who acts follows D-04: the Founder super-admin, with a reason and step-up. The lead's answer 2 on #1920: the
release acts on the hold itself, not only on a pending claim. It covers
- a pending claim (the checkout's Stripe reply was lost) for which Stripe has no session that can still take a payment:
  none at all, or only sessions it expired unpaid, an expiry recorded as ignored (`expiry_ignored`) or one past the
  30 days to resend (`expired_past_resend`) among them; and
- an invoice that records a session, bound by the lookup or recorded by an ordinary checkout, when Stripe reports that
  session expired and unpaid and its expiry is recorded as ignored or failed, or was never delivered.

Stripe is read fresh, never written, and no money moves. The release is written in one transaction with its row,
conditioned on the invoice as read, by the webhook's own rule for a recorded session (`provider_expiry_applies`).
Behind the provider lookup's switch, FINANCE_FEATURES=provider_checkout_lookup (Q36 on #1714).

Real loopback Mongo replica set (PAYER_TEST_MONGO_URL); Stripe is always a fake that never leaves the process.
"""
import time
from datetime import datetime, timedelta, timezone

import pytest
import stripe

import test_provider_checkout_lookup as lookup_tests
import test_provider_checkout_settle as settle_tests
from audit_test_support import capture_audit
from core.billing_projection import project_provider_invoice
from core.invoice_checkout_lookup import window as stripe_window
from privileged_session_support import proven_verdict
from test_provider_checkout_lookup import (BILLING_ADMIN, WEBHOOK, _admin, _checkout, _event, _expired_days_ago, _issue,
                                           _lookup, _lose_reply)

RELEASE = "/api/admin/billing/provider-invoices/{}/checkout-release"
AUDIT = "admin.billing.provider_invoice.checkout_release"
LEDGER = "provider_invoice.checkout_release"
REASON = {"reason": "Stripe holds no payment for this attempt; the payer needs to pay again"}
HELD = "A prior payment attempt needs confirmation."
# The step each lookup now names where it said the release was not available yet, written out: a constant imported
# from the module would follow any change to its words.
RELEASE_STEP = "the checkout release step (FF-33-R001 PR 5, Q4 on #1670)"
# What a recorded session's release writes, as its expiry writes it (FF-33-R001 PR 4), and nothing else.
EXPIRY_FIELDS = ("stripe_checkout_session_id", "settlement_status", "payment_attempt_status",
                 "last_expired_checkout_session_id", "checkout_payer")


# A lost reply's claim is released only once its attempt's window in Stripe's list has closed (an hour after it
# started): until then a session its checkout request made may still appear (the first review of PR 5). Each case runs
# the release on a clock an hour ahead of the claim's start, so its window has closed; the cases about an open window
# set the clock back.
WINDOW_OPEN = "the last second it covers has not passed, so a session its checkout request made may still appear"


@pytest.fixture(autouse=True)
def _window_closed(monkeypatch):
    monkeypatch.setattr("core.checkout_release.now", lambda: datetime.now(timezone.utc) + timedelta(hours=1))


class _Stripe(settle_tests._Paid):
    """The settle tests' fake (sessions readable by id), and something that can land while the sessions are listed."""

    def __init__(self):
        super().__init__()
        self.while_list = None
        self.checkout.sessions.list = self._list_while

    def _list_while(self, params=None, options=None):
        meanwhile, self.while_list = self.while_list, None
        if meanwhile:
            meanwhile()
        return self._list(params, options)


def run(check, monkeypatch, **kwargs):
    monkeypatch.setattr(lookup_tests, "_Stripe", _Stripe)
    lookup_tests.run(check, monkeypatch, **kwargs)


async def _release(db, row, body=REASON, user=None):
    async with _admin(db, user) as admin:
        return await admin.post(RELEASE.format(row["id"]), json=body)


async def _stored(db, row):
    return await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})


async def _rows(db):
    return await db.billing_actions.find({"action": LEDGER}, {"_id": 0}).to_list(20)


def _outcomes(sink):
    return [a for a in sink if a["action"] == AUDIT]


async def _opened(c, world, rail="card"):
    """An ordinary checkout: Stripe answers, and the invoice records the session it opened."""
    world.fake.lose_reply = False
    row = await _issue(c, world)
    r = await _checkout(c, row, rail)
    assert r.status_code == 200, r.text
    return row, world.fake.sessions[-1]


def _expire(session, *, days=0):
    """Stripe expires the session unpaid, `days` days ago (an open session's expiry time has passed)."""
    expired = int(time.time()) - days * 86400 - 60
    session.update(status="expired", payment_status="unpaid", expires_at=expired)


def _expiry_event(session, row, event_id="evt_expired"):
    return _event(event_id, "checkout.session.expired", session, row, status="expired", payment_status="unpaid")


async def _delivery(db, session, status, event_id="evt_recorded"):
    """A delivery of the session's expiry on the webhook record, as the ledger records one."""
    await db.provider_billing_events.insert_one({
        "id": event_id, "type": "checkout.session.expired", "object_id": session["id"], "processing_status": status,
        "received_at": "2026-12-01T00:00:00+00:00", "summary": f"{status} expiry"})


async def _payable_again(c, world, row, rail):
    """The invoice is no longer held: the projection lets it be paid, and a checkout on `rail` opens a new session."""
    stored = await _stored(world.db, row)
    projection = project_provider_invoice(stored)
    assert projection["collectable"] and projection["collection_hold"] is None, projection
    world.fake.lose_reply = False
    r = await _checkout(c, row, rail)
    assert r.status_code == 200, r.text
    fresh = world.fake.sessions[-1]
    assert r.json()["stripe_checkout_session_id"] == fresh["id"]
    assert (await _stored(world.db, row))["payment_rail"] == rail
    return fresh


# ------------------------------------------------------------------------------------------------ switch and authority


@pytest.mark.parametrize("switches", ["", "checkout_lookup"], ids=["off", "barn_switch_only"])
def test_switched_off_the_release_is_absent_and_the_invoice_stays_held(monkeypatch, switches):
    """Behind the provider lookup's own switch (Q36): the barn lookup's switch never opens it. Nothing is read."""
    async def check(c, world):
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        world.fake.sessions.clear()  # Stripe made no session
        held = await _stored(world.db, row)
        capture_audit(monkeypatch, [])
        r = await _release(world.db, row)
        assert r.status_code == 404, r.text
        assert world.fake.list_calls == [] and world.fake.reads == []
        assert await _stored(world.db, row) == held and await _rows(world.db) == []
    run(check, monkeypatch, features=switches)


def test_only_platform_billing_authority_with_a_step_up_and_a_reason(monkeypatch):
    """The lookup's gate (H3, financial repair): platform billing authority today, the Founder alone with the matrix
    on; a step-up; a reason of three characters at least."""
    async def check(c, world):
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        world.fake.sessions.clear()
        held = await _stored(world.db, row)
        capture_audit(monkeypatch, [])
        support = {"id": "support-1", "platform_role": "support_admin", "role": "admin", "barn_id": "barn"}
        barn_admin = {"id": "barn-admin", "role": "admin", "barn_id": "barn"}
        for who in (support, barn_admin):
            assert (await _release(world.db, row, user=who)).status_code == 403, who
        stale = {**BILLING_ADMIN, "_privileged_session": proven_verdict(step_up=False)}
        r = await _release(world.db, row, user=stale)
        assert r.status_code == 403 and "Step-up verification required" in r.text, r.text
        assert (await _release(world.db, row, body={})).status_code == 422
        assert (await _release(world.db, row, body={"reason": "  x  "})).status_code == 422
        assert world.fake.list_calls == [] and await _stored(world.db, row) == held
    run(check, monkeypatch)


# ------------------------------------------------------------------------------- a pending claim (a lost Stripe reply)


@pytest.mark.parametrize("rail, again", [("card", "bank_transfer"), ("bank_transfer", "card")])
def test_a_lost_reply_stripe_has_no_session_for_is_released_and_paid_on_the_other_rail(monkeypatch, rail, again):
    """Stripe made no session for the attempt, and its list of the attempt's window was read to its end: the claim is
    released, as completed claims are kept, with its release recorded on it and no session; one row and one audited
    outcome. The payer can pay again, here on the other rail, and that checkout's own events finish it."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row, rail)
        fake.sessions.clear()
        held = await _stored(db, row)
        effect = held["financial_effect"]
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _release(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["verdict"], body["released"], body["hold"], body["session_id"], body["sessions"]) == (
            "released", True, "claim", None, [])
        stored = await _stored(db, row)
        assert stored["financial_effect"] is None
        proof = stored["financial_effects"][-1]
        assert proof["id"] == effect["id"] and proof["state"] == "released" and "provider_id" not in proof
        assert proof["released_by"] == body["action"]["release_id"]
        assert ({k: v for k, v in stored.items() if k not in ("financial_effect", "financial_effects")}
                == {k: v for k, v in held.items() if k not in ("financial_effect", "financial_effects")})
        [entry] = await _rows(db)
        assert entry == body["action"]
        assert (entry["invoice_id"], entry["hold"], entry["effect_id"], entry["session_id"], entry["sessions_seen"],
                entry["reason"], entry["performed_by"]) == (row["id"], "claim", effect["id"], None, [],
                                                            REASON["reason"], BILLING_ADMIN["id"])
        [outcome] = _outcomes(sink)
        assert (outcome["outcome"], outcome["metadata"]["verdict"], outcome["resource_id"]) == (
            "success", "released", row["id"])
        fresh = await _payable_again(c, world, row, again)
        if again == "card":
            fake.pay(fresh, "pi_again")
            paid = _event("evt_paid", "checkout.session.completed", fresh, row, payment_status="paid",
                          payment_intent="pi_again")
            assert (await c.post(WEBHOOK, json=paid)).status_code == 200
            assert (await _stored(db, row))["status"] == "paid"
        else:
            assert (await _stored(db, row))["settlement_status"] == "awaiting_authorization"
    run(check, monkeypatch)


_EXPIRED_SESSIONS = {
    # Each: what Stripe holds for the attempt's window. Every session in it is expired and unpaid, so none can take a
    # payment: a complete negative answer.
    "past_resend": lambda fake, s: _expire(s, days=40),
    "recent": lambda fake, s: _expire(s, days=2),
    "two_sessions": lambda fake, s: (_expire(s, days=3), fake.sessions.append({**s, "id": "cs_second"})),
    "differs": lambda fake, s: (_expire(s, days=3), s.update(amount_total=1)),
}


@pytest.mark.parametrize("case", sorted(_EXPIRED_SESSIONS))
def test_a_lost_reply_whose_every_session_stripe_expired_unpaid_is_released(monkeypatch, case):
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        _EXPIRED_SESSIONS[case](fake, fake.sessions[-1])
        capture_audit(monkeypatch, [])
        r = await _release(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        seen = sorted(s["id"] for s in fake.sessions)
        assert body["hold"] == "claim" and sorted(s["id"] for s in body["sessions"]) == seen
        assert all((s["status"], s["payment_status"]) == ("expired", "unpaid") for s in body["sessions"])
        assert sorted((await _rows(db))[0]["sessions_seen"]) == seen
        assert (await _stored(db, row))["financial_effect"] is None
        await _payable_again(c, world, row, "card")
    run(check, monkeypatch)


def test_a_lost_reply_whose_expiry_was_recorded_ignored_is_released(monkeypatch):
    """The lead's answer 1 on #1920: a claim the lookup leaves held because its session's expiry is recorded as ignored
    (`expiry_ignored`) is where this release acts."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        session = fake.sessions[-1]
        await _expired_days_ago(db, row, session, days=3)
        await _delivery(db, session, "ignored")
        capture_audit(monkeypatch, [])
        looked = await _lookup(db, row)
        assert looked.status_code == 200 and looked.json()["verdict"] == "expiry_ignored", looked.text
        assert RELEASE_STEP in looked.json()["next_step"] and "not available yet" not in looked.json()["next_step"]
        r = await _release(db, row)
        assert r.status_code == 200 and r.json()["hold"] == "claim", r.text
        assert (await _stored(db, row))["financial_effect"] is None
    run(check, monkeypatch)


_STILL_PAYABLE = {
    # What Stripe holds that can still take, or has taken, a payment: the answer is not negative, so nothing is released.
    "open": (lambda fake, s: None, "session_open"),
    "paid": (lambda fake, s: fake.pay(s, "pi_lost"), "session_complete"),
    "bank_transfer_complete": (lambda fake, s: s.update(status="complete", payment_status="unpaid"),
                               "session_complete"),
    "one_open_beside_an_expired": (lambda fake, s: (_expire(s, days=3), fake.add(
        amount_total=s["amount_total"], created=s["created"], metadata=dict(s["metadata"]))), "session_open"),
}


@pytest.mark.parametrize("case", sorted(_STILL_PAYABLE))
def test_a_lost_reply_whose_session_can_still_pay_is_not_released(monkeypatch, case):
    """An unknown or positive answer blocks (D-04): the invoice, its claim and the record stay exactly as they were, and
    the answer says what Stripe holds."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        make, reason = _STILL_PAYABLE[case]
        make(fake, fake.sessions[-1])
        held = await _stored(db, row)
        capture_audit(monkeypatch, [])
        r = await _release(db, row)
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert (detail["verdict"], detail["released"], detail["reason"]) == ("held", False, reason), detail
        assert "nothing was released" in detail["next_step"].lower(), detail
        assert await _stored(db, row) == held and await _rows(db) == []
    run(check, monkeypatch)


def test_an_unread_or_incomplete_stripe_list_releases_nothing(monkeypatch):
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        fake.sessions.clear()
        held = await _stored(db, row)
        capture_audit(monkeypatch, [])
        fake.list_error = stripe.APIConnectionError("down")
        r = await _release(db, row)
        assert r.status_code == 502 and "nothing was changed" in r.json()["detail"], r.text
        fake.list_error = None
        later = int(time.time()) + 60
        for n in range(1001):  # more sessions in the window than the release reads
            fake.add(amount_total=1, created=later, metadata={"provider_invoice_id": f"pinv_other_{n}"})
        r = await _release(db, row)
        assert r.status_code == 409 and r.json()["detail"]["reason"] == "list_incomplete", r.text
        assert await _stored(db, row) == held and await _rows(db) == []
    run(check, monkeypatch)


def test_a_server_without_a_stripe_key_releases_nothing(monkeypatch):
    async def check(c, world):
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        held = await _stored(world.db, row)
        monkeypatch.setattr("routes.admin_billing_actions.stripe_client",
                            lambda *a, **k: (_ for _ in ()).throw(ValueError("no key")))
        capture_audit(monkeypatch, [])
        r = await _release(world.db, row)
        assert r.status_code == 503 and "stays held" in r.json()["detail"], r.text
        assert await _stored(world.db, row) == held
    run(check, monkeypatch)


@pytest.mark.parametrize("minutes", [0, 6, 59])
def test_an_attempt_whose_window_has_not_closed_is_not_released(monkeypatch, minutes):
    """Stripe's list of the attempt's window (an hour after it started) is complete only once that hour has ended: a
    session its checkout request made may still appear until then, so nothing is read (the first review of PR 5)."""
    async def check(c, world):
        row = await _issue(c, world)
        await _lose_reply(c, world, row, age_minutes=minutes)
        world.fake.sessions.clear()
        held = await _stored(world.db, row)
        monkeypatch.setattr("core.checkout_release.now", lambda: datetime.now(timezone.utc))
        capture_audit(monkeypatch, [])
        r = await _release(world.db, row)
        assert r.status_code == 409 and WINDOW_OPEN in r.json()["detail"], r.text
        assert "nothing was read or released" in r.json()["detail"], r.text
        assert world.fake.list_calls == [] and await _stored(world.db, row) == held and await _rows(world.db) == []
    run(check, monkeypatch)


@pytest.mark.parametrize("instant", ["in_the_last_second_listed", "the_next_second"])
def test_the_window_closes_once_the_last_second_stripe_lists_has_passed(monkeypatch, instant):
    """Stripe's list takes in every session created up to its last second (`created[lte]`) and up to the end of that
    second, so the window closes one second after it: a release in that second is refused and names, with its date,
    when it may run; from the next second the window does not refuse it (the second review of PR 5)."""
    async def check(c, world):
        row = await _issue(c, world)
        await _lose_reply(c, world, row, age_minutes=6)
        world.fake.sessions.clear()
        held = await _stored(world.db, row)
        _, lte = stripe_window(held["financial_effect"]["started_at"])
        opens = datetime.fromtimestamp(lte + 1, tz=timezone.utc)
        at = opens - timedelta(microseconds=1) if instant == "in_the_last_second_listed" else opens
        monkeypatch.setattr("core.checkout_release.now", lambda: at)
        capture_audit(monkeypatch, [])
        r = await _release(world.db, row)
        if instant == "in_the_last_second_listed":
            assert r.status_code == 409 and WINDOW_OPEN in r.json()["detail"], r.text
            assert f"Run the release again at or after {opens:%Y-%m-%d %H:%M:%S} UTC." in r.json()["detail"], r.text
            assert world.fake.list_calls == [] and await _stored(world.db, row) == held and await _rows(world.db) == []
        else:
            assert r.status_code == 200, r.text
            assert r.json()["verdict"] == "released", r.text
    run(check, monkeypatch)


# ------------------------------------------------------------------------------------------------ a recorded session


@pytest.mark.parametrize("record", ["never_delivered", "ignored", "failed"])
@pytest.mark.parametrize("rail, again", [("card", "bank_transfer"), ("bank_transfer", "card")])
def test_a_recorded_session_stripe_expired_unpaid_is_released_as_its_expiry_would(monkeypatch, record, rail, again):
    """An ordinary checkout's session, which Stripe expired unpaid, whose expiry did not release the invoice: delivered
    while the release was not in effect (ignored), recorded failed, or never delivered. The release writes what its
    expiry writes, and nothing else, and the payer can pay again on the other rail. The expiry delivered or resent later
    changes nothing."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row, session = await _opened(c, world, rail)
        await db.provider_invoices.update_one({"id": row["id"]}, {"$set": {"checkout_payer": {"kind": "user",
                                                                                               "id": "owner"}}})
        _expire(session, days=31)
        if record != "never_delivered":
            await _delivery(db, session, record)
        held = await _stored(db, row)
        assert project_provider_invoice(held)["collection_hold"] is not None
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _release(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["verdict"], body["hold"], body["session_id"]) == ("released", "session", session["id"])
        stored = await _stored(db, row)
        assert {k: stored.get(k) for k in EXPIRY_FIELDS} == {
            "stripe_checkout_session_id": None, "settlement_status": None, "payment_attempt_status": "expired",
            "last_expired_checkout_session_id": session["id"], "checkout_payer": None}
        assert ({k: v for k, v in stored.items() if k not in EXPIRY_FIELDS}
                == {k: v for k, v in held.items() if k not in EXPIRY_FIELDS})
        [entry] = await _rows(db)
        assert (entry["hold"], entry["session_id"], entry["effect_id"]) == ("session", session["id"], None)
        assert ("session", session["id"]) in fake.reads
        fresh = await _payable_again(c, world, row, again)
        late = await c.post(WEBHOOK, json=_expiry_event(session, row, "evt_late"))
        assert late.status_code == 200, late.text
        assert (await _stored(db, row))["stripe_checkout_session_id"] == fresh["id"]
    run(check, monkeypatch)


def test_a_recorded_session_whose_delivery_is_being_processed_is_not_released(monkeypatch):
    """A delivery of the session's events still being processed is an unknown state (D-04): nothing is released."""
    async def check(c, world):
        db = world.db
        row, session = await _opened(c, world)
        _expire(session)
        await _delivery(db, session, "processing")
        held = await _stored(db, row)
        capture_audit(monkeypatch, [])
        r = await _release(db, row)
        assert r.status_code == 409 and r.json()["detail"]["reason"] == "delivery_processing", r.text
        assert await _stored(db, row) == held and await _rows(db) == []
    run(check, monkeypatch)


_RECORDED_NOT_NEGATIVE = {
    "open": (lambda fake, s: None, "session_open"),
    "paid": (lambda fake, s: fake.pay(s, "pi_recorded"), "session_complete"),
    "bank_transfer_complete": (lambda fake, s: s.update(status="complete", payment_status="unpaid"),
                               "session_complete"),
    # Expired, but not reported unpaid: Stripe's state is not the negative answer the release needs (D-04).
    "expired_not_unpaid": (lambda fake, s: s.update(status="expired", payment_status="no_payment_required"),
                           "session_unknown"),
}


@pytest.mark.parametrize("case", sorted(_RECORDED_NOT_NEGATIVE))
def test_a_recorded_session_stripe_does_not_report_expired_unpaid_is_not_released(monkeypatch, case):
    async def check(c, world):
        db, fake = world.db, world.fake
        row, session = await _opened(c, world)
        make, reason = _RECORDED_NOT_NEGATIVE[case]
        make(fake, session)
        held = await _stored(db, row)
        capture_audit(monkeypatch, [])
        r = await _release(db, row)
        assert r.status_code == 409 and r.json()["detail"]["reason"] == reason, r.text
        assert await _stored(db, row) == held and await _rows(db) == []
    run(check, monkeypatch)


_WEBHOOK_REFUSES = {
    # The webhook's own rule for an expiry (`provider_expiry_applies`): it refuses these, so the release does too. An
    # authorised transfer is refused before Stripe is read (`authorised_session` in REFUSED_UNREAD).
    "payment_intent_recorded": {"stripe_payment_intent_id": "pi_elsewhere"},
    "amount_differs": {"amount_charged_cents": 1},
}


@pytest.mark.parametrize("case", sorted(_WEBHOOK_REFUSES))
def test_a_recorded_session_the_expirys_own_rule_refuses_is_not_released(monkeypatch, case):
    async def check(c, world):
        db = world.db
        row, session = await _opened(c, world)
        _expire(session)
        await db.provider_invoices.update_one({"id": row["id"]}, {"$set": _WEBHOOK_REFUSES[case]})
        held = await _stored(db, row)
        capture_audit(monkeypatch, [])
        r = await _release(db, row)
        assert r.status_code == 409 and r.json()["detail"]["reason"] == "not_releasable", r.text
        assert await _stored(db, row) == held and await _rows(db) == []
    run(check, monkeypatch)


def test_a_session_the_lookup_bound_is_released_once_stripe_expired_it(monkeypatch):
    """A bound session's expiry recorded as ignored can no longer release it (FF-33-R001 PR 4); the release does."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        session = fake.sessions[-1]
        capture_audit(monkeypatch, [])
        bound = await _lookup(db, row)
        assert bound.status_code == 200 and bound.json()["verdict"] == "bound", bound.text
        _expire(session, days=1)
        await _delivery(db, session, "ignored")
        again = await _lookup(db, row)
        assert again.status_code == 409 and RELEASE_STEP in again.json()["detail"]["next_step"], again.text
        r = await _release(db, row)
        assert r.status_code == 200 and (r.json()["hold"], r.json()["session_id"]) == ("session", session["id"]), r.text
        assert (await _stored(db, row))["stripe_checkout_session_id"] is None
        # The settle step, asked afterwards, names the release among what ended the bound checkout (the first review).
        settled = await settle_tests._settle(db, row)
        assert settled.status_code == 409 and 'or the checkout release step (FF-33-R001 PR 5, Q4 on #1670) did once Stripe had expired it unpaid' in settled.text, settled.text
        await _payable_again(c, world, row, "bank_transfer")
    run(check, monkeypatch)


# -------------------------------------------------------------------------------- what moves while Stripe is read


@pytest.mark.parametrize("hold", ["claim", "session", "session_expired"])
def test_an_invoice_that_changes_while_stripe_is_read_is_not_released(monkeypatch, hold):
    """The release is conditioned on the invoice as read before Stripe was asked: a write that lands meanwhile makes it
    refused, and nothing is released or recorded but the refused outcome. `session_expired`: the session's expiry
    delivery writes while Stripe is read. The refused outcome records the invoice's hold as it is now, not as it was
    read (CodeRabbit round 2 on #1928)."""
    async def check(c, world):
        db, fake = world.db, world.fake
        session = None
        if hold == "claim":
            row = await _issue(c, world)
            await _lose_reply(c, world, row)
            fake.sessions.clear()
        else:
            # A bank transfer's session records `awaiting_authorization` until it is authorised.
            row, session = await _opened(c, world, "bank_transfer" if hold == "session" else "card")
            _expire(session)

        def lands():
            import os

            import pymongo
            client = pymongo.MongoClient(os.environ["PAYER_TEST_MONGO_URL"], directConnection=True)
            try:
                if hold == "session_expired":  # what the webhook's expiry writes
                    client[db.name].provider_invoices.update_one({"id": row["id"]}, {
                        "$set": {"stripe_checkout_session_id": None, "settlement_status": None,
                                 "payment_attempt_status": "expired", "last_expired_checkout_session_id": session["id"]},
                        "$unset": {"checkout_payer": ""}})
                else:
                    client[db.name].provider_invoices.update_one({"id": row["id"]}, {"$set": {"status": "overdue"}})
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
        assert stored["status"] == ("open" if hold == "session_expired" else "overdue")
        if hold == "claim":
            assert stored["financial_effect"]["state"] == "pending"
        else:
            assert stored["stripe_checkout_session_id"] == (None if hold == "session_expired" else session["id"])
        assert await _rows(db) == []
        [outcome] = _outcomes(sink)
        assert (outcome["outcome"], outcome["metadata"]["verdict"]) == ("refused", "changed_during_read")
        assert outcome["metadata"]["before"]["session_id"] == (session or {}).get("id")
        assert outcome["metadata"]["after"] == {
            "status": "open" if hold == "session_expired" else "overdue",
            "settlement_status": "awaiting_authorization" if hold == "session" else None,
            "claim_state": "pending" if hold == "claim" else None,
            "session_id": session["id"] if hold == "session" else None}, outcome["metadata"]
    run(check, monkeypatch)


# ---------------------------------------------------------------------------------------- nothing to release; texts


REFUSED_UNREAD = {
    "not_held": "This invoice is not held by a checkout; there is nothing to release.",
    "other_kind": "This invoice is held by another change, not a checkout; there is nothing to release.",
    "completed_claim": "neither waiting on a lost Stripe reply nor recording its session",
    "half_written": "records a Stripe session beside its held checkout",
    "void_with_session": "This invoice is not held by a checkout; there is nothing to release.",
    # A session the payer has authorised, or whose payment settled or was returned, is not the checkout's to release:
    # Stripe expires only a session never completed (`provider_expiry_applies`) (the review of CodeRabbit round 1).
    "authorised_session": "This invoice is not held by a checkout; there is nothing to release.",
    "settled_session": "This invoice is not held by a checkout; there is nothing to release.",
    "returned_session": "This invoice is not held by a checkout; there is nothing to release.",
    "unknown": "Invoice not found",
}

_SESSION_STATES = {"void_with_session": {"status": "void"}, "authorised_session": {"settlement_status": "processing"},
                   "settled_session": {"settlement_status": "settled"}, "returned_session": {"settlement_status": "returned"}}


@pytest.mark.parametrize("case", list(REFUSED_UNREAD))
def test_a_hold_the_release_does_not_cover_is_refused_before_stripe_is_read(monkeypatch, case):
    """Each is answered from the stored invoice alone: Stripe is neither listed nor read, and nothing is written."""
    async def check(c, world):
        db = world.db
        if case in _SESSION_STATES:
            row, session = await _opened(c, world)
            _expire(session)
            await db.provider_invoices.update_one({"id": row["id"]}, {"$set": _SESSION_STATES[case]})
        else:
            row = await _issue(c, world)
            if case not in ("not_held", "unknown"):
                await _lose_reply(c, world, row)
            change = {"other_kind": {"financial_effect.kind": "refund"},
                      "completed_claim": {"financial_effect.state": "completed"},
                      "half_written": {"stripe_checkout_session_id": "cs_beside"}}.get(case)
            if change:
                await db.provider_invoices.update_one({"id": row["id"]}, {"$set": change})
        held = await _stored(db, row)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _release(db, {"id": "inv_missing"} if case == "unknown" else row)
        assert r.status_code == (404 if case == "unknown" else 409), r.text
        assert REFUSED_UNREAD[case] in r.text, r.text
        if case == "half_written":
            detail = r.json()["detail"]
            assert (detail["reason"], detail["hold"], detail["released"]) == ("half_written", "claim", False), detail
            assert detail["next_step"].endswith("Nothing was released and the invoice stays held."), detail
        assert world.fake.list_calls == [] and world.fake.reads == []
        assert await _stored(db, row) == held and await _rows(db) == [] and _outcomes(sink) == []
    run(check, monkeypatch)


@pytest.mark.parametrize("hold", ["claim", "session"])
def test_a_release_whose_write_cannot_be_confirmed_is_answered_uncertain(monkeypatch, hold):
    """The transaction raises: the answer says it is written whole or not at all, and the audit outcome is uncertain."""
    import pymongo

    async def check(c, world):
        db = world.db
        if hold == "claim":
            row = await _issue(c, world)
            await _lose_reply(c, world, row)
            world.fake.sessions.clear()
        else:
            row, session = await _opened(c, world)
            _expire(session)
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
    run(check, monkeypatch)


def test_a_webhook_record_that_cannot_be_read_releases_nothing(monkeypatch):
    """Whether a delivery of the session's events is still being processed is not known: 503, nothing written."""
    import pymongo

    async def check(c, world):
        db = world.db
        row, session = await _opened(c, world)
        _expire(session)
        held = await _stored(db, row)

        async def unreadable(*_a, **_k):
            raise pymongo.errors.ServerSelectionTimeoutError("record unreachable")
        monkeypatch.setattr("core.checkout_release.delivery_processing", unreadable)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _release(db, row)
        assert r.status_code == 503 and "could not be read" in r.json()["detail"], r.text
        assert await _stored(db, row) == held and await _rows(db) == [] and _outcomes(sink) == []
    run(check, monkeypatch)


def test_an_invoice_with_no_hold_has_nothing_to_release_and_a_release_is_not_repeated(monkeypatch):
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        capture_audit(monkeypatch, [])
        r = await _release(db, row)
        assert r.status_code == 409 and "nothing to release" in r.json()["detail"], r.text
        await _lose_reply(c, world, row)
        fake.sessions.clear()
        assert (await _release(db, row)).status_code == 200
        again = await _release(db, row)
        assert again.status_code == 409 and "nothing to release" in again.json()["detail"], again.text
        assert len(await _rows(db)) == 1
    run(check, monkeypatch)


def test_the_lookup_of_an_invoice_held_by_its_recorded_session_names_the_session_and_the_release(monkeypatch):
    """The lead's answer 2 on #1920: "This invoice is not held by a payment attempt; there is nothing to look up" is
    untrue of an invoice an ordinary checkout's session holds. It now names the session, says its own events finish it,
    and names the release for one Stripe expired unpaid whose expiry cannot release it."""
    async def check(c, world):
        db = world.db
        row, session = await _opened(c, world)
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 409, r.text
        text = r.json()["detail"]
        assert "not held by a payment attempt" not in text and session["id"] in text, text
        assert "an expiry releases the invoice" in text and RELEASE_STEP in text, text
        free = await _issue(c, world)
        r = await _lookup(db, free)
        assert r.status_code == 409 and r.json()["detail"] == ("This invoice is not held by a payment attempt; there "
                                                               "is nothing to look up."), r.text
    run(check, monkeypatch)


def test_a_lookup_that_finds_no_session_names_the_release(monkeypatch):
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        fake.sessions.clear()
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "not_found", r.text
        step = r.json()["next_step"]
        assert RELEASE_STEP in step and "not available yet" not in step, step
    run(check, monkeypatch)


def test_a_lookup_past_the_30_days_names_the_release(monkeypatch):
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        await _expired_days_ago(db, row, fake.sessions[-1], days=31)
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "expired_past_resend", r.text
        step = r.json()["next_step"]
        assert "needs the release" in step and RELEASE_STEP in step and "not available yet" not in step, step
    run(check, monkeypatch)


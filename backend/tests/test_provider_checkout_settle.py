"""FF-33-R001, Q33 on #1670: the settle step for a provider-invoice checkout the lookup bound.

As for barn invoices (test_invoice_checkout_settle.py): a lookup-bound session whose payment event never applied is
settled from a fresh read of the session and its PaymentIntent, by the payment webhook's own function
(`routes.service_provider_payments.mark_provider_invoice_paid`). That function confirms a lookup-bound payment's
destination against the recorded account before it settles (Q34 point 3, Q35), so the settle step's payment is
confirmed twice: once by the step's own checks and once by the webhook's.

Real loopback Mongo; Stripe is always a fake that never leaves the process. Behind its own switch,
FINANCE_FEATURES=provider_checkout_lookup (Q36 on #1714).
"""
from types import SimpleNamespace

import pytest
import stripe

import test_provider_checkout_lookup as lookup_tests
from audit_test_support import capture_audit
from checkout_settle_charge_support import OMITTED, assert_charge_answer, charge, intent_response
from privileged_session_support import proven_verdict
from test_provider_checkout_lookup import (ACCOUNT, BILLING_ADMIN, WEBHOOK, _admin, _checkout, _event, _issue, _lookup,
                                           _lose_reply, _unstore_payee_account)

SETTLE = "/api/admin/billing/provider-invoices/{}/checkout-settle"
AUDIT = "admin.billing.provider_invoice.checkout_settle"
REASON = {"reason": "The payment event for this checkout is past Stripe's resend window"}
INTENT = "pi_test_1"
SETTLED_STEP = ("The invoice is settled from Stripe's record of its payment. Nothing else needs doing: if its payment "
                "event is delivered later, it changes nothing.")


class _Paid(lookup_tests._Stripe):
    """The lookup's fake, with the session readable by id and a PaymentIntent built from what the checkout asked
    Stripe for, its metadata included, as Stripe serves them."""

    def __init__(self):
        super().__init__()
        self.reads, self.asked, self.read_error = [], {}, None
        self.while_read = None  # run once while the session is read: something that lands meanwhile
        self.substitute = None  # a session Stripe returns in place of the one asked for
        # Run while the n-th PaymentIntent read is in flight: the settle step's own read is the first, the webhook
        # function's check (Q34, Q37) the second.
        self.while_intent_read = {}
        self.checkout = SimpleNamespace(sessions=SimpleNamespace(create=self._create, list=self._list,
                                                                 retrieve=self._session))
        self.payment_intents = SimpleNamespace(retrieve=self._intent)

    def _create(self, params, options=None):
        try:
            return super()._create(params, options)
        finally:
            self.asked[self.sessions[-1]["id"]] = params

    def pay(self, session, intent_id=INTENT, **intent):
        super().pay(session, intent_id)
        metadata = dict(self.asked[session["id"]]["payment_intent_data"].get("metadata") or {})
        self.intents[intent_id] = {**self.intents[intent_id], "metadata": metadata, "latest_charge": charge(), **intent}
        return self.intents[intent_id]

    def _session(self, session_id, params=None, options=None):
        self.reads.append(("session", session_id))
        if self.read_error:
            raise self.read_error
        meanwhile, self.while_read = self.while_read, None
        if meanwhile:
            meanwhile()
        found = self.substitute or next((s for s in self.sessions if s["id"] == session_id), None)
        if found is None:  # as Stripe answers an unknown id (a StopIteration would hang the thread's future)
            raise stripe.InvalidRequestError(f"No such checkout.session: '{session_id}'", "id")
        return dict(found)

    def _intent(self, intent_id, params=None, options=None):
        self.reads.append(("payment_intent", intent_id))
        if self.read_error or self.intent_error:
            raise self.read_error or self.intent_error
        meanwhile = self.while_intent_read.pop(sum(1 for kind, _ in self.reads if kind == "payment_intent"), None)
        if meanwhile:
            meanwhile()
        if intent_id not in self.intents:  # as Stripe answers an unknown id
            raise stripe.InvalidRequestError(f"No such payment_intent: '{intent_id}'", "id")
        return intent_response(self.intents[intent_id], params)


def run(check, monkeypatch, **kwargs):
    monkeypatch.setattr(lookup_tests, "_Stripe", _Paid)
    lookup_tests.run(check, monkeypatch, **kwargs)


async def _bound(c, world, monkeypatch, rail="card", *, made="naming_its_destination", paid=False):
    """A provider checkout whose reply was lost, bound by the lookup. `made` is how its session was made: naming its
    destination in its metadata (the checkout today), or before the metadata PR, whose unpaid session binds only by
    inference. `paid`: paid at Stripe before the bind, so bound on Stripe's own record."""
    row = await _issue(c, world)
    await _lose_reply(c, world, row, rail, before_metadata=made == "before_the_metadata")
    session = world.fake.sessions[-1]
    if paid:
        world.fake.pay(session)
    capture_audit(monkeypatch, [])
    r = await _lookup(world.db, row)
    assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
    world.fake.reads.clear()  # a paid session's PaymentIntent is read by the lookup itself; from here, the settle's
    return row, session


async def _settle(db, row, body=REASON, user=None):
    async with _admin(db, user) as admin:
        return await admin.post(SETTLE.format(row["id"]), json=body)


async def _state(db, row):
    return await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})


async def _settle_rows(db):
    return await db.billing_actions.find({"action": "provider_invoice.checkout_settle"}, {"_id": 0}).to_list(20)


@pytest.mark.parametrize("switches", ["", "checkout_lookup"], ids=["off", "barn_switch_only"])
def test_switched_off_the_settle_is_absent_and_the_invoice_stays_pending(monkeypatch, switches):
    """Behind the provider lookup's own switch (Q36): the barn lookup's switch never opens it."""
    async def check(c, world):
        row, session = await _bound(c, world, monkeypatch)
        world.fake.pay(session)
        held = await _state(world.db, row)
        monkeypatch.setenv("FINANCE_FEATURES", switches)
        capture_audit(monkeypatch, [])
        r = await _settle(world.db, row)
        assert r.status_code == 404, r.text
        assert world.fake.reads == [] and await _state(world.db, row) == held and await _settle_rows(world.db) == []
        assert held["status"] == "open" and held["checkout_lookup_bind"]["session_id"] == session["id"]
    run(check, monkeypatch)


def test_only_platform_billing_authority_with_a_step_up_and_a_reason(monkeypatch):
    async def check(c, world):
        row, session = await _bound(c, world, monkeypatch)
        world.fake.pay(session)
        held = await _state(world.db, row)
        capture_audit(monkeypatch, [])
        support = {"id": "support-1", "platform_role": "support_admin", "role": "admin", "barn_id": "barn"}
        for who in (support, {**world.actors["vet"]}, {**world.actors["owner"]}):
            assert (await _settle(world.db, row, user=who)).status_code == 403, who
        stale = {**BILLING_ADMIN, "_privileged_session": proven_verdict(step_up=False)}
        r = await _settle(world.db, row, user=stale)
        assert r.status_code == 403 and "Step-up verification required" in r.text, r.text
        assert (await _settle(world.db, row, body={})).status_code == 422
        assert (await _settle(world.db, row, body={"reason": "x"})).status_code == 422
        assert world.fake.reads == [] and await _state(world.db, row) == held and await _settle_rows(world.db) == []
    run(check, monkeypatch)


# How the lookup bound the session (`destination_basis`), and so how it was made and when it was paid.
BOUND_BY = {"stripe": {"paid": True}, "session_metadata": {}, "inferred": {"made": "before_the_metadata"}}


@pytest.mark.parametrize("bound_by", list(BOUND_BY))
@pytest.mark.parametrize("rail", ["card", "bank_transfer"])
def test_a_bound_session_stripe_shows_paid_is_settled_from_its_record(monkeypatch, rail, bound_by):
    """Q33: a lookup-bound attempt Stripe shows paid, not settled here, is settled from a fresh read of its
    PaymentIntent, as the payment webhook would have settled it, however the lookup bound it. The webhook's function
    confirms the destination against the recorded account first (Q35: every lookup-bound invoice), so the PaymentIntent
    is read twice. Stripe is never written to, and no money moves."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row, session = await _bound(c, world, monkeypatch, rail, **BOUND_BY[bound_by])
        assert (await _state(db, row))["checkout_lookup_bind"]["destination_basis"] == bound_by
        if bound_by != "stripe":
            fake.pay(session)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["verdict"], body["settled"], body["differs"]) == ("settled", True, [])
        assert (body["invoice_id"], body["session_id"], body["payment_intent_id"]) == (row["id"], session["id"], INTENT)
        assert body["next_step"] == SETTLED_STEP
        stored = await _state(db, row)
        assert (stored["status"], stored["stripe_payment_intent_id"]) == ("paid", INTENT) and stored["paid_at"]
        assert stored.get("settlement_status") == ("settled" if rail == "bank_transfer" else None)
        assert stored["payee_connect_account_id"] == ACCOUNT and stored["financial_effect"] is None
        assert fake.reads == [("session", session["id"]), ("payment_intent", INTENT), ("payment_intent", INTENT)]
        assert len(fake.created) == 1
        [entry] = await _settle_rows(db)
        assert entry == body["action"]
        assert (entry["invoice_id"], entry["verdict"], entry["session_id"], entry["payment_intent_id"],
                entry["reason"], entry["performed_by"]) == (row["id"], "settled", session["id"], INTENT,
                                                            REASON["reason"], BILLING_ADMIN["id"])
        assert entry["settle_id"] == body["audit"]["audit_action_id"] and entry["audit_outcome_recorded"] is True
        [intent] = [a for a in sink if a["action"] == AUDIT + ".intent"]
        assert (intent["resource_id"], intent["metadata"]["reason"], intent["metadata"]["session_id"]) == (
            row["id"], REASON["reason"], session["id"])
        assert intent["metadata"]["destination_basis"] == bound_by
        [outcome] = [a for a in sink if a["action"] == AUDIT]
        assert (outcome["outcome"], outcome["metadata"]["action_id"], outcome["metadata"]["verdict"]) == (
            "success", entry["settle_id"], "settled")
        assert outcome["metadata"]["before"] == {"status": "open", "settlement_status": stored_before(rail)}
        assert outcome["metadata"]["after"] == {"status": "paid", "settlement_status": stored.get("settlement_status")}
    run(check, monkeypatch)


def stored_before(rail):
    """What a bound provider checkout records before its payment: a bank transfer awaits its authorisation."""
    return "awaiting_authorization" if rail == "bank_transfer" else None


def test_the_settle_runs_the_payment_webhooks_own_settle(monkeypatch):
    """Q33: one settle path. The settle step calls the function the payment webhook calls, never a copy of it."""
    from routes import service_provider_payments as spp
    calls, real = [], spp.mark_provider_invoice_paid

    async def spy(db, invoice_id, obj, **kwargs):
        calls.append((invoice_id, obj.get("id"), obj.get("payment_intent")))
        return await real(db, invoice_id, obj, **kwargs)
    monkeypatch.setattr(spp, "mark_provider_invoice_paid", spy)

    async def check(c, world):
        row, session = await _bound(c, world, monkeypatch)
        world.fake.pay(session)
        assert (await _settle(world.db, row)).status_code == 200
        assert calls == [(row["id"], session["id"], INTENT)]
        late = _event("evt_late", "checkout.session.completed", session, row, payment_intent=INTENT,
                      payment_status="paid")
        assert (await c.post(WEBHOOK, json=late)).status_code == 200
        assert calls == [(row["id"], session["id"], INTENT)] * 2
    run(check, monkeypatch)


def _late(session, row, rail):
    kind = "checkout.session.async_payment_succeeded" if rail == "bank_transfer" else "checkout.session.completed"
    return _event("evt_late", kind, session, row, payment_intent=INTENT, payment_status="paid")


@pytest.mark.parametrize("rail", ["card", "bank_transfer"])
def test_a_settle_then_its_late_payment_event_changes_nothing(monkeypatch, rail):
    async def check(c, world):
        row, session = await _bound(c, world, monkeypatch, rail)
        world.fake.pay(session)
        assert (await _settle(world.db, row)).status_code == 200
        settled = await _state(world.db, row)
        assert (await c.post(WEBHOOK, json=_late(session, row, rail))).status_code == 200
        delivery = await world.db.provider_billing_events.find_one({"id": "evt_late"})
        assert delivery["processing_status"] == "ok", delivery
        assert await _state(world.db, row) == settled and len(await _settle_rows(world.db)) == 1
    run(check, monkeypatch)


@pytest.mark.parametrize("rail", ["card", "bank_transfer"])
def test_a_payment_event_then_a_settle_changes_nothing(monkeypatch, rail):
    async def check(c, world):
        row, session = await _bound(c, world, monkeypatch, rail)
        world.fake.pay(session)
        assert (await c.post(WEBHOOK, json=_late(session, row, rail))).status_code == 200
        paid = await _state(world.db, row)
        assert paid["status"] == "paid"
        reads, sink = list(world.fake.reads), []
        capture_audit(monkeypatch, sink)
        r = await _settle(world.db, row)
        assert r.status_code == 409 and "already settled" in r.text, r.text
        assert world.fake.reads == reads and await _state(world.db, row) == paid
        assert await _settle_rows(world.db) == [] and not [a for a in sink if a["action"].startswith(AUDIT)]
    run(check, monkeypatch)


def test_a_second_settle_changes_nothing(monkeypatch):
    async def check(c, world):
        row, session = await _bound(c, world, monkeypatch)
        world.fake.pay(session)
        assert (await _settle(world.db, row)).status_code == 200
        settled, reads = await _state(world.db, row), list(world.fake.reads)
        r = await _settle(world.db, row)
        assert r.status_code == 409 and "already settled" in r.text, r.text
        assert world.fake.reads == reads and await _state(world.db, row) == settled
        assert len(await _settle_rows(world.db)) == 1
    run(check, monkeypatch)


def test_a_settle_and_its_payment_event_at_once_settle_once(monkeypatch):
    """The payment event lands while the settle step reads Stripe: the invoice is read again before the webhook's
    function is called, so the event settles it alone and the settle step records nothing and says so."""
    import asyncio
    from routes import service_provider_payments as spp
    calls, real = [], spp.mark_provider_invoice_paid

    async def spy(db_, invoice_id, obj, **kwargs):
        calls.append((invoice_id, obj.get("id")))
        return await real(db_, invoice_id, obj, **kwargs)
    monkeypatch.setattr(spp, "mark_provider_invoice_paid", spy)

    async def check(c, world):
        row, session = await _bound(c, world, monkeypatch)
        world.fake.pay(session)
        loop = asyncio.get_running_loop()

        async def deliver():
            assert (await c.post(WEBHOOK, json=_late(session, row, "card"))).status_code == 200
        world.fake.while_read = lambda: asyncio.run_coroutine_threadsafe(deliver(), loop).result(timeout=60)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(world.db, row)
        assert r.status_code == 409 and "already settled" in r.text, r.text
        assert (await _state(world.db, row))["status"] == "paid" and await _settle_rows(world.db) == []
        assert calls == [(row["id"], session["id"])]  # the event's call only
        [outcome] = [a for a in sink if a["action"] == AUDIT]
        assert outcome["outcome"] == "refused" and outcome["metadata"]["verdict"] == "already_settled"
    run(check, monkeypatch)


@pytest.mark.parametrize("when", ["during_the_session_read", "just_before_the_call"])
def test_an_invoice_its_event_paid_with_another_payment_intent_is_held_and_named(monkeypatch, when):
    """The seventh and eighth reviews of the settle PR: an event for the bound session naming another PaymentIntent
    settles the invoice while the step runs: while it reads Stripe (the webhook's function is then not called), or just
    before it calls that function (which refuses). The invoice is paid, but not by this session's PaymentIntent, so the
    answer is held with that named, never "already settled", and its audit note shows the invoice as last read. Run
    again, it is refused before Stripe is read, naming the payment the invoice records."""
    import asyncio
    from routes import service_provider_payments as spp
    calls, real = [], spp.mark_provider_invoice_paid

    async def check(c, world):
        row, session = await _bound(c, world, monkeypatch)
        world.fake.pay(session)
        world.fake.intents["pi_other"] = {**world.fake.intents[INTENT], "id": "pi_other"}
        loop = asyncio.get_running_loop()

        async def deliver():
            late = _late(session, row, "card")
            late["data"]["object"]["payment_intent"] = "pi_other"
            assert (await c.post(WEBHOOK, json=late)).status_code == 200

        async def spy(db_, invoice_id, obj, **kwargs):
            calls.append(obj.get("payment_intent"))
            if when == "just_before_the_call" and kwargs.get("outcome") is not None:
                await deliver()
            return await real(db_, invoice_id, obj, **kwargs)
        monkeypatch.setattr(spp, "mark_provider_invoice_paid", spy)
        if when == "during_the_session_read":
            world.fake.while_read = lambda: asyncio.run_coroutine_threadsafe(deliver(), loop).result(timeout=60)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(world.db, row)
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert (detail["verdict"], detail["differs"]) == ("held", ["invoice_paid_by_another_payment_intent"]), detail
        assert detail["next_step"].startswith("Nothing was changed") and "already recorded paid" in detail[
            "next_step"], detail  # paid already: never "nothing was settled" of it (the whole-PR review)
        stored = await _state(world.db, row)
        assert (stored["status"], stored["stripe_payment_intent_id"]) == ("paid", "pi_other")
        # The event's call only, or the step's and, inside it, the event's.
        assert calls == (["pi_other"] if when == "during_the_session_read" else [INTENT, "pi_other"]), calls
        assert await _settle_rows(world.db) == []
        [outcome] = [a for a in sink if a["action"] == AUDIT]
        assert outcome["outcome"] == "refused" and outcome["metadata"]["verdict"] == "held"
        assert outcome["metadata"]["after"]["status"] == "paid"  # as the step last read it
        again = await _settle(world.db, row)
        assert again.status_code == 409, again.text
        assert "already settled" in again.text and "PaymentIntent pi_other" in again.text, again.text
        assert "has not compared this checkout's payment" in again.text, again.text  # the ninth review
    run(check, monkeypatch)


def test_an_invoice_paid_by_this_payment_and_refunded_meanwhile_is_already_settled(monkeypatch):
    """The eighth review of the settle PR: the payment event settles the invoice with this session's PaymentIntent and
    it is refunded, both just before the step calls the webhook's function, which refuses an invoice that is no longer
    `paid`. It was paid by this payment, so the answer is "already settled", as on a barn invoice, never held."""
    from routes import service_provider_payments as spp
    real = spp.mark_provider_invoice_paid

    async def check(c, world):
        row, session = await _bound(c, world, monkeypatch)
        world.fake.pay(session)

        async def event_then_refund(db_, invoice_id, obj, **kwargs):
            monkeypatch.setattr(spp, "mark_provider_invoice_paid", real)
            assert (await c.post(WEBHOOK, json=_late(session, row, "card"))).status_code == 200
            await world.db.provider_invoices.update_one({"id": row["id"]}, {"$set": {"status": "refunded"}})
            return await real(db_, invoice_id, obj, **kwargs)
        monkeypatch.setattr(spp, "mark_provider_invoice_paid", event_then_refund)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(world.db, row)
        assert r.status_code == 409 and isinstance(r.json()["detail"], str) and "already settled" in r.text, r.text
        assert await _settle_rows(world.db) == []
        [outcome] = [a for a in sink if a["action"] == AUDIT]
        assert outcome["outcome"] == "refused" and outcome["metadata"]["verdict"] == "already_settled"
        # The function's refusal is kept in the note, as on a barn invoice (the ninth review).
        assert outcome["metadata"]["refusal"] == "invoice_state_requires_reconciliation"
    run(check, monkeypatch)


def test_a_blank_reason_is_refused(monkeypatch):
    """CodeRabbit on #1783: a reason that is blank once trimmed is no reason (422); nothing is read."""
    async def check(c, world):
        row, session = await _bound(c, world, monkeypatch)
        world.fake.pay(session)
        capture_audit(monkeypatch, [])
        for blank in ("   ", "  ab  "):
            assert (await _settle(world.db, row, body={"reason": blank})).status_code == 422, blank
        assert world.fake.reads == [] and await _settle_rows(world.db) == []
    run(check, monkeypatch)


def test_a_held_answer_reads_the_invoice_its_event_settled_meanwhile(monkeypatch):
    """CodeRabbit on #1783: Stripe shows the session unpaid while the payment event settles the invoice. The answer
    stays held with what differs, and its note and words are the invoice as read after, paid."""
    import asyncio

    async def check(c, world):
        row, session = await _bound(c, world, monkeypatch)
        world.fake.pay(session)
        world.fake.substitute = {**session, "payment_status": "unpaid"}
        loop = asyncio.get_running_loop()

        async def deliver():
            assert (await c.post(WEBHOOK, json=_late(session, row, "card"))).status_code == 200
        world.fake.while_read = lambda: asyncio.run_coroutine_threadsafe(deliver(), loop).result(timeout=60)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(world.db, row)
        detail = r.json()["detail"]
        assert r.status_code == 409 and detail["differs"] == ["session_not_paid"], r.text
        assert detail["next_step"].startswith("Nothing was changed") and "already recorded paid" in detail["next_step"]
        [outcome] = [a for a in sink if a["action"] == AUDIT]
        assert outcome["metadata"]["after"]["status"] == "paid", outcome
    run(check, monkeypatch)


def test_a_payment_event_just_before_the_settle_call_settles_once(monkeypatch):
    """The event lands after the settle step read the invoice again and before it calls the webhook's function: the
    function finds the invoice already paid by this PaymentIntent and writes nothing, so the settle records nothing and
    says so (the review of the settle PR)."""
    from routes import service_provider_payments as spp
    real = spp.mark_provider_invoice_paid

    async def check(c, world):
        row, session = await _bound(c, world, monkeypatch)
        world.fake.pay(session)

        async def event_first(db_, invoice_id, obj, **kwargs):
            monkeypatch.setattr(spp, "mark_provider_invoice_paid", real)  # the event runs the same function
            assert (await c.post(WEBHOOK, json=_late(session, row, "card"))).status_code == 200
            return await real(db_, invoice_id, obj, **kwargs)
        monkeypatch.setattr(spp, "mark_provider_invoice_paid", event_first)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(world.db, row)
        assert r.status_code == 409 and "already settled" in r.text, r.text
        assert (await _state(world.db, row))["status"] == "paid" and await _settle_rows(world.db) == []
        [outcome] = [a for a in sink if a["action"] == AUDIT]
        assert outcome["outcome"] == "refused" and outcome["metadata"]["verdict"] == "already_settled"
        assert outcome["metadata"]["refusal"] is None  # the function answered it paid by this payment
    run(check, monkeypatch)


def test_a_payment_event_during_the_webhook_functions_own_read_settles_once(monkeypatch):
    """The event lands while the webhook's function reads the PaymentIntent for its destination check: the event
    settles the invoice, the function's write misses and, reading the invoice again, it finds it paid by this
    PaymentIntent. The settle step says it was already settled and records nothing (the review of the settle PR)."""
    import asyncio

    async def check(c, world):
        row, session = await _bound(c, world, monkeypatch)
        world.fake.pay(session)
        loop = asyncio.get_running_loop()

        async def deliver():
            assert (await c.post(WEBHOOK, json=_late(session, row, "card"))).status_code == 200
        world.fake.while_intent_read[2] = lambda: asyncio.run_coroutine_threadsafe(deliver(), loop).result(timeout=60)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(world.db, row)
        assert r.status_code == 409 and "already settled" in r.text, r.text
        assert (await world.db.provider_billing_events.find_one({"id": "evt_late"}))["processing_status"] == "ok"
        assert (await _state(world.db, row))["status"] == "paid" and await _settle_rows(world.db) == []
        [outcome] = [a for a in sink if a["action"] == AUDIT]
        assert outcome["outcome"] == "refused" and outcome["metadata"]["verdict"] == "already_settled"
    run(check, monkeypatch)


def test_two_settles_at_once_settle_once(monkeypatch):
    """A second settle runs while the first's webhook function reads Stripe: one settles and records it; the other
    finds the invoice paid and says it was already settled. One row, one payment (the review of the settle PR)."""
    import asyncio

    async def check(c, world):
        row, session = await _bound(c, world, monkeypatch)
        world.fake.pay(session)
        loop, second = asyncio.get_running_loop(), []

        async def settle_again():
            second.append(await _settle(world.db, row))
        world.fake.while_intent_read[2] = lambda: asyncio.run_coroutine_threadsafe(settle_again(), loop).result(timeout=60)
        capture_audit(monkeypatch, [])
        first = await _settle(world.db, row)
        assert second[0].status_code == 200 and second[0].json()["verdict"] == "settled", second[0].text
        assert first.status_code == 409 and "already settled" in first.text, first.text
        assert len(await _settle_rows(world.db)) == 1 and (await _state(world.db, row))["status"] == "paid"
    run(check, monkeypatch)


def test_a_bind_marker_that_names_no_session_is_not_settled(monkeypatch):
    """The settle step settles only the session the lookup's marker names (the review of the settle PR): a marker that
    names none settles nothing, and Stripe is not read."""
    async def check(c, world):
        row, session = await _bound(c, world, monkeypatch)
        world.fake.pay(session)
        await world.db.provider_invoices.update_one({"id": row["id"]}, {"$unset": {"checkout_lookup_bind.session_id": ""}})
        held = await _state(world.db, row)
        capture_audit(monkeypatch, [])
        r = await _settle(world.db, row)
        assert r.status_code == 409 and "not bound by the checkout lookup" in r.text, r.text
        assert world.fake.reads == [] and await _state(world.db, row) == held and await _settle_rows(world.db) == []
    run(check, monkeypatch)


@pytest.mark.parametrize("case", ["a_claim_is_held", "not_collectable"])
def test_a_provider_invoice_held_or_not_collectable_is_refused_before_stripe_is_read(monkeypatch, case):
    """The whole-PR review of the settle PR: a provider invoice with another claim held on it (`financial_effect`),
    or in a status that is not collected (void here), is refused before Stripe is read, and nothing is written. The
    bound invoice with another claim is told so, never that the lookup did not bind it (the eleventh review)."""
    async def check(c, world):
        row, session = await _bound(c, world, monkeypatch)
        world.fake.pay(session)
        change = ({"financial_effect": {"id": "claim_other", "kind": "refund", "state": "processing"}}
                  if case == "a_claim_is_held" else {"status": "void"})
        await world.db.provider_invoices.update_one({"id": row["id"]}, {"$set": change})
        held = await _state(world.db, row)
        capture_audit(monkeypatch, [])
        r = await _settle(world.db, row)
        assert r.status_code == 409, r.text
        if case == "a_claim_is_held":
            assert "another claim is held on it" in r.text and "not bound by the checkout lookup" not in r.text, r.text
        else:
            assert "This invoice is void" in r.text, r.text
        assert world.fake.reads == [] and await _state(world.db, row) == held and await _settle_rows(world.db) == []
    run(check, monkeypatch)


def test_a_settle_whose_invoice_cannot_be_read_again_notes_it_unread(monkeypatch):
    """The whole-PR review of the settle PR: the settle lands and the invoice cannot be read again for the audit note.
    The settle stands (its write is known), and the note says the settlement status was not read, never `None`."""
    from motor.motor_asyncio import AsyncIOMotorCollection
    from routes import service_provider_payments as spp
    real, real_find_one = spp.mark_provider_invoice_paid, AsyncIOMotorCollection.find_one

    def read_back_fails(self, *args, **kwargs):
        if self.name == "provider_invoices":
            async def fail():
                raise RuntimeError("the invoice store is unavailable")
            return fail()
        return real_find_one(self, *args, **kwargs)

    async def call_then_fail(db_, invoice_id, obj, **kwargs):
        answer = await real(db_, invoice_id, obj, **kwargs)
        monkeypatch.setattr(AsyncIOMotorCollection, "find_one", read_back_fails)
        return answer

    async def check(c, world):
        row, session = await _bound(c, world, monkeypatch, "bank_transfer")
        world.fake.pay(session)
        monkeypatch.setattr(spp, "mark_provider_invoice_paid", call_then_fail)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(world.db, row)
        monkeypatch.setattr(AsyncIOMotorCollection, "find_one", real_find_one)
        assert r.status_code == 200 and r.json()["verdict"] == "settled", r.text
        [outcome] = [a for a in sink if a["action"] == AUDIT]
        assert outcome["metadata"]["after"] == {"status": "paid", "settlement_status": "not_read"}, outcome
    run(check, monkeypatch)


def test_a_settle_whose_row_cannot_be_written_says_so(monkeypatch):
    """The fifth review of the settle PR: the settle happens and its billing-actions row cannot be written. The answer
    says the invoice is settled and that its row is missing, the audit log keeping the record."""
    from core import invoice_checkout_lookup as lookup_mod
    real = lookup_mod.insert_row

    async def no_settle_rows(db_, entry):
        if entry.get("action") == "provider_invoice.checkout_settle":
            raise RuntimeError("the billing actions store is unavailable")
        return await real(db_, entry)
    monkeypatch.setattr(lookup_mod, "insert_row", no_settle_rows)

    async def check(c, world):
        row, session = await _bound(c, world, monkeypatch)
        world.fake.pay(session)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(world.db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["verdict"] == "settled" and body["action"] is None and body["row_recorded"] is False
        assert "row could not be confirmed written" in body["next_step"] and body["audit"]["audit_action_id"] in body["next_step"]
        [outcome] = [a for a in sink if a["action"] == AUDIT]
        assert outcome["outcome"] == "success" and outcome["metadata"]["row_recorded"] is False
    run(check, monkeypatch)


HELD = {
    "never_paid": (lambda fake, s: None, ["session_not_paid", "payment_intent_missing"]),
    "bank_transfer_still_settling": (
        lambda fake, s: (fake.pay(s, status="processing", latest_charge=None), s.update(payment_status="unpaid")),
        ["session_not_paid", "payment_intent_not_succeeded"]),
    "intent_not_succeeded": (lambda fake, s: fake.pay(s, status="requires_action"), ["payment_intent_not_succeeded"]),
    "other_amount": (lambda fake, s: fake.pay(s, amount=s["amount_total"] + 1), ["amount"]),
    "session_other_amount": (lambda fake, s: (fake.pay(s), s.update(amount_total=s["amount_total"] + 1)), ["amount"]),
    "other_currency": (lambda fake, s: fake.pay(s, currency="eur"), ["currency"]),
    # Q34 point 3: a lookup-bound payment whose money went elsewhere is held, never settled.
    "other_destination": (lambda fake, s: fake.pay(s, transfer_data={"destination": "acct_someone_else"}),
                          ["destination"]),
    "names_another_invoice": (lambda fake, s: fake.pay(s, metadata={"provider_invoice_id": "pinv_other"}),
                              ["payment_intent_names_another_invoice"]),
    "another_sessions_intent": (lambda fake, s: fake.pay(s, id="pi_other"), ["payment_intent_not_the_sessions"]),
    "stripe_returns_another_session": (lambda fake, s: (fake.pay(s), setattr(fake, "substitute", {**s, "id": "cs_other"})),
                                       ["session"]),
}


@pytest.mark.parametrize("case", list(HELD))
def test_nothing_is_settled_unless_stripe_shows_the_bound_session_paid_as_claimed(monkeypatch, case):
    make, differs = HELD[case]

    async def check(c, world):
        row, session = await _bound(c, world, monkeypatch)
        make(world.fake, session)
        held = await _state(world.db, row)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(world.db, row)
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert (detail["verdict"], detail["settled"], detail["differs"]) == ("held", False, differs)
        assert detail["next_step"].startswith("Nothing was settled") and "The invoice was not changed" in detail["next_step"]
        assert await _state(world.db, row) == held and await _settle_rows(world.db) == []
        assert world.fake.reads[0] == ("session", session["id"])
        [outcome] = [a for a in sink if a["action"] == AUDIT]
        assert (outcome["outcome"], outcome["metadata"]["verdict"], outcome["metadata"]["differs"]) == (
            "refused", "held", differs)
    run(check, monkeypatch)


def _check_latest_charge(monkeypatch, make_charge, differs):
    async def check(c, world):
        db, fake = world.db, world.fake
        row, session = await _bound(c, world, monkeypatch)
        latest = make_charge(session["amount_total"])
        intent = fake.pay(session, latest_charge=latest)
        if latest is OMITTED:
            del intent["latest_charge"]
        held = await _state(db, row)
        assert held["status"] == "open" and held["checkout_lookup_bind"]["session_id"] == session["id"]
        audit = []
        capture_audit(monkeypatch, audit)
        response = await _settle(db, row)
        assert_charge_answer(response, differs)
        if differs is None:
            assert audit == []
        else:
            assert [entry["action"] for entry in audit] == [AUDIT + ".intent", AUDIT]
            assert audit[-1]["outcome"] == "refused"
        assert await _state(db, row) == held
        assert await _settle_rows(db) == []
        assert fake.reads == [("session", session["id"]), ("payment_intent", INTENT)]
        assert len(fake.created) == 1
    run(check, monkeypatch)


def test_a_partially_refunded_latest_charge_keeps_the_claim_held(monkeypatch):
    _check_latest_charge(monkeypatch, lambda amount: charge(amount_refunded=1), ["charge_refunded"])


def test_a_fully_refunded_latest_charge_keeps_the_claim_held(monkeypatch):
    _check_latest_charge(monkeypatch, lambda amount: charge(amount_refunded=amount, refunded=True), ["charge_refunded"])


def test_a_disputed_latest_charge_keeps_the_claim_held(monkeypatch):
    _check_latest_charge(monkeypatch, lambda amount: charge(disputed=True), ["charge_disputed"])


def test_a_refunded_and_disputed_latest_charge_names_both_reasons(monkeypatch):
    _check_latest_charge(monkeypatch, lambda amount: charge(amount_refunded=1, disputed=True),
                         ["charge_refunded", "charge_disputed"])


@pytest.mark.parametrize("latest", [
    pytest.param(OMITTED, id="omitted"), pytest.param(None, id="missing"), pytest.param("ch_test", id="unexpanded"),
    pytest.param({}, id="empty"), pytest.param({"id": "ch_test", "object": "charge", "disputed": False}, id="no_amount"),
    pytest.param({"id": "ch_test", "object": "charge", "amount_refunded": 0}, id="no_dispute_status"),
    pytest.param(charge(object="customer"), id="wrong_object"),
    pytest.param(charge(refunded=True, amount_refunded=0), id="inconsistent_full_refund"),
    pytest.param(charge(amount_refunded=-1), id="negative_amount"),
    pytest.param(charge(amount_refunded=False), id="boolean_amount"),
    pytest.param(charge(disputed=0), id="nonboolean_dispute_status"),
])
def test_a_missing_or_unreadable_latest_charge_leaves_the_claim_unchanged(monkeypatch, latest):
    _check_latest_charge(monkeypatch, lambda amount: latest, None)


def test_the_webhooks_own_destination_check_holds_a_payment_to_another_account(monkeypatch):
    """Q34 point 3, through the one settle path: should the step's own destination check pass a payment to another
    account than the one recorded, the webhook's function still holds it and nothing is written."""
    from core import checkout_settle as settle_mod
    real = settle_mod.differences
    monkeypatch.setattr(settle_mod, "differences",
                        lambda *a, **k: [d for d in real(*a, **k) if d != "destination"])

    async def check(c, world):
        row, session = await _bound(c, world, monkeypatch)
        world.fake.pay(session, transfer_data={"destination": "acct_someone_else"})
        held = await _state(world.db, row)
        capture_audit(monkeypatch, [])
        r = await _settle(world.db, row)
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["differs"] == ["invoice_destination_requires_reconciliation"]
        assert await _state(world.db, row) == held and await _settle_rows(world.db) == []
    run(check, monkeypatch)


@pytest.mark.parametrize("case", ["never_looked_up", "reply_arrived", "lookup_found_nothing"])
def test_only_a_checkout_the_lookup_bound_is_settled(monkeypatch, case):
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        if case == "reply_arrived":
            fake.lose_reply = False
            assert (await _checkout(c, row)).status_code == 200
            fake.pay(fake.sessions[-1])
        else:
            await _lose_reply(c, world, row)
            if case == "lookup_found_nothing":
                fake.sessions.clear()
                capture_audit(monkeypatch, [])
                assert (await _lookup(db, row)).json()["verdict"] == "not_found"
        before = await _state(db, row)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(db, row)
        assert r.status_code == 409 and "not bound by the checkout lookup" in r.text, r.text
        assert fake.reads == [] and await _state(db, row) == before and await _settle_rows(db) == []
        assert not [a for a in sink if a["action"].startswith(AUDIT)]
    run(check, monkeypatch)


@pytest.mark.parametrize("paid_to", ["the_recorded_account", "another_account"])
def test_an_invoice_with_no_stored_account_is_settled_against_the_account_the_bind_recorded(monkeypatch, paid_to):
    """An invoice that stored no payee account is bound by the account its session names (#1766), which the bind
    records; the settle confirms Stripe's destination against that recorded account: a payment to it is settled, and
    one to another account is held (the whole-PR review of the settle PR)."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _unstore_payee_account(c, world, "before_kyc_3")
        await _lose_reply(c, world, row)
        session = fake.sessions[-1]
        capture_audit(monkeypatch, [])
        assert (await _lookup(db, row)).json()["verdict"] == "bound"
        assert (await _state(db, row))["payee_connect_account_id"] == ACCOUNT
        if paid_to == "another_account":
            fake.pay(session, transfer_data={"destination": "acct_someone_else"})
        else:
            fake.pay(session)
        r = await _settle(db, row)
        if paid_to == "another_account":
            assert r.status_code == 409 and r.json()["detail"]["differs"] == ["destination"], r.text
            assert (await _state(db, row))["status"] == "open" and await _settle_rows(db) == []
        else:
            assert r.status_code == 200 and r.json()["verdict"] == "settled", r.text
    run(check, monkeypatch)


def test_a_missing_invoice_is_not_found(monkeypatch):
    async def check(c, world):
        capture_audit(monkeypatch, [])
        r = await _settle(world.db, {"id": "pinv_missing"})
        assert r.status_code == 404 and world.fake.reads == [], r.text
    run(check, monkeypatch)


def test_stripe_unreadable_or_unconfigured_changes_nothing(monkeypatch):
    from core.stripe_client import stripe_client as real_client

    async def check(c, world):
        row, session = await _bound(c, world, monkeypatch)
        world.fake.pay(session)
        held = await _state(world.db, row)
        capture_audit(monkeypatch, [])
        world.fake.read_error = stripe.APIConnectionError("Read timed out")
        r = await _settle(world.db, row)
        assert r.status_code == 502 and "Stripe could not be read" in r.text, r.text
        assert await _state(world.db, row) == held and await _settle_rows(world.db) == []
        world.fake.read_error = None
        monkeypatch.setattr("routes.admin_billing_actions.stripe_client", real_client)
        monkeypatch.delenv("STRIPE_API_KEY", raising=False)
        r = await _settle(world.db, row)
        assert r.status_code == 503 and "Stripe is not configured" in r.text, r.text
        assert await _state(world.db, row) == held and await _settle_rows(world.db) == []
    run(check, monkeypatch)


def test_an_audit_store_that_cannot_take_the_intent_settles_nothing(monkeypatch):
    async def check(c, world):
        row, session = await _bound(c, world, monkeypatch)
        world.fake.pay(session)
        held = await _state(world.db, row)
        capture_audit(monkeypatch, [])
        from core import audit as audit_mod

        async def unavailable(**kwargs):
            raise audit_mod.AuditUnavailable(kwargs.get("action"))
        monkeypatch.setattr("core.audit.record_required", unavailable)
        r = await _settle(world.db, row)
        assert r.status_code == 503, r.text
        assert await _state(world.db, row) == held and await _settle_rows(world.db) == []
    run(check, monkeypatch)


@pytest.mark.parametrize("landed", [False, True], ids=["nothing_written", "write_landed"])
def test_a_settle_that_cannot_be_confirmed_is_recorded_uncertain(monkeypatch, landed):
    """Once the settle function is called its write may exist: an error there is audited `uncertain`, and the
    operator is told to open the invoice or run the step again, which settles only once: after a failure that wrote
    nothing, the run again settles; after a write that landed, it finds the invoice settled and changes nothing (the
    eleventh review)."""
    from routes import service_provider_payments as spp
    real = spp.mark_provider_invoice_paid

    async def check(c, world):
        row, session = await _bound(c, world, monkeypatch)
        world.fake.pay(session)

        async def lost(db_, invoice_id, obj, **kwargs):
            if landed:  # its write lands, and its reply is lost
                await real(db_, invoice_id, obj, **kwargs)
            raise RuntimeError("connection reset during the write")
        monkeypatch.setattr(spp, "mark_provider_invoice_paid", lost)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(world.db, row)
        assert r.status_code == 500 and "could not confirm" in r.text, r.text
        # A provider invoice has no checkout claim to release: the answer says what to look at (the fourth review).
        assert "Open the invoice" in r.text and "claim" not in r.text, r.text
        [outcome] = [a for a in sink if a["action"] == AUDIT]
        assert outcome["outcome"] == "uncertain"
        monkeypatch.setattr(spp, "mark_provider_invoice_paid", real)  # run again (the whole-PR review)
        again = await _settle(world.db, row)
        if landed:
            assert again.status_code == 409 and "already settled" in again.text, again.text
            assert await _settle_rows(world.db) == []  # recorded by the first run's audit intent alone
        else:
            assert again.status_code == 200 and again.json()["verdict"] == "settled", again.text
            assert (await _settle(world.db, row)).status_code == 409  # and only once
            assert len(await _settle_rows(world.db)) == 1
        assert (await _state(world.db, row))["status"] == "paid"
    run(check, monkeypatch)


def test_a_stripe_failure_inside_the_webhooks_check_is_answered_unreadable(monkeypatch):
    """The whole-PR review of the settle PR: the webhook's function reads the PaymentIntent for its destination check
    (Q34 point 3) before it writes anything, and Stripe fails that read. Nothing was written, so the step answers that
    Stripe could not be read (502), recorded refused, never "could not confirm". Run again, it settles."""
    async def check(c, world):
        row, session = await _bound(c, world, monkeypatch)
        world.fake.pay(session)

        def unreachable():
            raise stripe.APIConnectionError("Stripe could not be reached")
        world.fake.while_intent_read[2] = unreachable  # the function's own read; the step's is the first
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(world.db, row)
        assert r.status_code == 502 and "Stripe could not be read" in r.text, r.text
        assert "could not confirm" not in r.text
        assert (await _state(world.db, row))["status"] == "open" and await _settle_rows(world.db) == []
        [outcome] = [a for a in sink if a["action"] == AUDIT]
        assert outcome["outcome"] == "refused" and outcome["metadata"]["verdict"] == "stripe_unreadable"
        again = await _settle(world.db, row)
        assert again.status_code == 200 and again.json()["verdict"] == "settled", again.text
    run(check, monkeypatch)

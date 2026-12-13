"""FF-33-R001, Q33 on #1670: the settle step for a barn-invoice checkout the lookup bound.

The checkout lookup binds the session of a checkout whose Stripe reply was lost, and that session's own payment event
then settles the invoice. An event that reached us before the bind was answered 200 and never applied, Stripe resends
one for 30 days at most, and an event can be lost for other reasons, so a payer whose money was taken could stay shown
as unpaid. The settle step reads the bound session and its PaymentIntent from Stripe, fresh, and settles the invoice
with the payment webhook's own function (`routes.barn_invoice_payments.mark_invoice_paid`), as the event would have.

Real loopback Mongo; Stripe is always a fake that never leaves the process. Behind FINANCE_FEATURES=checkout_lookup.
"""
import asyncio
from types import SimpleNamespace

import pytest
import stripe

from audit_test_support import capture_audit
from checkout_settle_charge_support import OMITTED, assert_charge_answer, charge, intent_response
from privileged_session_support import proven_verdict
from test_designated_adult_payers import scenario
from test_invoice_checkout_lookup import (BILLING_ADMIN, _Stripe, _admin, _checkout, _event, _hooks, _lookup,
                                          _lose_reply, _setup)

SETTLE = "/api/admin/billing/invoices/{}/checkout-settle"
WEBHOOK = "/api/webhook/stripe-barn-invoices"
REASON = {"reason": "The payment event for this checkout is past Stripe's resend window"}
INTENT = "pi_test_1"
# What the answer says when it settles, written out: a constant imported from the module would follow its changes.
SETTLED_STEP = ("The invoice is settled from Stripe's record of its payment. Nothing else needs doing: if its payment "
                "event is delivered later, it changes nothing.")


class _Paid(_Stripe):
    """The lookup's fake, with the session and its PaymentIntent readable by id, as Stripe serves them. A payment
    builds the PaymentIntent from what the checkout asked Stripe for: its destination, fee and metadata."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.intents, self.reads, self.asked = {}, [], {}
        self.read_error = None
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
            if self.make_session:
                self.asked[self.sessions[-1]["id"]] = params

    def pay(self, session, intent_id=INTENT, **intent):
        asked = self.asked[session["id"]]["payment_intent_data"]
        session.update(status="complete", payment_status="paid", payment_intent=intent_id)
        self.intents[intent_id] = {"id": intent_id, "object": "payment_intent", "status": "succeeded",
                                   "amount": session["amount_total"], "currency": "usd",
                                   "application_fee_amount": asked["application_fee_amount"], "latest_charge": charge(),
                                   "transfer_data": dict(asked["transfer_data"]), "metadata": dict(asked["metadata"]),
                                   **intent}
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
        if self.read_error:
            raise self.read_error
        meanwhile = self.while_intent_read.pop(sum(1 for kind, _ in self.reads if kind == "payment_intent"), None)
        if meanwhile:
            meanwhile()
        if intent_id not in self.intents:  # as Stripe answers an unknown id
            raise stripe.InvalidRequestError(f"No such payment_intent: '{intent_id}'", "id")
        return intent_response(self.intents[intent_id], params)


async def _bound(c, db, row, fake, monkeypatch, rail="card", *, paid=False):
    """A checkout whose reply was lost, bound by the lookup; paid at Stripe before the bind when `paid`."""
    await _lose_reply(c, db, row, rail)
    session = fake.sessions[-1]
    if paid:
        fake.pay(session)
    capture_audit(monkeypatch, [])
    r = await _lookup(db, row)
    assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
    return session


async def _settle(db, row, body=REASON, user=None):
    async with _admin(db, user) as admin:
        return await admin.post(SETTLE.format(row["id"]), json=body)


async def _state(db, row):
    """The invoice and its claim receipts, as stored."""
    return (await db.invoices.find_one({"id": row["id"]}, {"_id": 0}),
            await db.invoice_financial_commands.find({"invoice_id": row["id"]}).sort("_id", 1).to_list(20))


async def _settle_rows(db):
    return await db.billing_actions.find({"action": "invoice.checkout_settle"}, {"_id": 0}).to_list(20)


@pytest.mark.parametrize("switches", ["", "provider_checkout_lookup"], ids=["off", "provider_switch_only"])
def test_switched_off_the_settle_is_absent_and_the_invoice_stays_pending(monkeypatch, switches):
    """The settle step is behind the barn lookup's own switch (Q33; Q36: the provider switch never opens it)."""
    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        held = await _state(db, row)
        monkeypatch.setenv("FINANCE_FEATURES", switches)
        capture_audit(monkeypatch, [])
        r = await _settle(db, row)
        assert r.status_code == 404, r.text
        assert fake.reads == [] and await _state(db, row) == held and await _settle_rows(db) == []
        assert held[0]["status"] == "open" and held[0]["financial_command"]["state"] == "provider_pending"
    asyncio.run(scenario(check, monkeypatch))


def test_only_platform_billing_authority_with_a_step_up_and_a_reason(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        held = await _state(db, row)
        capture_audit(monkeypatch, [])
        support = {"id": "support-1", "platform_role": "support_admin", "role": "admin", "barn_id": "barn"}
        for who in (support, {**actors["issuer"]}):
            assert (await _settle(db, row, user=who)).status_code == 403, who
        stale = {**BILLING_ADMIN, "_privileged_session": proven_verdict(step_up=False)}
        r = await _settle(db, row, user=stale)
        assert r.status_code == 403 and "Step-up verification required" in r.text, r.text
        assert (await _settle(db, row, body={})).status_code == 422
        assert (await _settle(db, row, body={"reason": "x"})).status_code == 422
        assert fake.reads == [] and await _state(db, row) == held and await _settle_rows(db) == []
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("paid", ["since_the_bind", "at_the_bind"])
@pytest.mark.parametrize("rail", ["card", "bank_transfer"])
def test_a_bound_session_stripe_shows_paid_is_settled_from_its_record(monkeypatch, rail, paid):
    """Q33: a lookup-bound attempt whose session Stripe shows paid, and whose invoice is not settled here, is settled
    from a fresh read of its PaymentIntent, as the payment webhook would have settled it. No age test, no money moves,
    and Stripe is read, never written."""
    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch, rail, paid=paid == "at_the_bind")
        if paid == "since_the_bind":
            fake.pay(session)
        command_id = (await db.invoices.find_one({"id": row["id"]}))["financial_command"]["id"]
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["verdict"], body["settled"], body["differs"]) == ("settled", True, [])
        assert (body["invoice_id"], body["session_id"], body["payment_intent_id"]) == (row["id"], session["id"], INTENT)
        assert body["next_step"] == SETTLED_STEP
        stored = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        assert (stored["status"], stored["paid_via"], stored["stripe_payment_intent_id"]) == (
            "paid", "stripe_connect", INTENT)
        assert stored["financial_command"] is None and stored["platform_fee_status"] == "collected"
        assert stored.get("settlement_status") == ("settled" if rail == "bank_transfer" else None)
        assert (await db.invoice_financial_commands.find_one({"_id": command_id}))["state"] == "settled"
        # The payment's evidence names where it came from: Stripe's own record, read by the settle step, with no event.
        evidence = stored["payment_evidence"]
        assert evidence["action"] == "invoice.processor_settled" and evidence["state"] == "completed"
        assert (evidence["links"]["checkout_session_id"], evidence["links"]["payment_intent_id"]) == (session["id"],
                                                                                                     INTENT)
        assert "provider_event_id" not in evidence["links"]
        assert evidence["provider"]["event_id"] is None and evidence["provider"]["object_id"] == session["id"]
        assert (evidence["provider"]["event_type"], evidence["provider"]["authenticity"]) == (
            "operator.checkout_settle", "authenticated_provider_response")
        # Stripe is read for the session and its PaymentIntent, and the webhook's function reads the PaymentIntent
        # again to confirm its destination (Q37 on #1670). Nothing is created.
        assert fake.reads == [("session", session["id"]), ("payment_intent", INTENT), ("payment_intent", INTENT)]
        assert len(fake.created) == 1
        # The settle is recorded in the billing actions ledger and the audit log, with its reason.
        [entry] = await _settle_rows(db)
        assert entry == body["action"]
        assert (entry["invoice_id"], entry["verdict"], entry["session_id"], entry["payment_intent_id"],
                entry["reason"], entry["performed_by"]) == (row["id"], "settled", session["id"], INTENT,
                                                            REASON["reason"], BILLING_ADMIN["id"])
        assert entry["settle_id"] == body["audit"]["audit_action_id"] and entry["audit_outcome_recorded"] is True
        [intent] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_settle.intent"]
        assert (intent["resource_id"], intent["metadata"]["reason"], intent["metadata"]["session_id"]) == (
            row["id"], REASON["reason"], session["id"])
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_settle"]
        assert (outcome["outcome"], outcome["metadata"]["action_id"]) == ("success", entry["settle_id"])
        assert outcome["metadata"]["verdict"] == "settled" and outcome["metadata"]["payment_intent_id"] == INTENT
        assert outcome["metadata"]["before"] == {"status": "open", "command_state": "provider_pending"}
        assert outcome["metadata"]["after"] == {"status": "paid", "command_state": None}
    asyncio.run(scenario(check, monkeypatch))


def test_a_reason_is_trimmed_and_never_blank(monkeypatch):
    """CodeRabbit on #1783: a reason of spaces is no reason. The settle step, and the lookup whose body it shares,
    refuse one that is blank once trimmed (422), and a reason is recorded trimmed."""
    padded = "  " + REASON["reason"] + "  "

    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        sink = []
        capture_audit(monkeypatch, sink)
        for blank in ("   ", " \t\n ", "  ab  "):
            assert (await _settle(db, row, body={"reason": blank})).status_code == 422, blank
            assert (await _lookup(db, row, body={"reason": blank})).status_code == 422, blank
        assert fake.reads == [] and await _settle_rows(db) == []
        r = await _settle(db, row, body={"reason": padded})
        assert r.status_code == 200, r.text
        [entry] = await _settle_rows(db)
        assert entry["reason"] == REASON["reason"]
        [intent] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_settle.intent"]
        assert intent["metadata"]["reason"] == REASON["reason"]
    asyncio.run(scenario(check, monkeypatch))


def test_a_held_answer_reads_the_invoice_its_event_settled_meanwhile(monkeypatch):
    """CodeRabbit on #1783: Stripe's record differs from the claim (here it shows the session unpaid) while the
    payment event settles the invoice. The answer stays held with what differs, never weakened, and its note and words
    are the invoice as read after, paid, never the state the step began with."""
    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        fake.substitute = {**session, "payment_status": "unpaid"}  # what Stripe answers the step
        loop = asyncio.get_running_loop()

        async def deliver():
            async with _hooks(db) as hook:
                assert (await hook.post(WEBHOOK, json=_late(session, row, "card"))).status_code == 200
        fake.while_read = lambda: asyncio.run_coroutine_threadsafe(deliver(), loop).result(timeout=60)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(db, row)
        detail = r.json()["detail"]
        assert r.status_code == 409 and detail["differs"] == ["session_not_paid"], r.text
        assert detail["next_step"].startswith("Nothing was changed") and "already recorded paid" in detail["next_step"]
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_settle"]
        assert outcome["metadata"]["after"] == {"status": "paid", "command_state": None}, outcome
        assert await _settle_rows(db) == []
    asyncio.run(scenario(check, monkeypatch))


def test_the_settle_has_no_age_test(monkeypatch):
    """Q33 on #1670 (no age test), shown, not only said (the whole-PR review of the settle PR): a checkout whose claim
    was made 60 days ago, and whose session Stripe created then, is settled as a fresh one is. The 30 days of Stripe's
    resend only say when a resend stops being possible."""
    from datetime import datetime, timedelta, timezone
    from test_invoice_checkout_lookup import _age

    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        long_ago = int((datetime.now(timezone.utc) - timedelta(days=60)).timestamp())
        session.update(created=long_ago, expires_at=long_ago + 86400)
        await _age(db, row, minutes=60 * 24 * 60)
        fake.pay(session)
        capture_audit(monkeypatch, [])
        r = await _settle(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "settled", r.text
        assert (await db.invoices.find_one({"id": row["id"]}))["status"] == "paid"
    asyncio.run(scenario(check, monkeypatch))


def test_the_settle_runs_the_payment_webhooks_own_settle(monkeypatch):
    """Q33: one settle path. The settle step calls the function the payment webhook calls, never a copy of it."""
    from routes import barn_invoice_payments as hooks
    calls, real = [], hooks.mark_invoice_paid

    async def spy(db, invoice_id, obj, **kwargs):
        calls.append((invoice_id, obj.get("id"), obj.get("payment_intent")))
        return await real(db, invoice_id, obj, **kwargs)
    monkeypatch.setattr(hooks, "mark_invoice_paid", spy)

    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        assert (await _settle(db, row)).status_code == 200
        assert calls == [(row["id"], session["id"], INTENT)]
        # And the webhook's event reaches the same function.
        async with _hooks(db) as hook:
            late = _event("evt_late", "checkout.session.completed", session, row, payment_intent=INTENT,
                          payment_status="paid")
            assert (await hook.post(WEBHOOK, json=late)).status_code == 200
        assert calls == [(row["id"], session["id"], INTENT)] * 2
    asyncio.run(scenario(check, monkeypatch))


def _late(session, row, rail):
    """The payment event that was lost: a card's completed session, a bank transfer's settlement."""
    kind = "checkout.session.async_payment_succeeded" if rail == "bank_transfer" else "checkout.session.completed"
    return _event("evt_late", kind, session, row, payment_intent=INTENT, payment_status="paid")


@pytest.mark.parametrize("rail", ["card", "bank_transfer"])
def test_a_settle_then_its_late_payment_event_changes_nothing(monkeypatch, rail):
    """Q33: if the webhook's event arrives after a settle, it changes nothing."""
    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch, rail)
        fake.pay(session)
        assert (await _settle(db, row)).status_code == 200
        settled = await _state(db, row)
        async with _hooks(db) as hook:
            assert (await hook.post(WEBHOOK, json=_late(session, row, rail))).status_code == 200
        delivery = await db.barn_invoice_billing_events.find_one({"id": "evt_late"})
        assert delivery["processing_status"] == "ok", delivery
        assert await _state(db, row) == settled and len(await _settle_rows(db)) == 1
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("rail", ["card", "bank_transfer"])
def test_a_payment_event_then_a_settle_changes_nothing(monkeypatch, rail):
    """Q33: if the event settled the invoice first, the settle step changes nothing and does not ask Stripe."""
    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch, rail)
        fake.pay(session)
        async with _hooks(db) as hook:
            assert (await hook.post(WEBHOOK, json=_late(session, row, rail))).status_code == 200
        paid = await _state(db, row)
        assert paid[0]["status"] == "paid"
        reads, sink = list(fake.reads), []  # the event's own check read its PaymentIntent (Q37 on #1670)
        capture_audit(monkeypatch, sink)
        r = await _settle(db, row)
        assert r.status_code == 409 and "already settled" in r.text, r.text
        assert fake.reads == reads and await _state(db, row) == paid and await _settle_rows(db) == []
        assert not [a for a in sink if a["action"].startswith("admin.billing.invoice.checkout_settle")]
    asyncio.run(scenario(check, monkeypatch))


def test_a_second_settle_changes_nothing(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        assert (await _settle(db, row)).status_code == 200
        settled, reads = await _state(db, row), list(fake.reads)
        r = await _settle(db, row)
        assert r.status_code == 409 and "already settled" in r.text, r.text
        assert fake.reads == reads and await _state(db, row) == settled and len(await _settle_rows(db)) == 1
    asyncio.run(scenario(check, monkeypatch))


def test_a_settle_and_its_payment_event_at_once_settle_once(monkeypatch):
    """The payment event lands while the settle step reads Stripe: the invoice is read again before the webhook's
    function is called, so the event settles it alone and the settle step records nothing and says so."""
    from routes import barn_invoice_payments as hooks
    calls, real = [], hooks.mark_invoice_paid

    async def spy(db_, invoice_id, obj, **kwargs):
        calls.append((invoice_id, obj.get("id")))
        return await real(db_, invoice_id, obj, **kwargs)
    monkeypatch.setattr(hooks, "mark_invoice_paid", spy)

    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        loop = asyncio.get_running_loop()

        async def deliver():
            async with _hooks(db) as hook:
                assert (await hook.post(WEBHOOK, json=_late(session, row, "card"))).status_code == 200
        fake.while_read = lambda: asyncio.run_coroutine_threadsafe(deliver(), loop).result(timeout=60)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(db, row)
        assert r.status_code == 409 and "already settled" in r.text, r.text
        stored = await db.invoices.find_one({"id": row["id"]})
        assert stored["status"] == "paid" and stored["payment_evidence"]["provider"]["event_id"] == "evt_late"
        assert calls == [(row["id"], session["id"])]  # the event's call only
        assert await _settle_rows(db) == []
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_settle"]
        assert outcome["outcome"] == "refused" and outcome["metadata"]["verdict"] == "already_settled"
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("then", ["paid", "refunded"])
def test_a_payment_event_just_before_the_settle_call_settles_once(monkeypatch, then):
    """The event lands after the settle step read the invoice again and before it calls the webhook's function: the
    function finds the invoice already paid and writes nothing, so the settle records nothing and says so (the review
    of the settle PR). An invoice refunded since is paid all the same (the seventh review)."""
    from routes import barn_invoice_payments as hooks
    real = hooks.mark_invoice_paid

    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)

        async def event_first(db_, invoice_id, obj, **kwargs):
            monkeypatch.setattr(hooks, "mark_invoice_paid", real)  # the event runs the same function
            async with _hooks(db) as hook:
                assert (await hook.post(WEBHOOK, json=_late(session, row, "card"))).status_code == 200
            if then == "refunded":
                await db.invoices.update_one({"id": row["id"]}, {"$set": {"status": "refunded"}})
            return await real(db_, invoice_id, obj, **kwargs)
        monkeypatch.setattr(hooks, "mark_invoice_paid", event_first)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(db, row)
        assert r.status_code == 409 and "already settled" in r.text, r.text
        assert "claim was released while" not in r.text  # it was open when the step began: not a run again
        assert (await db.invoices.find_one({"id": row["id"]}))["payment_evidence"]["provider"]["event_id"] == "evt_late"
        assert await _settle_rows(db) == []
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_settle"]
        assert outcome["outcome"] == "refused" and outcome["metadata"]["verdict"] == "already_settled"
        assert outcome["metadata"]["refusal"] is None  # the function answered it already paid
    asyncio.run(scenario(check, monkeypatch))


def test_a_payment_event_during_the_webhook_functions_own_read_settles_once(monkeypatch):
    """The event lands while the webhook's function reads the PaymentIntent for Q37's check: the event settles the
    invoice, the function's write then misses, and the settle step, finding the invoice paid, says it was already
    settled, not that it was held and left unchanged (the review of the settle PR)."""
    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        loop = asyncio.get_running_loop()

        async def deliver():
            async with _hooks(db) as hook:
                assert (await hook.post(WEBHOOK, json=_late(session, row, "card"))).status_code == 200
        fake.while_intent_read[2] = lambda: asyncio.run_coroutine_threadsafe(deliver(), loop).result(timeout=60)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(db, row)
        assert r.status_code == 409 and "already settled" in r.text, r.text
        assert "claim was released while" not in r.text
        stored = await db.invoices.find_one({"id": row["id"]})
        assert stored["status"] == "paid" and stored["payment_evidence"]["provider"]["event_id"] == "evt_late"
        assert await _settle_rows(db) == []
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_settle"]
        assert outcome["outcome"] == "refused" and outcome["metadata"]["verdict"] == "already_settled"
    asyncio.run(scenario(check, monkeypatch))


def test_two_settles_at_once_settle_once(monkeypatch):
    """A second settle runs while the first's webhook function reads Stripe: one settles and records it; the other
    finds the invoice paid and says it was already settled. One row, one payment (the review of the settle PR)."""
    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        loop, second = asyncio.get_running_loop(), []

        async def settle_again():
            second.append(await _settle(db, row))
        fake.while_intent_read[2] = lambda: asyncio.run_coroutine_threadsafe(settle_again(), loop).result(timeout=60)
        capture_audit(monkeypatch, [])
        first = await _settle(db, row)
        assert second[0].status_code == 200 and second[0].json()["verdict"] == "settled", second[0].text
        assert first.status_code == 409 and "already settled" in first.text, first.text
        assert len(await _settle_rows(db)) == 1
        assert (await db.invoices.find_one({"id": row["id"]}))["status"] == "paid"
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("released_by", ["returned_transfer", "expiry", "returned_then_void"])
def test_a_bind_its_own_events_released_is_answered_as_such(monkeypatch, released_by):
    """A bound attempt that its own events released (a returned bank transfer, or an expiry) is not this invoice's
    attempt any more. The settle step does not apply, and the answer says why rather than calling it never bound (the
    review of the settle PR). Nothing is read or written."""
    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        rail = "card" if released_by == "expiry" else "bank_transfer"
        session = await _bound(c, db, row, fake, monkeypatch, rail)
        async with _hooks(db) as hook:
            if released_by != "expiry":
                events = [_event("evt_auth", "checkout.session.completed", session, row, payment_intent=INTENT,
                                 payment_status="unpaid"),
                          _event("evt_returned", "checkout.session.async_payment_failed", session, row,
                                 payment_intent=INTENT, payment_status="unpaid")]
            else:
                events = [_event("evt_expired", "checkout.session.expired", session, row, status="expired",
                                 payment_status="unpaid")]
            for event in events:
                assert (await hook.post(WEBHOOK, json=event)).status_code == 200
        if released_by == "returned_then_void":  # its status is said first (the second review)
            await db.invoices.update_one({"id": row["id"]}, {"$set": {"status": "void"}})
        released = await _state(db, row)
        assert released[0]["financial_command"] is None
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(db, row)
        if released_by == "returned_then_void":
            assert r.status_code == 409 and "This invoice is void" in r.text, r.text
        else:
            assert r.status_code == 409 and "its own events released it" in r.text, r.text
            assert "a later checkout on it is settled by its own payment events" in r.text
        assert "not bound by the checkout lookup" not in r.text
        assert fake.reads == [] and await _state(db, row) == released and await _settle_rows(db) == []
        assert not [a for a in sink if a["action"].startswith("admin.billing.invoice.checkout_settle")]
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("released_by,stopped", [("expiry", "before_the_receipt"), ("expiry", "after_the_receipt"),
                                                 ("returned_transfer", "before_the_receipt"),
                                                 ("returned_transfer", "after_the_receipt")])
def test_a_bind_its_own_events_are_still_releasing_is_answered_as_such(monkeypatch, released_by, stopped):
    """The whole-PR review of the settle PR: a bound attempt's expiry, or its returned transfer, applies, and the claim
    release that follows stops part way (before its receipt is written, or after), so the delivery fails and Stripe
    retries it. The settle step does not apply, and the answer says the attempt's own events are releasing it, that
    Stripe's retry finishes it (or a resend, if Stripe has stopped), never that it was not bound by the lookup nor that
    a later checkout can follow while the claim is held. Nothing is read or written (the eleventh review)."""
    from core import invoice_financial_commands as commands
    real, failures = commands.finish_webhook, []
    state = "expired" if released_by == "expiry" else "returned"

    async def stops(db_, invoice, obj, *, state):
        if not failures and state in ("expired", "returned"):
            failures.append(1)
            if stopped == "after_the_receipt":
                await db_[commands.COLLECTION].update_one({"_id": invoice["financial_command"]["id"]},
                                                          {"$set": {"state": state}})
            raise RuntimeError("connection reset during the release")
        return await real(db_, invoice, obj, state=state)

    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch, "card" if released_by == "expiry" else "bank_transfer")
        monkeypatch.setattr(commands, "finish_webhook", stops)
        async with _hooks(db) as hook:
            if released_by == "expiry":
                events = [("evt_expired", "checkout.session.expired", {"status": "expired", "payment_status": "unpaid"})]
            else:
                events = [("evt_auth", "checkout.session.completed", {"payment_intent": INTENT, "payment_status": "unpaid"}),
                          ("evt_returned", "checkout.session.async_payment_failed",
                           {"payment_intent": INTENT, "payment_status": "unpaid"})]
            codes = [(await hook.post(WEBHOOK, json=_event(eid, kind, session, row, **fields))).status_code
                     for eid, kind, fields in events]
        assert codes[-1] == 500, codes  # the release failed: Stripe retries the event
        held = await _state(db, row)
        assert held[0]["financial_command"] is not None
        assert held[1][-1]["state"] == (state if stopped == "after_the_receipt" else "provider_pending")
        if released_by == "returned_transfer":  # its invoice write lands before the release, and is all it leaves
            assert held[0]["settlement_status"] == "returned"
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(db, row)
        assert r.status_code == 409 and "their release of its claim has not finished" in r.text, r.text
        assert "resend that event" in r.text and "a later checkout" not in r.text, r.text
        assert "Dashboard for 15 days" in r.text and "stripe events resend" in r.text and "for 30" in r.text
        assert "older event cannot be resent" in r.text and "invoice then stays held" in r.text
        # Past the limits, a returned transfer's invoice stays held, and an expiry's is released by the checkout release
        # step (FF-33-R001 PR 5), written out.
        assert (" If it was a returned bank transfer, the invoice then stays held. If it was an expiry, release the "
                "invoice with the checkout release step (FF-33-R001 PR 5, Q4 on #1670).") in r.text, r.text
        assert "not bound by the checkout lookup" not in r.text
        assert fake.reads == [] and await _state(db, row) == held and await _settle_rows(db) == []
        assert not [a for a in sink if a["action"].startswith("admin.billing.invoice.checkout_settle")]
    asyncio.run(scenario(check, monkeypatch))


CLAIM_UNRELEASED = "but its checkout claim could not be confirmed released"  # the answer's words, written out


def _spy_on_settle(monkeypatch):
    """Every call of the webhook's settle function (the one path, Q33)."""
    from routes import barn_invoice_payments as hooks
    calls, real = [], hooks.mark_invoice_paid

    async def spy(db_, invoice_id, obj, **kwargs):
        calls.append(invoice_id)
        return await real(db_, invoice_id, obj, **kwargs)
    monkeypatch.setattr(hooks, "mark_invoice_paid", spy)
    return calls


@pytest.mark.parametrize("fails", ["whole_release", "after_the_receipt", "twice"])
def test_a_settle_whose_claim_release_fails_is_finished_by_running_it_again(monkeypatch, fails):
    """The reviews of the settle PR: the webhook's function writes the invoice paid and then releasing the checkout's
    claim fails, as a whole, after its receipt was written settled, or twice. The settle step says the invoice was
    settled and that running it again releases the claim; run again, it reads Stripe and calls the same function, whose
    already-paid branch releases it, and changes nothing else."""
    from core import invoice_financial_commands as commands
    real_finish, failures = commands.finish_webhook, []

    async def failing(db_, invoice, obj, *, state):
        if len(failures) < (2 if fails == "twice" else 1):
            failures.append(1)
            if fails == "after_the_receipt":  # its first write, the receipt, lands; the invoice's release does not
                await db_[commands.COLLECTION].update_one({"_id": invoice["financial_command"]["id"]},
                                                          {"$set": {"state": state}})
            raise RuntimeError("connection reset during the release")
        return await real_finish(db_, invoice, obj, state=state)

    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        calls = _spy_on_settle(monkeypatch)
        monkeypatch.setattr(commands, "finish_webhook", failing)
        sink = []
        capture_audit(monkeypatch, sink)
        first = await _settle(db, row)
        assert first.status_code == 500 and CLAIM_UNRELEASED in first.text, first.text
        assert "row could not be confirmed written" not in first.text  # its row was written
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_settle"]
        assert outcome["outcome"] == "uncertain" and outcome["metadata"]["verdict"] == "settled_claim_unreleased"
        assert outcome["metadata"]["after"] == {"status": "paid", "command_state": "provider_pending"}
        stuck = await db.invoices.find_one({"id": row["id"]})
        assert stuck["status"] == "paid" and stuck["financial_command"]["state"] == "provider_pending"
        command_id = stuck["financial_command"]["id"]
        if fails == "twice":  # the run again's own release fails too: it says so again
            again = await _settle(db, row)
            assert again.status_code == 500 and CLAIM_UNRELEASED in again.text, again.text
        reads = len(fake.reads)
        second = await _settle(db, row)
        assert second.status_code == 200 and second.json()["verdict"] == "claim_released", second.text
        assert len(fake.reads) > reads and len(calls) == (3 if fails == "twice" else 2)  # Stripe read, the same path
        done = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        assert done["financial_command"] is None and done["paid_at"] == stuck["paid_at"]
        assert {k: v for k, v in done.items() if k != "financial_command"} == {
            k: v for k, v in (await _strip(stuck)).items() if k != "financial_command"}
        assert (await db.invoice_financial_commands.find_one({"_id": command_id}))["state"] == "settled"
        # The step's own settle is recorded when its write lands, its claim then unreleased; the run again records the
        # release it made (the fourth review of the settle PR).
        rows = sorted(await _settle_rows(db), key=lambda r: r["created_at"])
        assert [(r["verdict"], r.get("claim_released"), r["payment_intent_id"]) for r in rows] == [
            ("settled", False, INTENT), ("claim_released", True, INTENT)]
        third = await _settle(db, row)
        assert third.status_code == 409 and "already settled" in third.text, third.text
    asyncio.run(scenario(check, monkeypatch))


async def _strip(row):
    return {k: v for k, v in row.items() if k != "_id"}


def test_a_settle_whose_write_lands_before_it_errors_tells_the_operator_to_run_it_again(monkeypatch):
    """The third review of the settle PR: the invoice is written paid but the call errors before saying so, with its
    claim still held. The step cannot confirm what happened, says to run it again, and run again it releases the
    claim."""
    from routes import barn_invoice_payments as hooks

    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        real = hooks.mark_invoice_paid

        async def lands_then_errors(db_, invoice_id, obj, **kwargs):
            monkeypatch.setattr(hooks, "mark_invoice_paid", real)
            await db_.invoices.update_one({"id": invoice_id}, {"$set": {"status": "paid", "paid_at": "2026-11-29T00:00:00+00:00",
                                                                        "stripe_payment_intent_id": INTENT}})
            raise RuntimeError("the reply to the write was lost")
        monkeypatch.setattr(hooks, "mark_invoice_paid", lands_then_errors)
        capture_audit(monkeypatch, [])
        first = await _settle(db, row)
        assert first.status_code == 500 and "Run it again" in first.text and CLAIM_UNRELEASED not in first.text, first.text
        second = await _settle(db, row)
        assert second.status_code == 200 and second.json()["verdict"] == "claim_released", second.text
        assert (await db.invoices.find_one({"id": row["id"]}))["financial_command"] is None
        assert [r["verdict"] for r in await _settle_rows(db)] == ["claim_released"]
    asyncio.run(scenario(check, monkeypatch))


def test_two_runs_again_at_once_release_the_claim_once(monkeypatch):
    """The fourth review of the settle PR: two runs again at once (a double click) on a claim a settle left held. One
    releases it and records that; the other finds nothing to release and says the invoice was already settled. A
    release is recorded by the call that made it, never inferred from the invoice."""
    from core import invoice_financial_commands as commands
    real_finish, failures = commands.finish_webhook, []

    async def fails_once(*args, **kwargs):
        if not failures:
            failures.append(1)
            raise RuntimeError("connection reset during the release")
        return await real_finish(*args, **kwargs)

    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        monkeypatch.setattr(commands, "finish_webhook", fails_once)
        capture_audit(monkeypatch, [])
        assert (await _settle(db, row)).status_code == 500
        loop, other = asyncio.get_running_loop(), []

        async def run_again():
            other.append(await _settle(db, row))
        reads = sum(1 for kind, _ in fake.reads if kind == "payment_intent")
        fake.while_intent_read[reads + 1] = lambda: asyncio.run_coroutine_threadsafe(run_again(), loop).result(timeout=60)
        first = await _settle(db, row)
        assert other[0].status_code == 200 and other[0].json()["verdict"] == "claim_released", other[0].text
        assert first.status_code == 409 and "claim was released while the settle step ran" in first.text, first.text
        assert [r["verdict"] for r in sorted(await _settle_rows(db), key=lambda r: r["created_at"])] == [
            "settled", "claim_released"]
    asyncio.run(scenario(check, monkeypatch))


def test_an_event_that_settled_during_the_read_but_left_its_claim_held_is_finished_by_the_settle(monkeypatch):
    """The fourth review of the settle PR: the payment event lands while the settle step reads Stripe, and its own claim
    release fails. The step finds the invoice paid with its claim held, so it calls the function, whose already-paid
    branch releases it, and records that release; it does not say "already settled, recorded nothing"."""
    from core import invoice_financial_commands as commands
    real_finish, failures = commands.finish_webhook, []

    async def fails_once(*args, **kwargs):
        if not failures:
            failures.append(1)
            raise RuntimeError("connection reset during the release")
        return await real_finish(*args, **kwargs)

    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        monkeypatch.setattr(commands, "finish_webhook", fails_once)
        loop = asyncio.get_running_loop()

        async def deliver():
            async with _hooks(db) as hook:  # the event's write lands, its release fails: Stripe would retry it
                assert (await hook.post(WEBHOOK, json=_late(session, row, "card"))).status_code == 500
        fake.while_read = lambda: asyncio.run_coroutine_threadsafe(deliver(), loop).result(timeout=60)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "claim_released", r.text
        stored = await db.invoices.find_one({"id": row["id"]})
        assert stored["status"] == "paid" and stored["financial_command"] is None
        assert stored["payment_evidence"]["provider"]["event_id"] == "evt_late"  # the event's settle, the step's release
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_settle"]
        assert outcome["metadata"]["before"]["status"] == "paid"  # the event paid it; this call only released the claim
        assert [(r["verdict"], r["claim_released"]) for r in await _settle_rows(db)] == [("claim_released", True)]
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("event_intent", [INTENT, "pi_other"])
def test_a_settle_during_its_events_own_read_leaves_that_delivery_recorded_ok(monkeypatch, event_intent):
    """The second review of the settle PR: a settle lands while the payment event's own Q37 check reads the
    PaymentIntent. The event's write then misses, and its function, reading the invoice again, finds it paid by this
    PaymentIntent: the delivery is recorded applied, not failed. An event naming another PaymentIntent is never taken
    for it (the third review)."""
    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        if event_intent != INTENT:
            fake.intents[event_intent] = {**fake.intents[INTENT], "id": event_intent}
        loop, settled = asyncio.get_running_loop(), []

        async def settle_meanwhile():
            settled.append(await _settle(db, row))
        fake.while_intent_read[1] = lambda: asyncio.run_coroutine_threadsafe(settle_meanwhile(), loop).result(timeout=60)
        capture_audit(monkeypatch, [])
        late = _late(session, row, "card")
        late["data"]["object"]["payment_intent"] = event_intent
        async with _hooks(db) as hook:
            assert (await hook.post(WEBHOOK, json=late)).status_code == 200
        assert settled[0].status_code == 200 and settled[0].json()["verdict"] == "settled", settled[0].text
        delivery = await db.barn_invoice_billing_events.find_one({"id": "evt_late"})
        assert delivery["processing_status"] == ("ok" if event_intent == INTENT else "failed"), delivery
        assert (await db.invoices.find_one({"id": row["id"]}))["status"] == "paid" and len(await _settle_rows(db)) == 1
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("event_intent", [INTENT, "pi_other"])
def test_an_event_finishes_a_release_its_settle_left_undone(monkeypatch, event_intent):
    """The third review of the settle PR: a settle lands while the payment event reads its PaymentIntent, and the
    settle's claim release fails. The event's write then misses; reading the invoice again, it finds it paid by this
    PaymentIntent and releases the claim, as its already-paid branch would, so the delivery is recorded applied and
    nothing is left held."""
    from core import invoice_financial_commands as commands
    real_finish, failures = commands.finish_webhook, []

    async def fails_once(*args, **kwargs):
        if not failures:
            failures.append(1)
            raise RuntimeError("connection reset during the release")
        return await real_finish(*args, **kwargs)

    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        monkeypatch.setattr(commands, "finish_webhook", fails_once)
        loop, settled = asyncio.get_running_loop(), []

        async def settle_meanwhile():
            settled.append(await _settle(db, row))
        fake.while_intent_read[1] = lambda: asyncio.run_coroutine_threadsafe(settle_meanwhile(), loop).result(timeout=60)
        if event_intent != INTENT:  # an event naming another PaymentIntent is never taken for this payment
            fake.intents[event_intent] = {**fake.intents[INTENT], "id": event_intent}
        late = _late(session, row, "card")
        late["data"]["object"]["payment_intent"] = event_intent
        capture_audit(monkeypatch, [])
        async with _hooks(db) as hook:
            assert (await hook.post(WEBHOOK, json=late)).status_code == 200
        assert settled[0].status_code == 500 and CLAIM_UNRELEASED in settled[0].text, settled[0].text
        delivery = await db.barn_invoice_billing_events.find_one({"id": "evt_late"})
        stored = await db.invoices.find_one({"id": row["id"]})
        assert stored["status"] == "paid"
        if event_intent == INTENT:
            assert delivery["processing_status"] == "ok" and stored["financial_command"] is None
        else:
            assert delivery["processing_status"] == "failed" and stored["financial_command"]["state"] == "provider_pending"
    asyncio.run(scenario(check, monkeypatch))


def _finish_hooked(monkeypatch, meanwhile):
    """`finish`, with `meanwhile` awaited once, just before the first release it is asked for."""
    from core import invoice_financial_commands as commands
    real, state = commands.finish, {"armed": True}

    async def hooked(*args, **kwargs):
        if state.pop("armed", False):
            await meanwhile()
        return await real(*args, **kwargs)
    monkeypatch.setattr(commands, "finish", hooked)


def _fail_release_once(monkeypatch):
    from core import invoice_financial_commands as commands
    real, failures = commands.finish_webhook, []

    async def fails_once(*args, **kwargs):
        if not failures:
            failures.append(1)
            raise RuntimeError("connection reset during the release")
        return await real(*args, **kwargs)
    monkeypatch.setattr(commands, "finish_webhook", fails_once)


def test_two_runs_again_that_both_reach_the_release_record_it_once(monkeypatch):
    """The fifth review of the settle PR: two runs again both read the invoice with its claim held, and both ask
    `finish` to release it. Only the one whose release moved the claim records it; the other's matched nothing, and it
    says the invoice was already settled."""
    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        _fail_release_once(monkeypatch)
        capture_audit(monkeypatch, [])
        assert (await _settle(db, row)).status_code == 500
        other = []

        async def run_again():
            other.append(await _settle(db, row))
        _finish_hooked(monkeypatch, run_again)
        first = await _settle(db, row)
        assert other[0].status_code == 200 and other[0].json()["verdict"] == "claim_released", other[0].text
        assert first.status_code == 409 and "claim was released while the settle step ran" in first.text, first.text
        assert [r["verdict"] for r in sorted(await _settle_rows(db), key=lambda r: r["created_at"])] == [
            "settled", "claim_released"]
    asyncio.run(scenario(check, monkeypatch))


def test_a_release_made_by_the_webhook_functions_reread_is_recorded(monkeypatch):
    """The fifth review of the settle PR: the payment event lands while the step's own function reads the
    PaymentIntent, and the event's release fails. The step's write then misses; its function, reading the invoice
    again, finds it paid by this PaymentIntent with its claim held, and releases it. That release is this call's, so
    it is recorded as such."""
    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        _fail_release_once(monkeypatch)
        loop = asyncio.get_running_loop()

        async def deliver():
            async with _hooks(db) as hook:  # its write lands, its release fails
                assert (await hook.post(WEBHOOK, json=_late(session, row, "card"))).status_code == 500
        fake.while_intent_read[2] = lambda: asyncio.run_coroutine_threadsafe(deliver(), loop).result(timeout=60)
        capture_audit(monkeypatch, [])
        r = await _settle(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "claim_released", r.text
        assert r.json()["payment_intent_id"] == INTENT, r.text
        assert (await db.invoices.find_one({"id": row["id"]}))["financial_command"] is None
        assert [(r["verdict"], r["payment_intent_id"]) for r in await _settle_rows(db)] == [("claim_released", INTENT)]
    asyncio.run(scenario(check, monkeypatch))


def test_a_settle_whose_release_its_event_made_first_is_settled(monkeypatch):
    """The fifth review of the settle PR: the step's write lands, and its payment event's already-paid branch releases
    the claim before the step's own release, which then moves nothing. The step's settle is recorded, with its release
    not its own, and the answer is settled: there is nothing for a run again to do."""
    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)

        async def deliver():
            async with _hooks(db) as hook:
                assert (await hook.post(WEBHOOK, json=_late(session, row, "card"))).status_code == 200
        _finish_hooked(monkeypatch, deliver)
        capture_audit(monkeypatch, [])
        r = await _settle(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "settled", r.text
        assert (await db.invoices.find_one({"id": row["id"]}))["financial_command"] is None
        assert [(r["verdict"], r["claim_released"]) for r in await _settle_rows(db)] == [("settled", False)]
    asyncio.run(scenario(check, monkeypatch))


def test_a_settle_whose_row_cannot_be_written_says_so(monkeypatch):
    """The fifth review of the settle PR: the settle happens and its billing-actions row cannot be written. The answer
    says the invoice is settled and that its row is missing, the audit log keeping the record."""
    from core import invoice_checkout_lookup as lookup_mod
    real = lookup_mod.insert_row

    async def no_settle_rows(db_, entry):
        if entry.get("action") == "invoice.checkout_settle":
            raise RuntimeError("the billing actions store is unavailable")
        return await real(db_, entry)
    monkeypatch.setattr(lookup_mod, "insert_row", no_settle_rows)

    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["verdict"] == "settled" and body["action"] is None and body["row_recorded"] is False
        assert "row could not be confirmed written" in body["next_step"], body  # it may exist (CodeRabbit on #1783)
        assert body["audit"]["audit_action_id"] in body["next_step"] and "settle_id" in body["next_step"], body
        assert "metadata.action_id" in body["next_step"]  # the field the audit rows carry it in (the seventh review)
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_settle"]
        assert outcome["outcome"] == "success" and outcome["metadata"]["row_recorded"] is False
    asyncio.run(scenario(check, monkeypatch))


def test_a_settle_whose_row_and_release_both_fail_says_both(monkeypatch):
    """The sixth review of the settle PR: the settle's write lands, its row cannot be written and its release fails.
    The 500 says the invoice was settled, to run the step again for the claim, and that its row is missing, naming the
    audit action that records it."""
    from core import invoice_checkout_lookup as lookup_mod
    real = lookup_mod.insert_row

    async def no_settle_rows(db_, entry):
        if entry.get("action") == "invoice.checkout_settle":
            raise RuntimeError("the billing actions store is unavailable")
        return await real(db_, entry)
    monkeypatch.setattr(lookup_mod, "insert_row", no_settle_rows)

    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        _fail_release_once(monkeypatch)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(db, row)
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_settle"]
        assert r.status_code == 500 and CLAIM_UNRELEASED in r.text and "row could not be confirmed written" in r.text, \
            r.text
        assert outcome["metadata"]["action_id"] in r.text
    asyncio.run(scenario(check, monkeypatch))


def _other_event(session, row):
    """The bound session's paid event, naming another PaymentIntent."""
    late = _late(session, row, "card")
    late["data"]["object"]["payment_intent"] = "pi_other"
    return late


def _deliver_at(fake, monkeypatch, db, when, event, *, code=200, then=None):
    """Deliver `event` while the settle step runs: during its read of the session, just before it calls the webhook's
    function, or during that function's own PaymentIntent read; `then` is awaited just after."""
    from routes import barn_invoice_payments as hooks
    real, loop = hooks.mark_invoice_paid, asyncio.get_running_loop()

    async def deliver():
        async with _hooks(db) as hook:
            assert (await hook.post(WEBHOOK, json=event)).status_code == code
        if then:
            await then()
    if when == "just_before_the_call":
        async def event_first(db_, invoice_id, obj, **kwargs):
            monkeypatch.setattr(hooks, "mark_invoice_paid", real)
            await deliver()
            return await real(db_, invoice_id, obj, **kwargs)
        monkeypatch.setattr(hooks, "mark_invoice_paid", event_first)
        return
    meanwhile = lambda: asyncio.run_coroutine_threadsafe(deliver(), loop).result(timeout=60)  # noqa: E731
    if when == "during_the_session_read":
        fake.while_read = meanwhile
    else:
        fake.while_intent_read[2] = meanwhile


ANOTHER = "the invoice is recorded paid by another payment, not this session's PaymentIntent"  # the words, written out


@pytest.mark.parametrize("when", ["during_the_session_read", "just_before_the_call", "during_the_functions_read"])
def test_an_invoice_its_event_paid_with_another_payment_intent_is_held_and_named(monkeypatch, when):
    """The sixth and seventh reviews of the settle PR: an event for the bound session naming another PaymentIntent
    settles the invoice, releasing its claim, while the step runs. The invoice is paid, but not by this session's
    PaymentIntent, so at each of the three points the step meets it the answer is held with that named, never "already
    settled", and nothing is recorded. (An event whose release failed: the two tests after this one.)"""
    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        fake.intents["pi_other"] = {**fake.intents[INTENT], "id": "pi_other"}
        _deliver_at(fake, monkeypatch, db, when, _other_event(session, row))
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(db, row)
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert (detail["verdict"], detail["differs"]) == ("held", ["invoice_paid_by_another_payment_intent"]), detail
        assert ANOTHER in detail["next_step"], detail
        # Paid already: never "nothing was settled" of it (the whole-PR review).
        assert detail["next_step"].startswith("Nothing was changed") and "already recorded paid" in detail[
            "next_step"], detail
        assert await _settle_rows(db) == []
        stored = await db.invoices.find_one({"id": row["id"]})
        assert (stored["status"], stored["stripe_payment_intent_id"]) == ("paid", "pi_other")
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_settle"]
        assert outcome["outcome"] == "refused" and outcome["metadata"]["verdict"] == "held"
        assert outcome["metadata"]["after"] == {"status": "paid", "command_state": None}  # as the step last read it
    asyncio.run(scenario(check, monkeypatch))


def test_an_event_with_another_payment_intent_that_left_its_claim_held_is_held_and_left_for_its_retry(monkeypatch):
    """The seventh review of the settle PR: that event lands while the step reads the session, and its own claim
    release fails. The step does not act on an invoice another PaymentIntent paid: it answers held without calling the
    webhook's function, and the claim is left for the event's retry, whose already-paid branch releases it."""
    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        fake.intents["pi_other"] = {**fake.intents[INTENT], "id": "pi_other"}
        _fail_release_once(monkeypatch)
        _deliver_at(fake, monkeypatch, db, "during_the_session_read", _other_event(session, row), code=500)
        calls = _spy_on_settle(monkeypatch)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(db, row)
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["differs"] == ["invoice_paid_by_another_payment_intent"], r.text
        assert calls == [row["id"]] and await _settle_rows(db) == []  # the event's call only
        assert (await db.invoices.find_one({"id": row["id"]}))["financial_command"]["state"] == "provider_pending"
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_settle"]
        assert outcome["metadata"]["after"] == {"status": "paid", "command_state": "provider_pending"}
        again = await _settle(db, row)  # a run again, the claim still held: the same answer
        assert again.status_code == 409 and again.json()["detail"]["differs"] == [
            "invoice_paid_by_another_payment_intent"], again.text
        async with _hooks(db) as hook:  # Stripe retries the event
            assert (await hook.post(WEBHOOK, json=_other_event(session, row))).status_code == 200
        assert (await db.invoices.find_one({"id": row["id"]}))["financial_command"] is None
        # Settled, and refused before Stripe is read: the answer names the payment the invoice records (the eighth
        # review), so it does not read as this session's.
        last = await _settle(db, row)
        assert last.status_code == 409 and "already settled" in last.text and "PaymentIntent pi_other" in last.text, \
            last.text
        assert "has not compared this checkout's payment" in last.text, last.text  # the ninth review
    asyncio.run(scenario(check, monkeypatch))


def test_a_claim_on_an_invoice_another_payment_intent_paid_is_left_for_its_own_event(monkeypatch):
    """The seventh and eighth reviews of the settle PR: that event (its release failing) lands after the step's last
    read of the invoice and before it calls the webhook's function. The function's already-paid branch releases a
    lookup-bound claim only for the payment the invoice records, so it leaves this one: the step answers held and
    records nothing, and the event's retry releases the claim."""
    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        fake.intents["pi_other"] = {**fake.intents[INTENT], "id": "pi_other"}
        _fail_release_once(monkeypatch)
        _deliver_at(fake, monkeypatch, db, "just_before_the_call", _other_event(session, row), code=500)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(db, row)
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["differs"] == ["invoice_paid_by_another_payment_intent"], r.text
        assert await _settle_rows(db) == []
        assert (await db.invoices.find_one({"id": row["id"]}))["financial_command"]["state"] == "provider_pending"
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_settle"]
        assert outcome["outcome"] == "refused" and outcome["metadata"]["verdict"] == "held"
        assert outcome["metadata"]["after"] == {"status": "paid", "command_state": "provider_pending"}
        async with _hooks(db) as hook:  # Stripe retries the event
            assert (await hook.post(WEBHOOK, json=_other_event(session, row))).status_code == 200
        assert (await db.invoices.find_one({"id": row["id"]}))["financial_command"] is None
    asyncio.run(scenario(check, monkeypatch))


def test_a_payment_event_naming_another_payment_intent_never_releases_a_bound_claim(monkeypatch):
    """The eighth review of the settle PR: the step settles the invoice with this session's PaymentIntent and its claim
    release fails. A payment event for the bound session naming another PaymentIntent then finds the invoice paid: it
    is not this payment, so it leaves the claim held and its delivery is recorded failed. The step run again releases
    the claim."""
    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        _fail_release_once(monkeypatch)
        capture_audit(monkeypatch, [])
        assert (await _settle(db, row)).status_code == 500
        async with _hooks(db) as hook:
            assert (await hook.post(WEBHOOK, json=_other_event(session, row))).status_code == 200
        delivery = await db.barn_invoice_billing_events.find_one({"id": "evt_late"})
        assert delivery["processing_status"] == "failed", delivery
        stored = await db.invoices.find_one({"id": row["id"]})
        assert stored["stripe_payment_intent_id"] == INTENT
        assert stored["financial_command"]["state"] == "provider_pending"
        again = await _settle(db, row)
        assert again.status_code == 200 and again.json()["verdict"] == "claim_released", again.text
        assert (await db.invoices.find_one({"id": row["id"]}))["financial_command"] is None
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("features", ["", "checkout_lookup"], ids=["switch_off", "switch_on"])
def test_an_ordinary_checkouts_late_event_still_releases_its_claim_whatever_its_payment_intent(monkeypatch, features):
    """The eighth review of the settle PR: only a session the checkout lookup bound has its claim kept from another
    PaymentIntent's event. An ordinary checkout's already-paid branch is unchanged: a later event releases a claim its
    first event left held, with the lookup's switch off or on, and no PaymentIntent is read."""
    from test_invoice_checkout_lookup import _Stripe as _Plain

    async def check(c, db, actors, actor):
        fake = _Plain(lose_reply=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db, features=features)
        assert (await _checkout(c, row)).status_code == 200
        session = fake.sessions[0]
        session.update(status="complete", payment_status="paid")
        _fail_release_once(monkeypatch)
        first = _event("evt_first", "checkout.session.completed", session, row, payment_intent=INTENT,
                       payment_status="paid")
        async with _hooks(db) as hook:
            assert (await hook.post(WEBHOOK, json=first)).status_code == 500  # its release fails
            stuck = await db.invoices.find_one({"id": row["id"]})
            assert stuck["status"] == "paid" and stuck["financial_command"] is not None
            assert (await hook.post(WEBHOOK, json=_other_event(session, row))).status_code == 200
        assert (await db.invoices.find_one({"id": row["id"]}))["financial_command"] is None
        assert fake.intent_reads == []
    asyncio.run(scenario(check, monkeypatch))


def _read_back_fails(monkeypatch, invoice_id, hits):
    """From here on, every read of this invoice fails, counted in `hits`: armed once the webhook's function has
    returned, so only the settle step's read after it is hit (CodeRabbit on #1783)."""
    from motor.motor_asyncio import AsyncIOMotorCollection
    real_find_one = AsyncIOMotorCollection.find_one

    def read_back_fails(self, *args, **kwargs):
        if self.name == "invoices" and args and args[0] == {"id": invoice_id}:
            hits.append(1)

            async def fail():
                raise RuntimeError("the invoice store is unavailable")
            return fail()
        return real_find_one(self, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "find_one", read_back_fails)
    return lambda: monkeypatch.setattr(AsyncIOMotorCollection, "find_one", real_find_one)


@pytest.mark.parametrize("case", ["paid_by_this", "paid_by_another", "refused", "refused_paid_by_another"])
def test_an_invoice_that_cannot_be_read_again_is_answered_for_what_is_known(monkeypatch, case):
    """The seventh and eighth reviews of the settle PR: the webhook's function wrote nothing, and the step cannot read
    the invoice again. When the function answered the invoice already paid, which payment paid it is not known, so the
    step assumes nothing and says this run wrote nothing (500, recorded uncertain). When the function refused, its
    refusal is the answer: held, with nothing written."""
    from routes import barn_invoice_payments as hooks
    real, restore, hits = hooks.mark_invoice_paid, [], []

    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        fake.intents["pi_other"] = {**fake.intents[INTENT], "id": "pi_other"}
        if case == "refused":  # the function refuses: the stored charge no longer matches Stripe's
            await db.invoices.update_one({"id": row["id"]}, {"$inc": {"amount_charged_cents": 1}})
        if case == "refused_paid_by_another":  # that event's release fails, so the function refuses this payment
            _fail_release_once(monkeypatch)

        async def call_then_fail(db_, invoice_id, obj, **kwargs):
            monkeypatch.setattr(hooks, "mark_invoice_paid", real)
            if case != "refused":
                event = (_other_event(session, row) if case in ("paid_by_another", "refused_paid_by_another")
                         else _late(session, row, "card"))
                async with _hooks(db) as hook:
                    code = 500 if case == "refused_paid_by_another" else 200
                    assert (await hook.post(WEBHOOK, json=event)).status_code == code
            answer = await real(db_, invoice_id, obj, **kwargs)
            restore.append(_read_back_fails(monkeypatch, invoice_id, hits))
            return answer
        monkeypatch.setattr(hooks, "mark_invoice_paid", call_then_fail)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(db, row)
        restore[0]()
        assert hits, "the read after the function never failed"  # the fault fired (CodeRabbit on #1783)
        assert await _settle_rows(db) == []
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_settle"]
        if case == "refused":
            assert r.status_code == 409, r.text
            assert r.json()["detail"]["differs"] == ["invoice_payment_evidence_mismatch"], r.text
            assert outcome["outcome"] == "refused" and outcome["metadata"]["verdict"] == "held"
            assert outcome["metadata"]["after"] == {"status": "not_read", "command_state": "not_read"}, outcome
        elif case == "refused_paid_by_another":
            # The function's refusal says the invoice is paid, by another payment: the held answer says so, and the
            # note says the invoice was not read, never that it is as it began (the eleventh review).
            detail = r.json()["detail"]
            assert r.status_code == 409 and detail["differs"] == ["invoice_paid_by_another_payment_intent"], r.text
            assert detail["next_step"].startswith("Nothing was changed") and "already recorded paid" in detail[
                "next_step"], detail
            assert outcome["outcome"] == "refused" and outcome["metadata"]["after"] == {
                "status": "not_read", "command_state": "not_read"}, outcome
        else:
            assert r.status_code == 500 and "could not read it again" in r.text and "wrote nothing" in r.text, r.text
            assert outcome["outcome"] == "uncertain" and outcome["metadata"]["verdict"] == "unknown"
            assert outcome["metadata"].get("after") == {"status": "not_read", "command_state": "not_read"}
    asyncio.run(scenario(check, monkeypatch))


def test_a_run_again_the_function_refuses_with_its_claim_still_held_is_held(monkeypatch):
    """The seventh review of the settle PR: a settle left its claim held, and the run again's webhook function refuses
    (here the invoice's stored charge no longer matches Stripe's). The claim is still held, so the answer is held with
    the function's refusal, never that the claim was released meanwhile."""
    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        _fail_release_once(monkeypatch)
        capture_audit(monkeypatch, [])
        assert (await _settle(db, row)).status_code == 500
        await db.invoices.update_one({"id": row["id"]}, {"$inc": {"amount_charged_cents": 1}})
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(db, row)
        assert r.status_code == 409 and "claim was released while" not in r.text, r.text
        detail = r.json()["detail"]
        assert (detail["verdict"], detail["differs"]) == ("held", ["invoice_payment_evidence_mismatch"]), detail
        assert detail["next_step"].startswith("Nothing was changed") and "already recorded paid" in detail[
            "next_step"], detail  # the invoice is settled; only its claim is held (the whole-PR review)
        assert (await db.invoices.find_one({"id": row["id"]}))["financial_command"]["state"] == "provider_pending"
        assert [r["verdict"] for r in await _settle_rows(db)] == ["settled"]  # the first settle's only
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_settle"]
        assert outcome["outcome"] == "refused" and outcome["metadata"]["verdict"] == "held"
        assert outcome["metadata"]["after"] == {"status": "paid", "command_state": "provider_pending"}
    asyncio.run(scenario(check, monkeypatch))


def test_a_paid_invoice_that_a_new_claim_holds_is_answered_already_settled(monkeypatch):
    """The fifth review of the settle PR: the payment event settles the invoice while Stripe is read, and another claim
    (a refund, say) is taken on it before the step reads it again. The webhook's function refuses that claim; the
    invoice is paid, so the answer is "already settled", never "held, check this payment"."""
    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        loop = asyncio.get_running_loop()

        async def deliver_then_claim():
            async with _hooks(db) as hook:
                assert (await hook.post(WEBHOOK, json=_late(session, row, "card"))).status_code == 200
            await db.invoices.update_one({"id": row["id"]}, {"$set": {"financial_command": {
                "id": "cmd_refund", "kind": "refund", "state": "processing"}}})
        fake.while_read = lambda: asyncio.run_coroutine_threadsafe(deliver_then_claim(), loop).result(timeout=60)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(db, row)
        detail = r.json()["detail"]
        assert r.status_code == 409 and isinstance(detail, str) and "already settled" in detail, r.text  # not "held"
        assert await _settle_rows(db) == []
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_settle"]
        assert outcome["metadata"]["refusal"] == "invoice_command_requires_reconciliation"  # the function's, kept
    asyncio.run(scenario(check, monkeypatch))


# What keeps the settle from running (Q33: the PaymentIntent succeeded; its amount, currency and destination are the
# claim's; it belongs to the bound session), and the differences each case is answered with.
HELD = {
    "never_paid": (lambda fake, s: None, ["session_not_paid", "payment_intent_missing"]),
    "bank_transfer_still_settling": (
        lambda fake, s: (fake.pay(s, status="processing", latest_charge=None), s.update(payment_status="unpaid")),
        ["session_not_paid", "payment_intent_not_succeeded"]),
    "intent_not_succeeded": (lambda fake, s: fake.pay(s, status="requires_action"), ["payment_intent_not_succeeded"]),
    "other_amount": (lambda fake, s: fake.pay(s, amount=s["amount_total"] + 1), ["amount"]),
    "session_other_amount": (lambda fake, s: (fake.pay(s), s.update(amount_total=s["amount_total"] + 1)), ["amount"]),
    "other_currency": (lambda fake, s: fake.pay(s, currency="eur"), ["currency"]),
    "other_destination": (lambda fake, s: fake.pay(s, transfer_data={"destination": "acct_someone_else"}),
                          ["destination"]),
    "names_another_invoice": (lambda fake, s: fake.pay(s, metadata={"equinesync_invoice_id": "inv_other"}),
                              ["payment_intent_names_another_invoice"]),
    "another_sessions_intent": (lambda fake, s: fake.pay(s, id="pi_other"), ["payment_intent_not_the_sessions"]),
    "stripe_returns_another_session": (lambda fake, s: (fake.pay(s), setattr(fake, "substitute", {**s, "id": "cs_other"})),
                                       ["session"]),
}


@pytest.mark.parametrize("case", list(HELD))
def test_nothing_is_settled_unless_stripe_shows_the_bound_session_paid_as_claimed(monkeypatch, case):
    """Q33: anything other than a succeeded PaymentIntent of the bound session, for the claim's amount, currency and
    destination, is reported and nothing is written."""
    make, differs = HELD[case]

    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        make(fake, session)
        held = await _state(db, row)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(db, row)
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert (detail["verdict"], detail["settled"], detail["differs"]) == ("held", False, differs)
        assert detail["next_step"].startswith("Nothing was settled") and "The invoice was not changed" in detail["next_step"]
        assert await _state(db, row) == held and await _settle_rows(db) == []
        assert fake.reads[0] == ("session", session["id"])
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_settle"]
        assert (outcome["outcome"], outcome["metadata"]["verdict"], outcome["metadata"]["differs"]) == (
            "refused", "held", differs)
    asyncio.run(scenario(check, monkeypatch))


def _check_latest_charge(monkeypatch, make_charge, differs):
    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        latest = make_charge(session["amount_total"])
        intent = fake.pay(session, latest_charge=latest)
        if latest is OMITTED:
            del intent["latest_charge"]
        held = await _state(db, row)
        assert held[0]["status"] == "open" and held[0]["financial_command"]["state"] == "provider_pending"
        audit = []
        capture_audit(monkeypatch, audit)
        response = await _settle(db, row)
        assert_charge_answer(response, differs)
        if differs is None:
            assert audit == []
        else:
            assert [entry["action"] for entry in audit] == ["admin.billing.invoice.checkout_settle" + ".intent", "admin.billing.invoice.checkout_settle"]
            assert audit[-1]["outcome"] == "refused"
        assert await _state(db, row) == held
        assert await _settle_rows(db) == []
        assert fake.reads == [("session", session["id"]), ("payment_intent", INTENT)]
        assert len(fake.created) == 1
    asyncio.run(scenario(check, monkeypatch))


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
    """Q37 on #1670, through the one settle path: should the step's own destination check pass a payment to another
    account than the one recorded, the webhook's function still holds it, and nothing is written."""
    from core import checkout_settle as settle_mod
    real = settle_mod.differences
    monkeypatch.setattr(settle_mod, "differences", lambda *a, **k: [d for d in real(*a, **k) if d != "destination"])

    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session, transfer_data={"destination": "acct_someone_else"})
        held = await _state(db, row)
        capture_audit(monkeypatch, [])
        r = await _settle(db, row)
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["differs"] == ["invoice_destination_requires_reconciliation"]
        assert await _state(db, row) == held and await _settle_rows(db) == []
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("case", ["never_looked_up", "reply_arrived", "lookup_found_nothing"])
def test_only_a_checkout_the_lookup_bound_is_settled(monkeypatch, case):
    """Q33 settles a bound attempt only: an ordinary checkout, or a held one the lookup has not bound, is settled by
    its own events. Nothing is read or written."""
    async def check(c, db, actors, actor):
        fake = _Paid(lose_reply=case != "reply_arrived", make_session=case != "lookup_found_nothing")
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        if case == "reply_arrived":
            assert (await _checkout(c, row)).status_code == 200
            fake.pay(fake.sessions[-1])
        else:
            await _lose_reply(c, db, row)
            if case == "lookup_found_nothing":
                capture_audit(monkeypatch, [])
                assert (await _lookup(db, row)).json()["verdict"] == "not_found"
        before = await _state(db, row)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(db, row)
        assert r.status_code == 409 and "not bound by the checkout lookup" in r.text, r.text
        assert fake.reads == [] and await _state(db, row) == before and await _settle_rows(db) == []
        assert not [a for a in sink if a["action"].startswith("admin.billing.invoice.checkout_settle")]
    asyncio.run(scenario(check, monkeypatch))


# Records a bind writes together, each changed on its own (the whole-PR review: defence in depth, which nothing in the
# app does today, so each is shown refused rather than trusted).
DISAGREE = {
    "invoice_names_another_session": ("invoices", "stripe_checkout_session_id", "cs_other"),
    "receipt_names_another_session": ("invoice_financial_commands", "session_id", "cs_other"),
    "receipt_names_another_lookup": ("invoice_financial_commands", "bound_by_lookup", "lookup_other"),
}


@pytest.mark.parametrize("case", list(DISAGREE))
def test_a_bind_whose_records_disagree_is_not_settled(monkeypatch, case):
    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        collection, field, value = DISAGREE[case]
        command_id = (await db.invoices.find_one({"id": row["id"]}))["financial_command"]["id"]
        where = {"id": row["id"]} if collection == "invoices" else {"_id": command_id}
        await db[collection].update_one(where, {"$set": {field: value}})
        before = await _state(db, row)
        capture_audit(monkeypatch, [])
        r = await _settle(db, row)
        assert r.status_code == 409 and "not bound by the checkout lookup" in r.text, r.text
        assert fake.reads == [] and await _state(db, row) == before and await _settle_rows(db) == []
    asyncio.run(scenario(check, monkeypatch))


def test_a_paid_invoice_whose_claim_is_not_awaiting_its_payment_is_already_settled(monkeypatch):
    """Only a bound claim left awaiting its payment (`provider_pending`) on a paid invoice is a run again's to finish
    (the whole-PR review): a claim in any other state is refused before Stripe is read."""
    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        await db.invoices.update_one({"id": row["id"]}, {"$set": {
            "status": "paid", "stripe_payment_intent_id": INTENT, "financial_command.state": "processing"}})
        capture_audit(monkeypatch, [])
        r = await _settle(db, row)
        assert r.status_code == 409 and "already settled" in r.text, r.text
        assert fake.reads == [] and await _settle_rows(db) == []
    asyncio.run(scenario(check, monkeypatch))


def test_what_must_match_is_never_taken_as_matching_when_missing():
    """`differences` (the whole-PR review): a claim with no amount, no currency or no recorded destination, and a
    session in another currency, are differences, never matches."""
    from core import checkout_settle as settle
    session = {"id": "cs_1", "payment_status": "paid", "payment_intent": "pi_1", "amount_total": 1000, "currency": "usd"}
    intent = {"id": "pi_1", "status": "succeeded", "amount": 1000, "currency": "usd", "latest_charge": charge(),
              "metadata": {"equinesync_invoice_id": "inv_1"}, "transfer_data": {"destination": "acct_1"}}
    claim = {"session_id": "cs_1", "invoice_id": "inv_1", "invoice_key": "equinesync_invoice_id",
             "amount_cents": 1000, "currency": "usd", "destination": "acct_1"}
    assert settle.differences(session, intent, **claim) == []
    assert settle.differences(session, intent, **{**claim, "amount_cents": None}) == ["amount"]
    assert settle.differences(session, intent, **{**claim, "currency": None}) == ["currency"]
    assert settle.differences(session, intent, **{**claim, "destination": None}) == ["destination"]
    assert settle.differences({**session, "currency": "eur"}, intent, **claim) == ["currency"]
    assert settle.differences(session, {**intent, "transfer_data": {}}, **{**claim, "destination": None}) == [
        "destination"]  # none recorded and none at Stripe is not a match
    # Nor is an amount or a currency missing from the claim and from Stripe's record alike.
    assert settle.differences({**session, "amount_total": None}, {**intent, "amount": None},
                              **{**claim, "amount_cents": None}) == ["amount"]
    assert settle.differences({**session, "currency": None}, {**intent, "currency": None},
                              **{**claim, "currency": None}) == ["currency"]


def test_a_missing_invoice_is_not_found(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Paid()
        await _setup(c, actors, actor, monkeypatch, fake, db=db)
        capture_audit(monkeypatch, [])
        r = await _settle(db, {"id": "inv_missing"})
        assert r.status_code == 404 and fake.reads == [], r.text
    asyncio.run(scenario(check, monkeypatch))


def test_stripe_unreadable_or_unconfigured_changes_nothing(monkeypatch):
    from core.stripe_client import stripe_client as real_client

    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        held = await _state(db, row)
        capture_audit(monkeypatch, [])
        fake.read_error = stripe.APIConnectionError("Read timed out")
        r = await _settle(db, row)
        assert r.status_code == 502 and "Stripe could not be read" in r.text, r.text
        assert await _state(db, row) == held and await _settle_rows(db) == []
        fake.read_error = None
        monkeypatch.setattr("routes.admin_billing_actions.stripe_client", real_client)
        monkeypatch.delenv("STRIPE_API_KEY", raising=False)
        r = await _settle(db, row)
        assert r.status_code == 503 and "Stripe is not configured" in r.text, r.text
        assert await _state(db, row) == held and await _settle_rows(db) == []
    asyncio.run(scenario(check, monkeypatch))


def test_an_audit_store_that_cannot_take_the_intent_settles_nothing(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        held = await _state(db, row)
        capture_audit(monkeypatch, [])
        from core import audit as audit_mod

        async def unavailable(**kwargs):
            raise audit_mod.AuditUnavailable(kwargs.get("action"))
        monkeypatch.setattr("core.audit.record_required", unavailable)
        r = await _settle(db, row)
        assert r.status_code == 503, r.text
        assert await _state(db, row) == held and await _settle_rows(db) == []
    asyncio.run(scenario(check, monkeypatch))


def test_a_settle_that_cannot_be_confirmed_is_recorded_uncertain(monkeypatch):
    """Once the settle function is called its write may exist: an error there is audited `uncertain`, and the
    operator is told to run the step again, which settles only once."""
    from routes import barn_invoice_payments as hooks
    real = hooks.mark_invoice_paid

    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)

        async def lost(*args, **kwargs):
            raise RuntimeError("connection reset during the write")
        monkeypatch.setattr(hooks, "mark_invoice_paid", lost)
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(db, row)
        assert r.status_code == 500 and "could not confirm" in r.text, r.text
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_settle"]
        assert outcome["outcome"] == "uncertain"
        monkeypatch.setattr(hooks, "mark_invoice_paid", real)  # run again, as the answer says (the whole-PR review)
        again = await _settle(db, row)
        assert again.status_code == 200 and again.json()["verdict"] == "settled", again.text
        assert (await _settle(db, row)).status_code == 409  # and only once
        assert [r["verdict"] for r in await _settle_rows(db)] == ["settled"]
    asyncio.run(scenario(check, monkeypatch))


def test_a_stripe_failure_inside_the_webhooks_check_is_answered_unreadable(monkeypatch):
    """The whole-PR review of the settle PR: the webhook's function reads the PaymentIntent for its destination check
    (Q34, Q37) before it writes anything, and Stripe fails that read. Nothing was written, so the step answers that
    Stripe could not be read (502), recorded refused, never "could not confirm". Run again, it settles."""
    async def check(c, db, actors, actor):
        fake = _Paid()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await _bound(c, db, row, fake, monkeypatch)
        fake.pay(session)

        def unreachable():
            raise stripe.APIConnectionError("Stripe could not be reached")
        fake.while_intent_read[2] = unreachable  # the function's own read; the step's is the first
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _settle(db, row)
        assert r.status_code == 502 and "Stripe could not be read" in r.text, r.text
        assert "could not confirm" not in r.text
        assert (await db.invoices.find_one({"id": row["id"]}))["status"] == "open" and await _settle_rows(db) == []
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_settle"]
        assert outcome["outcome"] == "refused" and outcome["metadata"]["verdict"] == "stripe_unreadable"
        again = await _settle(db, row)
        assert again.status_code == 200 and again.json()["verdict"] == "settled", again.text
    asyncio.run(scenario(check, monkeypatch))

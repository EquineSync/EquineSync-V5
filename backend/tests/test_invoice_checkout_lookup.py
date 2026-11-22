"""FF-33-R001 PR 1: a barn-invoice checkout whose Stripe reply was lost.

The checkout route claims the invoice and then asks Stripe for a Checkout
Session. When that call raises, the claim stays held for good
(`test_invoice_financial_commands.py::test_lost_provider_response_is_durably_held_without_retry`).
An operator now asks Stripe which session, if any, the attempt made, and binds
exactly one matching session so its own webhooks finish the attempt.

Real loopback Mongo (PAYER_TEST_MONGO_URL); Stripe is always a fake that never
leaves the process. Behind FINANCE_FEATURES=checkout_lookup.
"""
import asyncio
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pymongo
import pytest
import stripe
from fastapi import FastAPI

from audit_test_support import capture_audit
from privileged_session_support import proven_verdict
from core import invoice_checkout_lookup as lookup_mod
from routes.admin_billing_actions import build_router as build_admin_router
from routes.barn_invoice_payments import build_router as webhook_router
from test_designated_adult_payers import accept, invoice, scenario

LOOKUP = "/api/admin/billing/invoices/{}/checkout-lookup"
BILLING_ADMIN = {"id": "billing-admin-1", "platform_role": "billing_admin", "role": "admin", "barn_id": "primary"}
REASON = {"reason": "Stripe timed out on the checkout; finding its session"}

# What the checkout route records on the invoice once Stripe answers with a session.
RECORD_FIELDS = (
    "stripe_destination_account_id", "platform_fee_cents", "platform_fee_bps", "platform_fee_cap_cents",
    "platform_fee_policy_mode", "platform_fee_policy_source", "platform_fee_status", "platform_fee_is_live",
    "platform_service_fee_cents", "buyer_price_cents", "discount_cents", "amount_charged_cents", "payment_rail",
    "settlement_status", "pricing_version",
)
# The checkout's payment guard sets these in memory before it records them; that result is lost with
# the request, so a bind keeps the invoice's stored values and the guard runs again on the next payment.
GUARD_FIELDS = ("guardian_guard_scope_reference", "guardian_guard_state_token")


class _Stripe:
    """Stands in for Stripe. `create` may make a session and then lose the reply;
    `list` pages the sessions that exist, newest first, as Stripe does."""

    def __init__(self, *, lose_reply=True, make_session=True):
        self.sessions, self.created, self.list_calls = [], [], []
        self.lose_reply, self.make_session = lose_reply, make_session
        self.list_error = None
        self.ignore_window = False  # a Stripe answer that disregards the `created` filter
        self.v1 = self
        self.checkout = SimpleNamespace(sessions=SimpleNamespace(create=self._create, list=self._list))

    def add(self, **fields):
        now = int(time.time())
        row = {"id": f"cs_test_{len(self.sessions) + 1}", "object": "checkout.session", "mode": "payment",
               "currency": "usd", "status": "open", "payment_status": "unpaid", "created": now,
               "expires_at": now + 86400, "livemode": False, "metadata": {}, "payment_intent": None, **fields}
        self.sessions.append(row)
        return row

    def _create(self, params, options=None):
        self.created.append({"params": params, "options": options})
        if self.make_session:
            self.add(amount_total=params["line_items"][0]["price_data"]["unit_amount"],
                     metadata=dict(params["metadata"]))
        if self.lose_reply:
            raise stripe.APIConnectionError("Read timed out")
        return {"id": self.sessions[-1]["id"], "url": "https://checkout.stripe.com/c/test"}

    def _list(self, params=None, options=None):
        params = dict(params or {})
        self.list_calls.append(params)
        if self.list_error:
            raise self.list_error
        window = {} if self.ignore_window else (params.get("created") or {})
        rows = [s for s in sorted(self.sessions, key=lambda s: (-s["created"], s["id"]))
                if window.get("gte", 0) <= s["created"] <= window.get("lte", 10 ** 12)]
        if params.get("starting_after"):
            rows = rows[[r["id"] for r in rows].index(params["starting_after"]) + 1:]
        limit = params.get("limit", 10)
        return {"object": "list", "data": rows[:limit], "has_more": len(rows) > limit}


async def _setup(c, actors, actor, monkeypatch, fake, *, features="checkout_lookup", db=None):
    assignment = await accept(c, actors, actor, payer_user_id="mixed")
    actor["value"] = actors["mixed"]
    made = await c.post("/api/invoices", json=invoice(assignment))
    assert made.status_code == 200, made.text
    monkeypatch.setattr("routes.billing.stripe_client", lambda *_: fake)
    monkeypatch.setattr("routes.admin_billing_actions.stripe_client", lambda *a, **k: fake)
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_no_provider")
    monkeypatch.setenv("FINANCE_FEATURES", features)
    monkeypatch.delenv("STRIPE_BARN_INVOICE_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("STRIPE_BARN_INVOICE_CONNECT_WEBHOOK_SECRET", raising=False)
    await lookup_mod.ensure_indexes(db)  # created at startup (core/lifespan.py)
    return made.json(), assignment


async def _checkout(c, row, rail="card"):
    return await c.post(f"/api/invoices/{row['id']}/checkout", json={"payer_assignment_version": 1, "payment_rail": rail})


async def _lose_reply(c, db, row, rail="card", *, age_minutes=6):
    with pytest.raises(stripe.APIConnectionError):
        await _checkout(c, row, rail)
    if age_minutes:
        await _age(db, row, minutes=age_minutes)


async def _age(db, row, *, minutes):
    """Move the held claim's start back, as if the checkout request ended that long ago."""
    held = await db.invoices.find_one({"id": row["id"]})
    started = datetime.fromisoformat(held["financial_command"]["started_at"]) - timedelta(minutes=minutes)
    await db.invoices.update_one({"id": row["id"]}, {"$set": {"financial_command.started_at": started.isoformat()}})
    await db.invoice_financial_commands.update_one({"_id": held["financial_command"]["id"]},
                                                   {"$set": {"started_at": started.isoformat()}})
    return started


def _admin(db, user=None):
    who = dict(user or BILLING_ADMIN)
    who.setdefault("_privileged_session", proven_verdict())

    async def current():
        return dict(who)
    app = FastAPI()
    app.include_router(build_admin_router(db=db, get_current_user=current), prefix="/api")
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _hooks(db):
    app = FastAPI()
    app.include_router(webhook_router(db=db), prefix="/api")
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _event(event_id, kind, session, row, **fields):
    return {"id": event_id, "type": kind, "data": {"object": {
        "id": session["id"], "object": "checkout.session", "metadata": {"equinesync_invoice_id": row["id"]},
        "currency": "usd", "amount_total": session.get("amount_total"), **fields}}}


async def _lookup(db, row, body=REASON, user=None):
    async with _admin(db, user) as admin:
        return await admin.post(LOOKUP.format(row["id"]), json=body)


def test_switched_off_the_lookup_is_absent_and_a_lost_reply_stays_held(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, features="", db=db)
        await _lose_reply(c, db, row)
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 404, r.text
        stored = await db.invoices.find_one({"id": row["id"]})
        assert stored["financial_command"]["state"] == "processing" and "session_id" not in stored["financial_command"]
        assert stored.get("stripe_checkout_session_id") is None
        assert fake.list_calls == [] and await db.billing_actions.count_documents({}) == 0
        assert (await _checkout(c, row)).status_code == 409  # still held, exactly as before this change
        assert len(fake.created) == 1
    asyncio.run(scenario(check, monkeypatch))


def test_only_platform_billing_authority_with_a_step_up_and_a_reason(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        sink = []
        capture_audit(monkeypatch, sink)
        support = {"id": "support-1", "platform_role": "support_admin", "role": "admin", "barn_id": "barn"}
        barn_admin = {**actors["issuer"]}
        for who in (support, barn_admin):
            assert (await _lookup(db, row, user=who)).status_code == 403, who
        stale = {**BILLING_ADMIN, "_privileged_session": proven_verdict(step_up=False)}
        r = await _lookup(db, row, user=stale)
        assert r.status_code == 403 and "Step-up verification required" in r.text, r.text
        assert (await _lookup(db, row, body={})).status_code == 422
        assert (await _lookup(db, row, body={"reason": "x"})).status_code == 422
        assert fake.list_calls == [] and await db.billing_actions.count_documents({}) == 0
        assert (await db.invoices.find_one({"id": row["id"]}))["financial_command"]["state"] == "processing"
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("rail", ["card", "bank_transfer"])
def test_a_lost_reply_is_bound_as_the_checkout_would_have_recorded_it(monkeypatch, rail):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, assignment = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row, rail)
        session = fake.sessions[0]
        held = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        command_id = held["financial_command"]["id"]
        assert fake.created[0]["options"]["idempotency_key"] == f"invoice-checkout:{command_id}"
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["verdict"] == "bound" and body["bound"] is True
        assert body["bound_session"]["id"] == session["id"] and body["bound_session"]["status"] == "open"
        assert body["command_id"] == command_id
        # Bound is not released: until the session's own webhook finishes it, a second payment is refused.
        actor["value"] = actors["mixed"]
        assert (await _checkout(c, row, rail)).status_code == 409
        assert len(fake.created) == 1
        # The window read is the attempt's own, from ten minutes before the claim to an hour after it.
        [listed] = fake.list_calls
        assert listed["created"]["lte"] - listed["created"]["gte"] == 4200 and listed["limit"] == 100
        # A control invoice whose reply arrived records the same fields.
        control = (await c.post("/api/invoices", json=invoice(assignment))).json()
        fake.lose_reply = False
        assert (await _checkout(c, control, rail)).status_code == 200
        bound = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        normal = await db.invoices.find_one({"id": control["id"]}, {"_id": 0})
        for field in RECORD_FIELDS:
            assert bound.get(field) == normal.get(field), field
        for field in GUARD_FIELDS:
            assert bound.get(field) == held.get(field), field
        assert bound["stripe_checkout_session_id"] == session["id"]
        assert bound["settlement_status"] == ("awaiting_authorization" if rail == "bank_transfer" else None)
        assert bound["financial_command"]["state"] == "provider_pending"
        assert bound["financial_command"]["session_id"] == session["id"]
        assert bound["financial_command"]["id"] == command_id
        assert bound["financial_revision"] == held["financial_revision"]
        receipt = await db.invoice_financial_commands.find_one({"_id": command_id})
        assert receipt["state"] == "provider_pending" and receipt["session_id"] == session["id"]
        assert receipt["bound_by_lookup"] == body["action"]["lookup_id"]
        assert "bound_by_lookup" not in bound["financial_command"]  # payers read the invoice; the id stays private
        # The lookup is recorded in the billing actions ledger and the audit log, with its reason.
        [entry] = await db.billing_actions.find({}, {"_id": 0}).to_list(10)
        assert entry == body["action"]
        assert (entry["action"], entry["invoice_id"], entry["verdict"], entry["session_id"], entry["reason"]) == (
            "invoice.checkout_lookup", row["id"], "bound", session["id"], REASON["reason"])
        assert entry["performed_by"] == BILLING_ADMIN["id"] and entry["command_id"] == command_id
        assert entry["status"] == "complete" and "completed_by" not in entry
        assert entry["receipt_updated"] is True
        # A durable intent row before the bind, then its outcome with the values before and after.
        [intent] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_lookup.intent"]
        assert intent["metadata"]["action_id"] == body["action"]["lookup_id"] and intent["resource_id"] == row["id"]
        assert intent["metadata"]["reason"] == REASON["reason"] and intent["metadata"]["session_id"] == session["id"]
        audited = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_lookup"]
        assert len(audited) == 1 and audited[0]["resource_id"] == row["id"] and audited[0]["outcome"] == "success"
        assert audited[0]["metadata"]["action_id"] == body["action"]["lookup_id"]
        assert audited[0]["metadata"]["verdict"] == "bound"
        assert audited[0]["metadata"]["before"] == {"command_state": "processing", "session_id": None}
        assert audited[0]["metadata"]["after"] == {"command_state": "provider_pending", "session_id": session["id"]}
        # Its own webhook now finishes the attempt: the payment settles the invoice.
        async with _hooks(db) as hook:
            # A bank transfer completes authorised but unpaid, then settles; a card completes paid.
            done = _event("evt_done", "checkout.session.completed", session, row, payment_intent="pi_lost",
                          payment_status="unpaid" if rail == "bank_transfer" else "paid")
            assert (await hook.post("/api/webhook/stripe-barn-invoices", json=done)).status_code == 200
            if rail == "bank_transfer":
                assert (await db.invoices.find_one({"id": row["id"]}))["settlement_status"] == "processing"
                settled = _event("evt_settled", "checkout.session.async_payment_succeeded", session, row,
                                 payment_intent="pi_lost", payment_status="paid")
                assert (await hook.post("/api/webhook/stripe-barn-invoices", json=settled)).status_code == 200
        for event_id in ("evt_done", "evt_settled") if rail == "bank_transfer" else ("evt_done",):
            assert (await db.barn_invoice_billing_events.find_one({"id": event_id}))["processing_status"] == "ok"
        paid = await db.invoices.find_one({"id": row["id"]})
        assert paid["status"] == "paid" and paid["financial_command"] is None
        assert (await db.invoice_financial_commands.find_one({"_id": command_id}))["state"] == "settled"
        assert len(fake.created) == 2  # the lookup never asked Stripe to create anything
    asyncio.run(scenario(check, monkeypatch))


def test_a_bound_session_that_expires_releases_the_invoice_for_a_new_checkout(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        session = fake.sessions[0]
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        assert "Stripe expires it unpaid at" in r.json()["next_step"]
        async with _hooks(db) as hook:
            gone = _event("evt_expired", "checkout.session.expired", session, row, status="expired", payment_status="unpaid")
            assert (await hook.post("/api/webhook/stripe-barn-invoices", json=gone)).status_code == 200
        stored = await db.invoices.find_one({"id": row["id"]})
        assert stored["financial_command"] is None and stored["status"] == "open"
        fake.lose_reply = False
        actor["value"] = actors["mixed"]
        assert (await _checkout(c, row)).status_code == 200
        assert len(fake.created) == 2
    asyncio.run(scenario(check, monkeypatch))


def test_an_event_answered_before_the_bind_is_named_and_applies_when_resent(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        session = fake.sessions[0]
        session.update(status="complete", payment_status="paid", payment_intent="pi_early")
        done = _event("evt_early", "checkout.session.completed", session, row, payment_intent="pi_early", payment_status="paid")
        async with _hooks(db) as hook:
            assert (await hook.post("/api/webhook/stripe-barn-invoices", json=done)).status_code == 200
        assert (await db.invoices.find_one({"id": row["id"]}))["status"] == "open"
        assert (await db.barn_invoice_billing_events.find_one({"id": "evt_early"}))["processing_status"] == "failed"
        # Neither a delivery already applied nor one for another session needs a resend.
        received = (await db.barn_invoice_billing_events.find_one({"id": "evt_early"}))["received_at"]
        await db.barn_invoice_billing_events.insert_many([
            {"id": "evt_applied", "type": "checkout.session.async_payment_failed", "object_id": session["id"],
             "processing_status": "ok", "received_at": received},
            {"id": "evt_inflight", "type": "checkout.session.async_payment_failed", "object_id": session["id"],
             "processing_status": "processing", "received_at": received},
            {"id": "evt_after", "type": "checkout.session.async_payment_failed", "object_id": session["id"],
             "processing_status": "failed", "received_at": "2999-01-01T00:00:00+00:00"},
            {"id": "evt_other", "type": "checkout.session.completed", "object_id": "cs_someone_else",
             "processing_status": "failed", "received_at": received}])
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["verdict"] == "bound" and body["bound_session"]["status"] == "complete"
        assert body["events_to_resend"] == [{"id": "evt_early", "type": "checkout.session.completed",
                                             "processing_status": "failed"}]
        assert "resend" in body["next_step"]
        async with _hooks(db) as hook:  # Stripe resends the event it was answered for
            assert (await hook.post("/api/webhook/stripe-barn-invoices", json=done)).status_code == 200
        paid = await db.invoices.find_one({"id": row["id"]})
        assert paid["status"] == "paid" and paid["financial_command"] is None
    asyncio.run(scenario(check, monkeypatch))


def test_no_session_found_keeps_the_invoice_held_and_records_the_lookup(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe(make_session=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        before = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["verdict"], body["bound"], body["bound_session"], body["sessions"]) == ("not_found", False, None, [])
        assert "stays held" in body["next_step"]
        assert await db.invoices.find_one({"id": row["id"]}, {"_id": 0}) == before
        [entry] = await db.billing_actions.find({}, {"_id": 0}).to_list(10)
        assert entry["verdict"] == "not_found" and entry["session_id"] is None
        assert [a["metadata"]["verdict"] for a in sink if a["action"] == "admin.billing.invoice.checkout_lookup"] == ["not_found"]
        assert [a["outcome"] for a in sink if a["action"] == "admin.billing.invoice.checkout_lookup"] == ["success"]
        actor["value"] = actors["mixed"]
        assert (await _checkout(c, row)).status_code == 409
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("case, verdict", [
    ("another_invoice", "not_found"),
    ("other_amount", "mismatch"),
    ("other_destination", "mismatch"),
    ("other_currency", "mismatch"),
    ("setup_mode", "mismatch"),
    ("recorded_by_an_earlier_attempt", "not_found"),
    ("before_the_window", "not_found"),
    ("two_sessions", "ambiguous"),
])
def test_a_session_outside_the_attempt_is_never_bound(monkeypatch, case, verdict):
    async def check(c, db, actors, actor):
        fake = _Stripe(make_session=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        held = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        details = (await db.invoice_financial_commands.find_one({"_id": held["financial_command"]["id"]}))["details"]
        ours = {"equinesync_invoice_id": row["id"], "barn_connect_account_id": details["destination_account_id"]}
        amount = details["amount_cents"]
        if case == "another_invoice":
            fake.add(amount_total=amount, metadata={**ours, "equinesync_invoice_id": "inv_someone_else"})
        elif case == "other_amount":
            fake.add(amount_total=amount + 1, metadata=ours)
        elif case == "other_destination":
            fake.add(amount_total=amount, metadata={**ours, "barn_connect_account_id": "acct_elsewhere"})
        elif case == "other_currency":
            fake.add(amount_total=amount, currency="cad", metadata=ours)
        elif case == "setup_mode":
            fake.add(amount_total=amount, mode="setup", metadata=ours)
        elif case == "recorded_by_an_earlier_attempt":
            earlier = fake.add(amount_total=amount, metadata=ours)
            await db.invoice_financial_commands.insert_one({"_id": "cmd_earlier", "invoice_id": row["id"], "kind": "checkout",
                                                            "state": "expired", "session_id": earlier["id"]})
        elif case == "before_the_window":
            fake.add(amount_total=amount, metadata=ours, created=int(time.time()) - 3600)
        elif case == "two_sessions":
            fake.add(amount_total=amount, metadata=ours)
            fake.add(amount_total=amount, metadata=ours)
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["verdict"] == verdict and body["bound"] is False and body["bound_session"] is None
        stored = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        assert stored == held
        if verdict == "mismatch":
            [shown] = body["sessions"]
            assert shown["differs"]
    asyncio.run(scenario(check, monkeypatch))


def test_stripe_unreadable_changes_nothing_and_a_page_cap_keeps_it_held(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        held = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        capture_audit(monkeypatch, [])
        fake.list_error = stripe.APIConnectionError("timed out")
        r = await _lookup(db, row)
        assert r.status_code == 502 and "nothing was changed" in r.json()["detail"], r.text
        assert await db.billing_actions.count_documents({}) == 0
        fake.list_error = None
        # More sessions in the window than the lookup reads: never bound, never "not found".
        for _ in range(1000):
            fake.add(amount_total=1, metadata={"equinesync_invoice_id": "inv_elsewhere"})
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        assert (r.json()["verdict"], r.json()["bound"]) == ("incomplete", False)
        assert len(fake.list_calls) == 1 + 10
        assert await db.invoices.find_one({"id": row["id"]}, {"_id": 0}) == held
    asyncio.run(scenario(check, monkeypatch))


REFUSED = {
    "not_held": "not held by a payment attempt",
    "credit_command": "held by another change, not a checkout",
    "session_recorded": "already has its Stripe session recorded; its own webhooks finish it",
    "trainer_program": "Trainer program invoices use their own payee adapter",
    "unknown": "Invoice not found",
    "pending_without_session": "not waiting on a lost Stripe reply",
    "half_written": "needs manual reconciliation",
    "receipt_moved": "claim receipt is missing or has moved on",
    "receipt_missing": "claim receipt is missing or has moved on",
    "receipt_of_another_invoice": "claim receipt is missing or has moved on",
}


@pytest.mark.parametrize("case", list(REFUSED))
def test_only_a_held_checkout_with_no_session_is_looked_up(monkeypatch, case):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        if case == "credit_command":
            await db.invoices.update_one({"id": row["id"]}, {"$set": {"financial_command": {"id": "cmd_x", "kind": "credit", "state": "processing"}}})
        elif case == "session_recorded":
            fake.lose_reply = False
            assert (await _checkout(c, row)).status_code == 200
        elif case == "trainer_program":
            await _lose_reply(c, db, row)
            await db.invoices.update_one({"id": row["id"]}, {"$set": {"issuer_kind": "trainer_program"}})
        elif case == "pending_without_session":
            await _lose_reply(c, db, row)
            await db.invoices.update_one({"id": row["id"]}, {"$set": {"financial_command.state": "provider_pending"}})
        elif case == "half_written":
            # Stripe answered and the invoice recorded the session, but the claim did not: the checkout
            # stopped between its two writes, and no webhook can match the claim.
            await _lose_reply(c, db, row)
            await db.invoices.update_one({"id": row["id"]}, {"$set": {"stripe_checkout_session_id": fake.sessions[0]["id"]}})
        elif case.startswith("receipt_"):
            await _lose_reply(c, db, row)
            command_id = (await db.invoices.find_one({"id": row["id"]}))["financial_command"]["id"]
            if case == "receipt_moved":
                await db.invoice_financial_commands.update_one({"_id": command_id}, {"$set": {"state": "rejected"}})
            elif case == "receipt_missing":
                await db.invoice_financial_commands.delete_one({"_id": command_id})
            else:
                await db.invoice_financial_commands.update_one({"_id": command_id}, {"$set": {"invoice_id": "inv_other"}})
        capture_audit(monkeypatch, [])
        target = {"id": "inv_missing"} if case == "unknown" else row
        r = await _lookup(db, target)
        assert r.status_code == (404 if case == "unknown" else 409), r.text
        assert REFUSED[case] in r.json()["detail"], r.text
        assert fake.list_calls == [] and await db.billing_actions.count_documents({}) == 0
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("change", [
    {"$inc": {"financial_revision": 1}},                           # another write moved the invoice
    {"$set": {"financial_command.state": "provider_pending"}},     # the attempt moved on
    {"$set": {"financial_command.session_id": "cs_recorded"}},     # a session was recorded on the attempt
    {"$set": {"stripe_checkout_session_id": "cs_recorded"}},       # a session was recorded on the invoice
    {"$set": {"financial_command.id": "cmd_another"}},             # another attempt holds it now
])
def test_a_change_while_stripe_is_read_binds_nothing(monkeypatch, change):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        command_id = (await db.invoices.find_one({"id": row["id"]}))["financial_command"]["id"]
        listing = fake._list
        writer = pymongo.MongoClient(os.environ["PAYER_TEST_MONGO_URL"], serverSelectionTimeoutMS=1500)

        def list_then_change(params=None, options=None):
            # The invoice moves while Stripe is answering.
            writer[db.name].invoices.update_one({"id": row["id"]}, change)
            return listing(params, options)
        fake.checkout.sessions.list = list_then_change
        sink = []
        capture_audit(monkeypatch, sink)
        try:
            r = await _lookup(db, row)
        finally:
            writer.close()
        assert r.status_code == 409 and "nothing was bound" in r.json()["detail"], r.text
        stored = await db.invoices.find_one({"id": row["id"]})
        assert stored.get("amount_charged_cents") is None and stored.get("platform_fee_status") is None
        assert stored.get("stripe_checkout_session_id") in (None, "cs_recorded")
        receipt = await db.invoice_financial_commands.find_one({"_id": command_id})
        assert receipt["state"] == "processing" and "session_id" not in receipt
        [entry] = await db.billing_actions.find({}, {"_id": 0}).to_list(10)
        assert (entry["status"], entry["verdict"], entry["session_id"]) == ("complete", "changed_during_read", None)
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_lookup"]
        assert (outcome["outcome"], outcome["status_code"]) == ("refused", 409)
    asyncio.run(scenario(check, monkeypatch))


def test_a_session_on_a_later_page_is_found_and_bound(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        later = int(time.time()) + 60
        for n in range(150):  # newer sessions for other invoices fill the first page
            fake.add(amount_total=1, created=later, metadata={"equinesync_invoice_id": f"inv_other_{n}"})
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        assert r.json()["verdict"] == "bound" and r.json()["bound_session"]["id"] == fake.sessions[0]["id"]
        assert [call.get("starting_after") for call in fake.list_calls] == [None, fake.list_calls[1]["starting_after"]]
        assert fake.list_calls[1]["starting_after"] is not None
    asyncio.run(scenario(check, monkeypatch))


def test_a_session_stripe_returns_outside_the_window_is_never_bound(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe(make_session=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        details = (await db.invoice_financial_commands.find_one({}))["details"]
        fake.add(amount_total=details["amount_cents"], created=int(time.time()) - 7200,
                 metadata={"equinesync_invoice_id": row["id"], "barn_connect_account_id": details["destination_account_id"]})
        fake.ignore_window = True
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "not_found", r.text
    asyncio.run(scenario(check, monkeypatch))


def test_a_lookup_hours_later_reads_the_attempts_own_window(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        # The claim and its session were made three hours before the operator looks.
        held = await db.invoices.find_one({"id": row["id"]})
        earlier = datetime.fromisoformat(held["financial_command"]["started_at"]) - timedelta(hours=3)
        await db.invoices.update_one({"id": row["id"]}, {"$set": {"financial_command.started_at": earlier.isoformat()}})
        fake.sessions[0]["created"] = int(earlier.timestamp()) + 2
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        [listed] = fake.list_calls
        assert listed["created"] == {"gte": int(earlier.timestamp()) - 600, "lte": int(earlier.timestamp()) + 3600}
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("field, value", [("pricing_version", "an-older-version"), ("amount_cents", 1), ("platform_fee_cents", 1),
                                          ("proceeds_cents", 1)])
def test_a_quote_that_differs_from_the_claim_is_not_bound(monkeypatch, field, value):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        held = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        command_id = held["financial_command"]["id"]
        await db.invoice_financial_commands.update_one({"_id": command_id}, {"$set": {f"details.{field}": value}})
        if field == "amount_cents":
            fake.sessions[0]["amount_total"] = value  # the session agrees with the claim; today's quote does not
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        assert (r.json()["verdict"], r.json()["bound"]) == ("quote_changed", False)
        assert await db.invoices.find_one({"id": row["id"]}, {"_id": 0}) == held
    asyncio.run(scenario(check, monkeypatch))


def test_an_attempt_younger_than_five_minutes_is_not_looked_up(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row, age_minutes=0)
        await _age(db, row, minutes=4)  # its checkout request may still be waiting on Stripe
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 409 and "may still be waiting on Stripe" in r.json()["detail"], r.text
        assert fake.list_calls == [] and await db.billing_actions.count_documents({}) == 0
        await _age(db, row, minutes=2)  # five minutes and more since the claim
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
    asyncio.run(scenario(check, monkeypatch))


def test_an_invoice_with_no_quote_today_names_its_hold(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        await db.invoices.update_one({"id": row["id"]}, {"$set": {"due_date": "not a date"}})
        held = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["verdict"], body["bound"]) == ("quote_changed", False)
        assert body["next_step"].startswith("The invoice has no payment quote today: ")
        assert "due date" in body["next_step"]
        assert await db.invoices.find_one({"id": row["id"]}, {"_id": 0}) == held
    asyncio.run(scenario(check, monkeypatch))


def test_a_receipt_that_moves_during_the_read_is_reported(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        command_id = (await db.invoices.find_one({"id": row["id"]}))["financial_command"]["id"]
        listing = fake._list
        writer = pymongo.MongoClient(os.environ["PAYER_TEST_MONGO_URL"], serverSelectionTimeoutMS=1500)

        def list_then_move(params=None, options=None):
            writer[db.name].invoice_financial_commands.update_one({"_id": command_id}, {"$set": {"state": "rejected"}})
            return listing(params, options)
        fake.checkout.sessions.list = list_then_move
        capture_audit(monkeypatch, [])
        try:
            r = await _lookup(db, row)
        finally:
            writer.close()
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        assert r.json()["action"]["receipt_updated"] is False
        assert "receipt had moved on" in r.json()["next_step"]
        assert (await db.invoice_financial_commands.find_one({"_id": command_id}))["state"] == "rejected"
        [entry] = await db.billing_actions.find({}, {"_id": 0}).to_list(10)
        assert entry["receipt_updated"] is False
    asyncio.run(scenario(check, monkeypatch))


def test_an_empty_page_that_says_more_follow_is_never_read_as_the_end(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        fake.checkout.sessions.list = lambda params=None, options=None: (
            fake.list_calls.append(dict(params or {})) or {"object": "list", "data": [], "has_more": True})
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        assert (r.json()["verdict"], r.json()["bound"]) == ("incomplete", False)
        assert "was not read to its end" in r.json()["next_step"]
        assert len(fake.list_calls) == 1
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("status", ["open", "expired"])
def test_an_expiry_answered_before_the_bind_is_named_and_releases_when_resent(monkeypatch, status):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        session = fake.sessions[0]
        session["status"] = status  # Stripe may still list it open just after its expiry event
        gone = _event("evt_gone", "checkout.session.expired", session, row, status="expired", payment_status="unpaid")
        async with _hooks(db) as hook:
            assert (await hook.post("/api/webhook/stripe-barn-invoices", json=gone)).status_code == 200
        assert (await db.barn_invoice_billing_events.find_one({"id": "evt_gone"}))["processing_status"] == "failed"
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["verdict"] == "bound" and body["bound_session"]["status"] == status
        assert [e["id"] for e in body["events_to_resend"]] == ["evt_gone"]
        assert "resend them from Stripe" in body["next_step"] and "evt_gone" in body["next_step"]
        async with _hooks(db) as hook:
            assert (await hook.post("/api/webhook/stripe-barn-invoices", json=gone)).status_code == 200
        released = await db.invoices.find_one({"id": row["id"]})
        assert released["financial_command"] is None and released["status"] == "open"
        fake.lose_reply = False
        actor["value"] = actors["mixed"]
        assert (await _checkout(c, row)).status_code == 200
    asyncio.run(scenario(check, monkeypatch))


def test_an_open_session_past_its_expiry_time_says_so(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        fake.sessions[0]["expires_at"] = int(time.time()) - 60
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        assert "its expiry time has passed" in r.json()["next_step"]
    asyncio.run(scenario(check, monkeypatch))


def test_two_lookups_at_once_bind_once(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        both_read = threading.Barrier(2, timeout=10)
        listing = fake._list

        def list_together(params=None, options=None):
            both_read.wait()  # each lookup has read the invoice before either binds
            return listing(params, options)
        fake.checkout.sessions.list = list_together
        sink = []
        capture_audit(monkeypatch, sink)
        async with _admin(db) as one, _admin(db) as two:
            results = await asyncio.gather(one.post(LOOKUP.format(row["id"]), json=REASON),
                                           two.post(LOOKUP.format(row["id"]), json=REASON))
        assert sorted(r.status_code for r in results) == [200, 409], [r.text for r in results]
        assert await db.billing_actions.count_documents({"verdict": "bound"}) == 1
        outcomes = sorted(a["outcome"] for a in sink if a["action"] == "admin.billing.invoice.checkout_lookup")
        assert outcomes == ["refused", "success"]
        assert (await db.invoices.find_one({"id": row["id"]}))["financial_command"]["state"] == "provider_pending"
    asyncio.run(scenario(check, monkeypatch))


def test_a_live_session_is_recorded_as_live(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        fake.sessions[0]["livemode"] = True
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        assert (await db.invoices.find_one({"id": row["id"]}))["platform_fee_is_live"] is True
    asyncio.run(scenario(check, monkeypatch))


OTHER_ADMIN = {"id": "billing-admin-2", "platform_role": "billing_admin", "role": "admin", "barn_id": "primary"}


async def _age_row(db, row, *, minutes=6):
    """Move an unfinished lookup row's start back, as if its lookup stopped that long ago."""
    entry = await db.billing_actions.find_one({"invoice_id": row["id"], "status": "binding"})
    started = datetime.fromisoformat(entry["created_at"]) - timedelta(minutes=minutes)
    await db.billing_actions.update_one({"_id": entry["_id"]}, {"$set": {"created_at": started.isoformat()}})
    return entry["lookup_id"]


async def _stop_after_bind(db, row, monkeypatch, fails):
    """Run a lookup whose write after the bind fails: the receipt, the events read or the row's close."""
    cls, name, collection = {
        "close": (type(db.billing_actions), "update_one", "billing_actions"),
        "events": (type(db.barn_invoice_billing_events), "find", "barn_invoice_billing_events"),
        "receipt": (type(db.invoice_financial_commands), "update_one", "invoice_financial_commands")}[fails]
    original = getattr(cls, name)
    state = {"failed": False}

    def failing(coll, *args, **kwargs):
        if coll.name == collection and not state["failed"]:
            state["failed"] = True
            raise RuntimeError(f"{collection} unavailable")
        return original(coll, *args, **kwargs)
    monkeypatch.setattr(cls, name, failing)
    try:
        return await _lookup(db, row)
    finally:
        monkeypatch.setattr(cls, name, original)


@pytest.mark.parametrize("fails", ["close", "events", "receipt"])
def test_a_bind_whose_record_stops_is_finished_later_by_another_operator(monkeypatch, fails):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        session = fake.sessions[0]
        sink = []
        capture_audit(monkeypatch, sink)
        first = await _stop_after_bind(db, row, monkeypatch, fails)
        assert first.status_code == 500 and "its record is incomplete" in first.json()["detail"], first.text
        assert "Run the lookup again after" in first.json()["detail"]
        bound = await db.invoices.find_one({"id": row["id"]})
        assert bound["financial_command"]["session_id"] == session["id"]
        [pending] = await db.billing_actions.find({}, {"_id": 0}).to_list(10)
        assert (pending["status"], pending["session_id"], pending["performed_by"]) == ("binding", session["id"], BILLING_ADMIN["id"])
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_lookup"]
        assert outcome["outcome"] == "uncertain" and outcome["metadata"]["action_id"] == pending["lookup_id"]
        # Until five minutes after it wrote its row, the stopped lookup may still be running.
        early = await _lookup(db, row, user=OTHER_ADMIN)
        assert early.status_code == 409 and "still recording its result" in early.json()["detail"], early.text
        # Then the next lookup, by another operator, finishes it: the record keeps who ran it and why.
        await _age_row(db, row)
        done = await _lookup(db, row, user=OTHER_ADMIN, body={"reason": "Finishing the record of the earlier lookup"})
        assert done.status_code == 200, done.text
        body = done.json()
        assert (body["verdict"], body["bound"], body["completes_lookup"]) == ("bound", False, pending["lookup_id"])
        assert body["bound_session"] == {"id": session["id"]} and "finishes the record" in body["next_step"]
        [entry] = await db.billing_actions.find({}, {"_id": 0}).to_list(10)
        assert entry == body["action"]
        assert (entry["status"], entry["verdict"], entry["session_id"]) == ("complete", "bound", session["id"])
        assert (entry["performed_by"], entry["reason"], entry["window"], entry["sessions_seen"]) == (
            BILLING_ADMIN["id"], REASON["reason"], pending["window"], pending["sessions_seen"])
        assert (entry["completed_by_user"], entry["completion_reason"]) == (
            OTHER_ADMIN["id"], "Finishing the record of the earlier lookup")
        receipt = await db.invoice_financial_commands.find_one({"_id": bound["financial_command"]["id"]})
        assert receipt["state"] == "provider_pending" and receipt["session_id"] == session["id"]
        [completion] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_lookup_completion"]
        assert completion["outcome"] == "success" and completion["metadata"]["completes_lookup"] == pending["lookup_id"]
        assert completion["metadata"]["action_id"] == entry["completed_by"]
        assert len(fake.list_calls) == 1  # finishing the record asks Stripe nothing
        # Once its record is closed, the bind is refused like any recorded session.
        again = await _lookup(db, row)
        assert again.status_code == 409 and "already has its Stripe session recorded" in again.json()["detail"]
        assert await db.billing_actions.count_documents({}) == 1
    asyncio.run(scenario(check, monkeypatch))


def test_a_stopped_record_is_finished_after_a_webhook_released_the_invoice(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        session = fake.sessions[0]
        capture_audit(monkeypatch, [])
        assert (await _stop_after_bind(db, row, monkeypatch, "close")).status_code == 500
        async with _hooks(db) as hook:  # the session expires before anyone looks again
            gone = _event("evt_gone", "checkout.session.expired", session, row, status="expired", payment_status="unpaid")
            assert (await hook.post("/api/webhook/stripe-barn-invoices", json=gone)).status_code == 200
        released = await db.invoices.find_one({"id": row["id"]})
        assert released["financial_command"] is None
        lookup_id = await _age_row(db, row)
        done = await _lookup(db, row, user=OTHER_ADMIN)
        assert done.status_code == 200, done.text
        assert (done.json()["verdict"], done.json()["completes_lookup"]) == ("bound", lookup_id)
        assert (await db.billing_actions.find_one({"lookup_id": lookup_id}))["status"] == "complete"
        # The invoice is no longer held; there is nothing left to look up.
        after = await _lookup(db, row)
        assert after.status_code == 409 and "not held by a payment attempt" in after.json()["detail"]
    asyncio.run(scenario(check, monkeypatch))


def test_a_lookup_that_stopped_before_its_bind_is_closed_and_binds_nothing(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        held = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        stale = (datetime.now(timezone.utc) - timedelta(minutes=9)).isoformat()
        await db.billing_actions.insert_one({
            "id": "billing_action_stale", "action": "invoice.checkout_lookup", "lookup_id": "lookup_stale",
            "status": "binding", "invoice_id": row["id"], "command_id": held["financial_command"]["id"],
            "verdict": "bound", "session_id": fake.sessions[0]["id"], "performed_by": BILLING_ADMIN["id"],
            "reason": "A lookup whose process stopped", "created_at": stale})
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row, user=OTHER_ADMIN)
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["verdict"], body["bound"], body["bound_session"]) == ("stopped_before_bind", False, None)
        assert "stopped before it recorded" in body["next_step"]
        assert await db.invoices.find_one({"id": row["id"]}, {"_id": 0}) == held
        closed = await db.billing_actions.find_one({"lookup_id": "lookup_stale"}, {"_id": 0})
        assert (closed["status"], closed["verdict"], closed["session_id"]) == ("complete", "stopped_before_bind", None)
        assert fake.list_calls == []
        # Its record closed, a new lookup reads Stripe and binds.
        again = await _lookup(db, row)
        assert again.status_code == 200 and again.json()["verdict"] == "bound", again.text
    asyncio.run(scenario(check, monkeypatch))


def test_finishing_a_record_needs_the_switch_the_authority_and_the_step_up(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        capture_audit(monkeypatch, [])
        assert (await _stop_after_bind(db, row, monkeypatch, "close")).status_code == 500
        await _age_row(db, row)
        support = {"id": "support-1", "platform_role": "support_admin", "role": "admin", "barn_id": "barn"}
        assert (await _lookup(db, row, user=support)).status_code == 403
        stale = {**OTHER_ADMIN, "_privileged_session": proven_verdict(step_up=False)}
        assert (await _lookup(db, row, user=stale)).status_code == 403
        monkeypatch.setenv("FINANCE_FEATURES", "")
        assert (await _lookup(db, row, user=OTHER_ADMIN)).status_code == 404
        assert (await db.billing_actions.find_one({}))["status"] == "binding"
    asyncio.run(scenario(check, monkeypatch))


def test_the_record_indexes_allow_one_row_per_lookup_and_one_binding_per_invoice(monkeypatch):
    async def check(c, db, actors, actor):
        await lookup_mod.ensure_indexes(db)
        await lookup_mod.ensure_indexes(db)  # idempotent at every start
        base = {"action": "invoice.checkout_lookup", "invoice_id": "inv_1", "status": "complete"}
        await db.billing_actions.insert_one({**base, "id": "a", "lookup_id": "lk_1"})
        with pytest.raises(pymongo.errors.DuplicateKeyError):
            await db.billing_actions.insert_one({**base, "id": "b", "lookup_id": "lk_1"})
        await db.billing_actions.insert_one({**base, "id": "c", "lookup_id": "lk_2", "status": "binding"})
        with pytest.raises(pymongo.errors.DuplicateKeyError):
            await db.billing_actions.insert_one({**base, "id": "d", "lookup_id": "lk_3", "status": "binding"})
        await db.billing_actions.insert_one({**base, "id": "e", "lookup_id": "lk_4", "invoice_id": "inv_2", "status": "binding"})
        # Other billing actions carry no lookup id and are untouched by either index.
        await db.billing_actions.insert_many([{"id": "f", "action": "kyc.resync"}, {"id": "g", "action": "kyc.resync"}])
    asyncio.run(scenario(check, monkeypatch))


def test_startup_creates_the_record_indexes():
    from pathlib import Path
    source = (Path(__file__).resolve().parents[1] / "core" / "lifespan.py").read_text(encoding="utf-8")
    assert "invoice_checkout_lookup.ensure_indexes(db)" in source


def test_an_audit_store_that_cannot_take_the_intent_binds_nothing(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        held = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        capture_audit(monkeypatch, [])
        from core import audit as audit_mod

        async def unavailable(**kwargs):
            raise audit_mod.AuditUnavailable(kwargs.get("action"))
        monkeypatch.setattr("core.audit.record_required", unavailable)
        r = await _lookup(db, row)
        assert r.status_code == 503, r.text
        assert await db.invoices.find_one({"id": row["id"]}, {"_id": 0}) == held
        assert await db.billing_actions.count_documents({}) == 0
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("path", ["lookup", "finish"])
def test_a_lost_audit_outcome_is_reported_and_kept_on_the_record(monkeypatch, path):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        sink = []
        capture_audit(monkeypatch, sink)
        if path == "finish":
            assert (await _stop_after_bind(db, row, monkeypatch, "close")).status_code == 500
            await _age_row(db, row)
        from core import audit as audit_mod
        stored = audit_mod.record_required

        async def outcome_lost(**kwargs):
            if (kwargs.get("metadata") or {}).get("phase") == "outcome":
                raise audit_mod.AuditUnavailable(kwargs.get("action"))
            return await stored(**kwargs)
        monkeypatch.setattr("core.audit.record_required", outcome_lost)
        r = await _lookup(db, row, user=OTHER_ADMIN if path == "finish" else None)
        assert r.status_code == 200, r.text
        body = r.json()
        # The lookup's effect stands, and the response says its outcome row was not stored.
        assert body["audit"]["audit_intent_recorded"] is True and body["audit"]["audit_outcome_recorded"] is False
        assert body["audit"]["audit_outcome"] == "success"
        [entry] = await db.billing_actions.find({}, {"_id": 0}).to_list(10)
        assert entry["status"] == "complete" and entry["verdict"] == "bound"
        key = "completion_audit_outcome_recorded" if path == "finish" else "audit_outcome_recorded"
        assert entry[key] is False
        assert body["audit"]["audit_action_id"] == (entry["completed_by"] if path == "finish" else entry["lookup_id"])
    asyncio.run(scenario(check, monkeypatch))

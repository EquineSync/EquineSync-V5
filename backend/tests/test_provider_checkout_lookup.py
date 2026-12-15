"""FF-33-R001 PR 3: a provider-invoice checkout whose Stripe reply was lost.

The provider checkout claims the invoice (`core/financial_effect_claims.py`) and then asks Stripe for a Checkout
Session. When that call raises, the claim stays pending and the invoice is held for good: no webhook can match it
(`_provider_session_matches` needs no pending claim and a recorded session). An operator now asks Stripe which
session, if any, the attempt made, and binds exactly one matching session as the checkout would have recorded it,
so its own webhooks finish the attempt.

Real loopback Mongo replica set (PAYER_TEST_MONGO_URL); Stripe is always a fake that never leaves the process.
Behind FINANCE_FEATURES=provider_checkout_lookup, its own switch (Q36 on #1714).
"""
import asyncio
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pymongo
import pytest
import stripe
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

import routes.service_provider_payments as spp
# Q33's sentence for a session paid at the bind, written out: the one for a session that may have been paid since
# shares its words (CodeRabbit on #1714), and a constant imported from the module would follow any change to them
# (mutant B09 survived that way).
PAID_Q33 = (" If its payment event can no longer be resent, settle the invoice from Stripe's record of the "
            "payment with the checkout settle step (FF-33-R001, Q33 on #1670).")
# And Q33's sentence for a session not paid at the bind, said as a possibility, written out for the same reason.
IF_PAID_Q33 = (" If Stripe now shows it as paid and its payment event can no longer be resent, settle the invoice "
               "from Stripe's record of the payment with the checkout settle step (FF-33-R001, Q33 on #1670).")
from audit_test_support import capture_audit
from privileged_session_support import proven_verdict
from routes.admin_billing_actions import build_router as build_admin_router

LOOKUP = "/api/admin/billing/provider-invoices/{}/checkout-lookup"
WEBHOOK = "/api/webhook/stripe-provider-payments"
AUDIT = "admin.billing.provider_invoice.checkout_lookup"
BILLING_ADMIN = {"id": "billing-admin-1", "platform_role": "billing_admin", "role": "admin", "barn_id": "primary"}
REASON = {"reason": "Stripe timed out on the provider checkout; finding its session"}
LINES = [{"description": "Spring shots", "quantity": 1, "unit_amount": 120.0, "amount": 120.0}]
ACCOUNT = "acct_vet_payee"
ACCOUNT_SINCE = "2026-01-01T00:00:00+00:00"  # when onboarding created it, long before any claim
# What the provider checkout records on the invoice once Stripe answers with a session.
RECORD_FIELDS = ("platform_fee_cents", "platform_service_fee_cents", "platform_service_fee_bps", "buyer_price_cents",
                 "discount_cents", "amount_charged_cents", "payment_rail", "settlement_status", "pricing_version",
                 "payee_kind", "payee_connect_account_id")


class _Stripe:
    """Stands in for Stripe. `create` makes a session and may lose the reply; `list` pages the sessions that exist,
    newest first, as Stripe does; a paid session's PaymentIntent carries where its money went."""

    def __init__(self):
        self.sessions, self.created, self.list_calls, self.made, self.intents = [], [], [], {}, {}
        self.lose_reply, self.list_error, self.intent_error = True, None, None
        self.ignore_window = False  # a Stripe answer that disregards the `created` filter
        self.v1 = self
        self.checkout = SimpleNamespace(sessions=SimpleNamespace(create=self._create, list=self._list))
        self.payment_intents = SimpleNamespace(retrieve=self._retrieve)

    def add(self, **fields):
        now = int(time.time())
        row = {"id": f"cs_test_{len(self.sessions) + 1}", "object": "checkout.session", "mode": "payment",
               "currency": "usd", "status": "open", "payment_status": "unpaid", "created": now,
               "expires_at": now + 86400, "livemode": False, "metadata": {}, "payment_intent": None,
               "payment_method_types": ["card"], **fields}
        self.sessions.append(row)
        return row

    def _create(self, params, options=None):
        self.created.append({"params": params, "options": options})
        made = self.add(amount_total=params["line_items"][0]["price_data"]["unit_amount"],
                        metadata=dict(params["metadata"]), payment_method_types=list(params["payment_method_types"]))
        intent = params["payment_intent_data"]
        self.made[made["id"]] = {"destination": intent["transfer_data"]["destination"],
                                 "fee": intent["application_fee_amount"]}
        if self.lose_reply:
            raise stripe.APIConnectionError("Read timed out")
        return {"id": made["id"], "url": "https://checkout.stripe.com/c/test"}

    def pay(self, session, intent_id="pi_test_1", **intent):
        """The buyer pays: Stripe completes the session and its PaymentIntent shows the destination charge."""
        made = self.made[session["id"]]
        session.update(status="complete", payment_status="paid", payment_intent=intent_id)
        self.intents[intent_id] = {"id": intent_id, "object": "payment_intent", "amount": session["amount_total"],
                                   "currency": session["currency"], "status": "succeeded",
                                   "transfer_data": {"destination": made["destination"]},
                                   "application_fee_amount": made["fee"], **intent}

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
        return {"object": "list", "data": [dict(r) for r in rows[:limit]], "has_more": len(rows) > limit}

    def _retrieve(self, intent, params=None, options=None):
        if self.intent_error:
            raise self.intent_error
        return dict(self.intents[intent])


LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def _loopback_url(url: str) -> str:
    """The URL these cases may seed and drop a database on: one loopback seed and no credentials. A URL's first host
    is not its seed list (CodeRabbit on #1714), so the driver's own parser reads every seed."""
    from pymongo import uri_parser
    if not url.startswith("mongodb://"):  # an SRV record names hosts this check cannot see
        raise RuntimeError("These cases need an isolated loopback Mongo")
    parsed = uri_parser.parse_uri(url)
    if (len(parsed["nodelist"]) != 1 or parsed["nodelist"][0][0] not in LOOPBACK or parsed.get("username")):
        raise RuntimeError("These cases need an isolated loopback Mongo")
    return url


def _loopback_members(hello: dict) -> None:
    """The seed must be a writable primary whose set has only loopback members: the clients talk to the seed alone
    (directConnection), and a set reaching beyond loopback is not an isolated one."""
    members = [h for key in ("hosts", "passives", "arbiters") for h in hello.get(key, [])]
    if not hello.get("isWritablePrimary") or any(h.rsplit(":", 1)[0].strip("[]") not in LOOPBACK for h in members):
        raise RuntimeError("These cases need an isolated loopback Mongo")


def _direct_client(url: str, **kwargs) -> pymongo.MongoClient:
    """A client on the one loopback seed and nothing else: no replica-set discovery (CodeRabbit on #1714). The
    transactions these cases need run on a replica set's primary reached directly."""
    return pymongo.MongoClient(_loopback_url(url), directConnection=True, **kwargs)


def _direct_motor(url: str, **kwargs) -> AsyncIOMotorClient:
    return AsyncIOMotorClient(_loopback_url(url), directConnection=True, **kwargs)


@pytest.mark.parametrize("url", ["mongodb://localhost:27017,db.example.invalid:27017/", "mongodb://db.example.invalid:27017/",
                                 "mongodb://user:secret@localhost:27017/", "mongodb+srv://localhost/"])
def test_the_cases_refuse_a_mongo_that_is_not_one_loopback_seed(url):
    """CodeRabbit on #1714: a second seed, a remote seed, credentials or an SRV record are refused before anything is
    seeded or dropped; one loopback seed is accepted, with or without its replica set named."""
    with pytest.raises(RuntimeError):
        _loopback_url(url)
    for good in ("mongodb://localhost:27017", "mongodb://127.0.0.1:27017/?replicaSet=equinesyncCI"):
        assert _loopback_url(good) == good


def test_the_cases_refuse_a_replica_set_with_a_member_off_loopback():
    """CodeRabbit on #1714: the members a loopback seed discovers are checked too."""
    _loopback_members({"isWritablePrimary": True, "hosts": ["localhost:27017"]})
    _loopback_members({"isWritablePrimary": True})  # a standalone server names no members
    for hello in ({"isWritablePrimary": True, "hosts": ["localhost:27017", "db.example.invalid:27017"]},
                  {"isWritablePrimary": True, "passives": ["10.0.0.5:27017"]},
                  {"isWritablePrimary": False, "hosts": ["localhost:27017"]}):  # a secondary: not the one written to
        with pytest.raises(RuntimeError):
            _loopback_members(hello)


def test_the_cases_clients_reach_their_seed_alone():
    """CodeRabbit on #1714: every client these cases open connects directly to the one validated seed, so none can
    discover another member, even with a replica set named in the URL; a URL the check refuses opens no client."""
    for url in ("mongodb://localhost:27017", "mongodb://localhost:27017/?replicaSet=equinesyncCI"):
        sync, motor = _direct_client(url, connect=False), _direct_motor(url, connect=False)
        assert sync.options.direct_connection is True and motor.options.direct_connection is True
        sync.close(), motor.close()
    with pytest.raises(RuntimeError):
        _direct_client("mongodb://localhost:27017,db.example.invalid:27017/", connect=False)
    with pytest.raises(RuntimeError):
        _direct_motor("mongodb://db.example.invalid:27017/", connect=False)


def run(callback, monkeypatch, *, features="provider_checkout_lookup"):
    url = os.environ.get("PAYER_TEST_MONGO_URL")
    if not url:
        pytest.skip("Set PAYER_TEST_MONGO_URL to an isolated loopback Mongo replica set to run these cases")
    url = _loopback_url(url)
    # IDENTITY_FEATURES too (CodeRabbit on #1714): these cases expect today's billing set, whatever the shell has.
    for name in ("IDENTITY_FEATURES", "PROVIDER_FEATURES", "STRIPE_PROVIDER_WEBHOOK_SECRET",
                 "STRIPE_PROVIDER_CONNECT_WEBHOOK_SECRET"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("RESEND_API_KEY", "")
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_no_provider")
    monkeypatch.setenv("FINANCE_FEATURES", features)
    fake = _Stripe()
    monkeypatch.setattr(spp, "stripe_client", lambda *a, **k: fake)
    monkeypatch.setattr("routes.admin_billing_actions.stripe_client", lambda *a, **k: fake)
    monkeypatch.setattr(spp.payee_rules, "checkout_block_reason", lambda row, kind: None)

    async def go():
        mongo = _direct_motor(url, serverSelectionTimeoutMS=3000)
        try:  # before anything is seeded or dropped; a refused Mongo closes its client (the fourteenth review)
            _loopback_members(await mongo.admin.command("hello"))
        except BaseException:
            mongo.close()
            raise
        db = mongo["equinesync_provider_lookup_" + uuid4().hex[:12]]
        try:
            actors = {"owner": {"id": "owner", "barn_id": "barn", "role": "horse_owner", "minor_status": "adult",
                                "full_name": "Owner", "email": "owner@example.invalid", "account_status": "active"},
                      "vet": {"id": "vet", "barn_id": "barn", "role": "veterinarian", "minor_status": "adult",
                              "full_name": "Dr Vet", "email": "vet@example.invalid", "account_status": "active",
                              "stripe_connect_account_id": ACCOUNT, "stripe_connect_created_at": ACCOUNT_SINCE}}
            await db.users.insert_many([dict(a) for a in actors.values()])
            await db.barns.insert_many([{"id": "barn", "name": "Barn"}, {"id": "vetbarn", "name": "Practice"}])
            await db.horses.insert_one({"id": "horse", "name": "Bella", "barn_id": "barn", "owner_id": "owner"})
            await db.horse_provider_assignments.insert_one({"id": "hpa", "horse_id": "horse", "barn_id": "barn",
                                                            "provider_user_id": "vet", "status": "active",
                                                            "category": "vet"})
            actor = {"value": actors["owner"]}

            async def current():
                return dict(actor["value"])
            app = FastAPI()
            app.include_router(spp.build_router(db=db, get_current_user=current), prefix="/api")
            world = SimpleNamespace(db=db, fake=fake, actors=actors, actor=actor)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
                await callback(c, world)
        finally:
            try:
                await mongo.drop_database(db.name)
            finally:
                mongo.close()
    asyncio.run(go())


async def _issue(c, world):
    world.actor["value"] = world.actors["vet"]
    r = await c.post("/api/service-provider/invoices", json={"horse_id": "horse", "items": LINES})
    assert r.status_code == 200, r.text
    world.actor["value"] = world.actors["owner"]
    return r.json()


async def _checkout(c, row, rail="card"):
    return await c.post(f"/api/provider-invoices/{row['id']}/checkout", json={"payment_rail": rail})


async def _lose_reply(c, world, row, rail="card", *, age_minutes=6, before_metadata=False):
    """The checkout asks Stripe for its session and the reply is lost. With `before_metadata`, the session is one the
    checkout made before it named its destination in the session's metadata (FF-33-R001's metadata PR): such a
    session can still be in Stripe, and only the inference rule (Q34 point 2) can bind it unpaid."""
    with pytest.raises(stripe.APIConnectionError):
        await _checkout(c, row, rail)
    if before_metadata:
        from core import provider_checkout_lookup as plookup
        world.fake.sessions[-1]["metadata"].pop(plookup.METADATA_KEY)
    if age_minutes:
        await _age(world.db, row, minutes=age_minutes)


async def _age(db, row, *, minutes):
    """Move the held claim's start back, as if the checkout request ended that long ago."""
    held = await db.provider_invoices.find_one({"id": row["id"]})
    started = datetime.fromisoformat(held["financial_effect"]["started_at"]) - timedelta(minutes=minutes)
    await db.provider_invoices.update_one({"id": row["id"]}, {"$set": {"financial_effect.started_at": started.isoformat()}})
    return started


def _admin(db, user=None):
    who = dict(user or BILLING_ADMIN)
    who.setdefault("_privileged_session", proven_verdict())

    async def current():
        return dict(who)
    app = FastAPI()
    app.include_router(build_admin_router(db=db, get_current_user=current), prefix="/api")
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _lookup(db, row, body=REASON, user=None):
    async with _admin(db, user) as admin:
        return await admin.post(LOOKUP.format(row["id"]), json=body)


def _event(event_id, kind, session, row, **fields):
    return {"id": event_id, "type": kind, "data": {"object": {
        "id": session["id"], "object": "checkout.session", "metadata": {"provider_invoice_id": row["id"]},
        "currency": "usd", "amount_total": session.get("amount_total"), **fields}}}


def _outcomes(sink):
    return [a for a in sink if a["action"] == AUDIT]


async def _unchanged(db, row, held):
    assert await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0}) == held


def test_switched_off_the_lookup_is_absent_and_a_lost_reply_stays_held(monkeypatch):
    async def check(c, world):
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        held = await world.db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        assert held["financial_effect"]["state"] == "pending" and "stripe_checkout_session_id" not in held
        r = await _lookup(world.db, row)
        assert r.status_code == 404, r.text
        assert world.fake.list_calls == [] and await world.db.billing_actions.count_documents({}) == 0
        await _unchanged(world.db, row, held)
        assert (await _checkout(c, row)).status_code == 409  # still held, exactly as before
    run(check, monkeypatch, features="")


@pytest.mark.parametrize("switches, opens", [("", False), ("checkout_lookup", False), ("provider_checkout_lookup", True),
                                             ("checkout_lookup,provider_checkout_lookup", True)],
                         ids=["neither", "barn_switch_only", "own_switch_only", "both"])
def test_the_provider_lookup_answers_to_its_own_switch_only(monkeypatch, switches, opens):
    """Q36 on #1714: the provider route has its own switch, FINANCE_FEATURES=provider_checkout_lookup, and never reads
    the barn lookup's (FD-2026-09-20-13: one surface per step). Switched off, it is refused exactly as with both off:
    platform billing authority and the step-up first, then 404, with Stripe not read and nothing written."""
    async def check(c, world):
        db = world.db
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        held = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        capture_audit(monkeypatch, [])
        barn_admin = {"id": "barn-admin", "role": "admin", "barn_id": "barn"}
        assert (await _lookup(db, row, user=barn_admin)).status_code == 403
        stale = {**BILLING_ADMIN, "_privileged_session": proven_verdict(step_up=False)}
        refused = await _lookup(db, row, user=stale)
        assert refused.status_code == 403 and "Step-up verification required" in refused.text, refused.text
        r = await _lookup(db, row)
        if opens:
            assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
            return
        assert r.status_code == 404, r.text
        assert world.fake.list_calls == [] and await db.billing_actions.count_documents({}) == 0
        await _unchanged(db, row, held)
    run(check, monkeypatch, features=switches)


def test_only_platform_billing_authority_with_a_step_up_and_a_reason(monkeypatch):
    async def check(c, world):
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        support = {"id": "support-1", "platform_role": "support_admin", "role": "admin", "barn_id": "barn"}
        barn_admin = {"id": "barn-admin", "role": "admin", "barn_id": "barn"}
        for who in (support, barn_admin):
            assert (await _lookup(world.db, row, user=who)).status_code == 403, who
        stale = {**BILLING_ADMIN, "_privileged_session": proven_verdict(step_up=False)}
        r = await _lookup(world.db, row, user=stale)
        assert r.status_code == 403 and "Step-up verification required" in r.text, r.text
        assert (await _lookup(world.db, row, body={})).status_code == 422
        assert (await _lookup(world.db, row, body={"reason": "x"})).status_code == 422
        assert world.fake.list_calls == [] and await world.db.billing_actions.count_documents({}) == 0
    run(check, monkeypatch)


@pytest.mark.parametrize("rail", ["card", "bank_transfer"])
def test_a_lost_reply_is_bound_as_the_checkout_would_have_recorded_it(monkeypatch, rail):
    async def check(c, world):
        db, fake = world.db, world.fake
        # The checkout as it records a session when Stripe answers, on an invoice just like it.
        fake.lose_reply = False
        reference = await _issue(c, world)
        assert (await _checkout(c, reference, rail)).status_code == 200
        expected = await db.provider_invoices.find_one({"id": reference["id"]}, {"_id": 0})
        fake.lose_reply = True
        row = await _issue(c, world)
        await _lose_reply(c, world, row, rail)
        held = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        effect = held["financial_effect"]
        session = fake.sessions[-1]
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["verdict"], body["bound"], body["bound_session"]["id"]) == ("bound", True, session["id"])
        stored = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        assert stored["stripe_checkout_session_id"] == session["id"] and stored["financial_effect"] is None
        assert {f: stored.get(f) for f in RECORD_FIELDS} == {f: expected.get(f) for f in RECORD_FIELDS}
        assert stored["payee_connect_account_id"] == ACCOUNT and stored["status"] == "open"
        # The held claim is completed with the session, as the checkout completes it, and names the lookup.
        [proof] = stored["financial_effects"]
        assert {k: proof[k] for k in effect} == {**effect, "state": "completed"}
        assert proof["provider_id"] == session["id"] and proof["bound_by_lookup"] == body["action"]["lookup_id"]
        [entry] = await db.billing_actions.find({}, {"_id": 0}).to_list(10)
        assert (entry["action"], entry["verdict"], entry["session_id"]) == ("provider_invoice.checkout_lookup", "bound",
                                                                           session["id"])
        assert (entry["invoice_id"], entry["command_id"], entry["reason"]) == (row["id"], effect["id"], REASON["reason"])
        assert entry == body["action"]
        assert [(a["outcome"], a["metadata"]["verdict"]) for a in _outcomes(sink)] == [("success", "bound")]
        # Its expiry releases the provider invoice (FF-33-R001 PR 4), behind this lookup's switch, and the next step
        # says so, as the barn lookup's does.
        assert "Stripe expires it unpaid at" in body["next_step"]
        assert "Either way its own webhooks finish the attempt: an expiry releases the invoice." in body["next_step"]
        assert "does not release" not in body["next_step"]
        # Its own webhooks now finish it.
        if rail == "card":
            fake.pay(session)
            done = _event("evt_done", "checkout.session.completed", session, row, payment_status="paid",
                          payment_intent=session["payment_intent"])
            assert (await c.post(WEBHOOK, json=done)).status_code == 200
        else:
            fake.pay(session)
            authorised = _event("evt_auth", "checkout.session.completed", session, row, payment_status="unpaid",
                                payment_intent=session["payment_intent"])
            assert (await c.post(WEBHOOK, json=authorised)).status_code == 200
            assert (await db.provider_invoices.find_one({"id": row["id"]}))["settlement_status"] == "processing"
            settled = _event("evt_settled", "checkout.session.async_payment_succeeded", session, row,
                             payment_status="paid", payment_intent=session["payment_intent"])
            assert (await c.post(WEBHOOK, json=settled)).status_code == 200
        paid = await db.provider_invoices.find_one({"id": row["id"]})
        assert paid["status"] == "paid" and paid["stripe_payment_intent_id"] == session["payment_intent"]
    run(check, monkeypatch)


@pytest.mark.parametrize("case", ["not_held", "other_kind", "completed_claim", "session_recorded"])
def test_only_a_held_checkout_with_no_session_is_looked_up(monkeypatch, case):
    async def check(c, world):
        db = world.db
        row = await _issue(c, world)
        if case != "not_held":
            await _lose_reply(c, world, row)
        if case == "other_kind":
            await db.provider_invoices.update_one({"id": row["id"]}, {"$set": {"financial_effect.kind": "refund"}})
        if case == "completed_claim":
            await db.provider_invoices.update_one({"id": row["id"]}, {"$set": {"financial_effect.state": "completed"}})
        if case == "session_recorded":
            await db.provider_invoices.update_one({"id": row["id"]}, {"$set": {"stripe_checkout_session_id": "cs_x"}})
        held = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 409, r.text
        expected = {"not_held": "not held by a payment attempt", "other_kind": "held by another change",
                    "completed_claim": "not waiting on a lost Stripe reply",
                    "session_recorded": "already records a Stripe session"}[case]
        assert expected in r.json()["detail"]
        assert world.fake.list_calls == [] and await db.billing_actions.count_documents({}) == 0
        await _unchanged(db, row, held)
    run(check, monkeypatch)


def test_an_attempt_younger_than_five_minutes_is_not_looked_up(monkeypatch):
    async def check(c, world):
        row = await _issue(c, world)
        await _lose_reply(c, world, row, age_minutes=4)  # its checkout request may still be waiting on Stripe
        capture_audit(monkeypatch, [])
        r = await _lookup(world.db, row)
        assert r.status_code == 409 and "may still be waiting on Stripe" in r.json()["detail"], r.text
        assert world.fake.list_calls == [] and await world.db.billing_actions.count_documents({}) == 0
        await _age(world.db, row, minutes=2)  # five minutes and more since the claim
        r = await _lookup(world.db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
    run(check, monkeypatch)


def test_the_window_is_read_from_the_attempts_own_claim(monkeypatch):
    async def check(c, world):
        row = await _issue(c, world)
        await _lose_reply(c, world, row, age_minutes=0)
        started = await _age(world.db, row, minutes=180)  # the claim and its session, three hours before the lookup
        world.fake.sessions[-1]["created"] = int(started.timestamp()) + 2
        capture_audit(monkeypatch, [])
        r = await _lookup(world.db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        [listed] = world.fake.list_calls
        assert listed["created"] == {"gte": int(started.timestamp()) - 600, "lte": int(started.timestamp()) + 3600}
    run(check, monkeypatch)


@pytest.mark.parametrize("case, verdict, differs", [
    ("another_invoice", "not_found", None),
    ("before_the_window", "not_found", None),
    ("recorded_by_an_earlier_attempt", "not_found", None),
    ("two_sessions", "ambiguous", None),
    ("other_amount", "mismatch", ["amount"]),
    ("other_currency", "mismatch", ["currency"]),
    ("setup_mode", "mismatch", ["mode"]),
    ("other_payment_method", "mismatch", ["payment_method"]),
])
def test_a_session_outside_the_attempt_is_never_bound(monkeypatch, case, verdict, differs):
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        session = fake.sessions[-1]
        if case == "another_invoice":
            session["metadata"] = {"provider_invoice_id": "pinv_someone_else"}
        if case == "before_the_window":
            session["created"] -= 3600
        if case == "recorded_by_an_earlier_attempt":
            await db.provider_invoices.update_one({"id": row["id"]}, {"$push": {"financial_effects": {
                "id": "earlier", "kind": "checkout", "state": "completed", "provider_id": session["id"]}}})
        if case == "two_sessions":
            fake.add(amount_total=session["amount_total"], metadata=dict(session["metadata"]))
        if case == "other_amount":
            session["amount_total"] += 1
        if case == "other_currency":
            session["currency"] = "cad"
        if case == "setup_mode":
            session["mode"] = "setup"
        if case == "other_payment_method":
            session["payment_method_types"] = ["card", "link"]
        held = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["verdict"], body["bound"]) == (verdict, False)
        if differs:
            assert [s["differs"] for s in body["sessions"]] == [differs]
            # The words say what the lookup checks: what the checkout would make today, and where it pays.
            assert "differs from what the checkout would make today" in body["next_step"]
            assert "recipient" not in body["next_step"]
        if case == "two_sessions":  # neither was compared with the attempt, so neither reads as matching
            assert [s["differs"] for s in body["sessions"]] == [None, None]
        assert "stays held" in body["next_step"]
        await _unchanged(db, row, held)
        [entry] = await db.billing_actions.find({}, {"_id": 0}).to_list(10)
        assert (entry["verdict"], entry["session_id"]) == (verdict, None)
    run(check, monkeypatch)


def test_a_session_stripe_returns_outside_the_window_is_never_bound(monkeypatch):
    """The lookup applies the attempt's window itself, as well as asking Stripe for it."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        fake.sessions[-1]["created"] -= 7200
        fake.ignore_window = True
        held = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and (r.json()["verdict"], r.json()["sessions"]) == ("not_found", []), r.text
        await _unchanged(db, row, held)
    run(check, monkeypatch)


async def _unstore_payee_account(c, world, row_kind):
    """An invoice with no payee account stored on it (Q34 addendum on #1670), of either kind: one from before
    KYC-3, which stores no payee fields at all, or one issued while the provider had no Connected Account yet
    (who has one by the time the attempt is made)."""
    db = world.db
    if row_kind == "issued_before_the_account":
        vet = world.actors["vet"]
        onboarded = {key: vet.pop(key) for key in ("stripe_connect_account_id", "stripe_connect_created_at")}
        await db.users.update_one({"id": "vet"}, {"$unset": {key: "" for key in onboarded}})
        row = await _issue(c, world)
        assert (await db.provider_invoices.find_one({"id": row["id"]}))["payee_connect_account_id"] is None
        vet.update(onboarded)  # the provider onboards, and the payer then pays
        await db.users.update_one({"id": "vet"}, {"$set": onboarded})
        return row
    row = await _issue(c, world)
    await db.provider_invoices.update_one({"id": row["id"]}, {"$unset": {
        key: "" for key in ("payee_kind", "payee_id", "payee_name", "payee_connect_account_id", "payee_choice",
                            "payee_membership_role", "billed_by")}})
    return row


@pytest.mark.parametrize("made", ["before_the_metadata", "naming_its_destination"])
@pytest.mark.parametrize("case", ["as_claimed", "other_destination", "other_fee", "other_amount", "other_currency",
                                  "stored_account_differs", "account_replaced_since", "paid_without_intent"])
def test_a_paid_session_binds_on_stripes_own_record(monkeypatch, case, made):
    """A session with a PaymentIntent binds on Stripe's own record (Q34 on #1670): its destination, fee, amount and
    currency must be what the checkout would have asked for, and the account recorded is the one Stripe shows. A
    destination that is not today's payee account (also when the payee's account was replaced after the checkout),
    or not the invoice's stored account, stays held. A paid session is judged on its PaymentIntent only: one Stripe
    reports paid without naming it is never bound by inference. That holds for a session made before the checkout
    named its destination and for one that names it (the metadata PR); one whose named account is not the one
    Stripe paid stays held as `destination_metadata_differs` (Q35 on #1670)."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row, before_metadata=made == "before_the_metadata")
        session = fake.sessions[-1]
        fake.pay(session)
        intent = fake.intents["pi_test_1"]
        if case == "other_destination":
            intent["transfer_data"] = {"destination": "acct_someone_else"}
        if case == "other_fee":
            intent["application_fee_amount"] += 1
        if case == "other_amount":
            intent["amount"] += 1
        if case == "other_currency":
            intent["currency"] = "cad"
        if case == "stored_account_differs":  # Stripe paid today's payee account, which is not the one stored
            await db.provider_invoices.update_one({"id": row["id"]}, {"$set": {"payee_connect_account_id": "acct_old"}})
        if case == "account_replaced_since":  # the session named and paid the account the payee had then
            await db.users.update_one({"id": "vet"}, {"$set": {"stripe_connect_account_id": "acct_replacement"}})
        if case == "paid_without_intent":
            session["payment_intent"] = None
        held = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        if case == "as_claimed":
            body = r.json()
            assert body["verdict"] == "bound" and body["bound_session"]["status"] == "complete"
            stored = await db.provider_invoices.find_one({"id": row["id"]})
            assert stored["payee_connect_account_id"] == ACCOUNT
            assert stored["checkout_lookup_bind"]["destination_basis"] == "stripe"
            assert body["action"]["destination_basis"] == "stripe"
            # Q33: a paid bind says what to do if its payment event cannot be resent: the checkout settle step.
            assert PAID_Q33 in body["next_step"]
            return
        assert (r.json()["verdict"], r.json()["bound"]) == ("mismatch", False)
        expected = {"other_destination": "destination" if made == "before_the_metadata" else "destination_metadata_differs",
                    "other_fee": "fee", "other_amount": "amount", "other_currency": "currency",
                    "stored_account_differs": "payee_account_changed", "account_replaced_since": "destination",
                    "paid_without_intent": "payment_intent_missing"}[case]
        assert [s["differs"] for s in r.json()["sessions"]] == [[expected]]
        await _unchanged(db, row, held)
    run(check, monkeypatch)


@pytest.mark.parametrize("made", ["before_the_metadata", "naming_its_destination"])
@pytest.mark.parametrize("row_kind", ["before_kyc_3", "issued_before_the_account"])
@pytest.mark.parametrize("case", ["paid_to_todays_account", "paid_elsewhere", "unpaid"])
def test_an_invoice_with_no_stored_account_binds_only_on_stripes_record(monkeypatch, case, row_kind, made):
    """Q34 addendum on #1670: with no payee account stored, a paid session binds when Stripe shows its money went to
    today's payee account; one paid elsewhere stays held; an unpaid one made before the checkout named its
    destination stays held for the release. One that names it (the metadata PR, Q35) binds unpaid by that account,
    and paid elsewhere stays held as `destination_metadata_differs`."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _unstore_payee_account(c, world, row_kind)
        await _lose_reply(c, world, row, before_metadata=made == "before_the_metadata")
        session = fake.sessions[-1]
        if case != "unpaid":
            fake.pay(session)
        if case == "paid_elsewhere":
            fake.intents["pi_test_1"]["transfer_data"] = {"destination": "acct_someone_else"}
        held = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        if case == "paid_to_todays_account" or (case == "unpaid" and made == "naming_its_destination"):
            assert r.json()["verdict"] == "bound", r.text
            stored = await db.provider_invoices.find_one({"id": row["id"]})
            assert (stored["payee_connect_account_id"], stored["checkout_lookup_bind"]["destination_basis"]) == (
                ACCOUNT, "stripe" if case == "paid_to_todays_account" else "session_metadata")
            return
        assert (r.json()["verdict"], r.json()["bound"]) == ("mismatch", False)
        expected = {"paid_elsewhere": "destination" if made == "before_the_metadata" else "destination_metadata_differs",
                    "unpaid": "payee_account_unrecorded"}[case]
        assert [s["differs"] for s in r.json()["sessions"]] == [[expected]]
        await _unchanged(db, row, held)
    run(check, monkeypatch)


@pytest.mark.parametrize("case", ["account_unchanged", "account_changed", "account_missing", "since_unknown",
                                  "since_after_the_claim", "since_equal_to_the_claim"])
def test_an_unpaid_session_binds_only_by_inference_from_stored_facts(monkeypatch, case):
    """Q34 on #1670: an unpaid session's destination cannot be read, so a bind rests on an inference, made only
    when today's payee account is the invoice's stored one and stored data shows it unchanged since the claim:
    onboarding writes a payee's account only when the row has none, and stamps `stripe_connect_created_at`."""
    async def check(c, world):
        db = world.db
        row = await _issue(c, world)
        await _lose_reply(c, world, row, before_metadata=True)  # made before the checkout named its destination: the rule it tests is for such sessions
        held = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        claim = datetime.fromisoformat(held["financial_effect"]["started_at"])
        if case == "account_changed":
            await db.users.update_one({"id": "vet"}, {"$set": {"stripe_connect_account_id": "acct_vet_new"}})
        if case == "account_missing":
            await db.users.update_one({"id": "vet"}, {"$unset": {"stripe_connect_account_id": ""}})
        if case == "since_unknown":
            await db.users.update_one({"id": "vet"}, {"$unset": {"stripe_connect_created_at": ""}})
        if case == "since_after_the_claim":
            await db.users.update_one({"id": "vet"}, {"$set": {
                "stripe_connect_created_at": (claim + timedelta(minutes=1)).isoformat()}})
        if case == "since_equal_to_the_claim":  # the same instant at another offset: not "before", compared as
            await db.users.update_one({"id": "vet"}, {"$set": {  # instants (as strings it would read as earlier)
                "stripe_connect_created_at": claim.astimezone(timezone(timedelta(hours=-5))).isoformat()}})
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        if case == "account_unchanged":
            assert body["verdict"] == "bound", r.text
            stored = await db.provider_invoices.find_one({"id": row["id"]})
            # Marked as an inference, on the invoice and on the row: the account the checkout would have paid.
            assert stored["checkout_lookup_bind"] == {"lookup_id": body["action"]["lookup_id"],
                                                      "destination_basis": "inferred",
                                                      "session_id": world.fake.sessions[-1]["id"]}
            assert body["action"]["destination_basis"] == "inferred"
            assert "the account the checkout would have paid" in body["next_step"]
            return
        assert (body["verdict"], body["bound"]) == ("mismatch", False)
        expected = {"account_changed": "payee_account_changed", "account_missing": "payee_account_missing",
                    "since_unknown": "payee_account_unproven", "since_after_the_claim": "payee_account_unproven",
                    "since_equal_to_the_claim": "payee_account_unproven"}[case]
        assert [s["differs"] for s in body["sessions"]] == [[expected]]
        assert "the payee's account cannot be shown to be the one the checkout paid" in body["next_step"]
        await _unchanged(db, row, held)
    run(check, monkeypatch)


@pytest.mark.parametrize("case", ["names_todays_account", "names_another_account", "differs_from_the_stored_account",
                                  "account_replaced_since", "paid_and_names_stripes_destination",
                                  "paid_and_names_another_account", "not_an_account_id", "no_stored_account"])
def test_a_session_that_names_its_destination_is_compared_directly(monkeypatch, case):
    """Q35 on #1670: a session that carries its destination in its metadata (`provider_connect_account_id`) is
    compared directly. Unpaid, it binds when the account named is today's payee account and the invoice's stored
    one where there is one; that is not an inference, and with no account stored the metadata shows which account
    the lost checkout named. Naming the stored account is not enough: if the payee's account was replaced since,
    it stays held. Paid, Stripe's record governs, and metadata that differs from the PaymentIntent's
    destination stays held. A value that is not an account id stays held: there is no fall back to the inference,
    which here would bind (the provider's account was made long before the claim)."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await (_unstore_payee_account(c, world, "before_kyc_3") if case == "no_stored_account"
                     else _issue(c, world))
        await _lose_reply(c, world, row)
        session = fake.sessions[-1]
        named = {"names_another_account": "acct_someone_else", "paid_and_names_another_account": "acct_someone_else",
                 "not_an_account_id": "the vet's account"}.get(case, ACCOUNT)
        session["metadata"]["provider_connect_account_id"] = named
        if case == "differs_from_the_stored_account":  # today's account is the one named, not the one stored
            await db.provider_invoices.update_one({"id": row["id"]}, {"$set": {"payee_connect_account_id": "acct_old"}})
        if case == "account_replaced_since":  # the one named and stored is the account the payee had then, not today's
            await db.users.update_one({"id": "vet"}, {"$set": {"stripe_connect_account_id": "acct_replacement"}})
        if case.startswith("paid_"):
            fake.pay(session)
        held = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        bound = {"names_todays_account": "session_metadata", "no_stored_account": "session_metadata",
                 "paid_and_names_stripes_destination": "stripe"}
        if case in bound:
            assert body["verdict"] == "bound", r.text
            stored = await db.provider_invoices.find_one({"id": row["id"]})
            assert stored["checkout_lookup_bind"]["destination_basis"] == bound[case]
            assert stored["payee_connect_account_id"] == ACCOUNT
            assert "inferred from stored data" not in body["next_step"]
            return
        expected = {"names_another_account": "destination", "differs_from_the_stored_account": "payee_account_changed",
                    "account_replaced_since": "destination",
                    "paid_and_names_another_account": "destination_metadata_differs",
                    "not_an_account_id": "destination_metadata_unreadable"}[case]
        assert (body["verdict"], [s["differs"] for s in body["sessions"]]) == ("mismatch", [[expected]])
        await _unchanged(db, row, held)
    run(check, monkeypatch)


@pytest.mark.parametrize("rail", ["card", "bank_transfer"])
@pytest.mark.parametrize("case", ["account_stored", "no_stored_account"])
def test_a_session_the_checkout_made_is_bound_by_the_destination_it_names(monkeypatch, case, rail):
    """FF-33-R001's metadata PR (Q35 on #1670): where the reader meets the writer. A session made by the real checkout,
    whose reply was lost, names its destination in its own metadata, so the lookup binds it by comparing that
    account, not by inference: it carries no inference mark, and it binds even on an invoice that stores no payee
    account, where the inference rule would leave it held (`payee_account_unrecorded`). A key the writer and the
    reader spelled differently would fail here."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await (_unstore_payee_account(c, world, "before_kyc_3") if case == "no_stored_account"
                     else _issue(c, world))
        await _lose_reply(c, world, row, rail)
        assert fake.sessions[-1]["metadata"]["provider_connect_account_id"] == ACCOUNT  # as Stripe stores it
        held = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        assert ("payee_connect_account_id" in held) == (case == "account_stored")
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        stored = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        assert stored["checkout_lookup_bind"]["destination_basis"] == "session_metadata"
        assert r.json()["action"]["destination_basis"] == "session_metadata"
        assert stored["payee_connect_account_id"] == ACCOUNT
        assert "inferred from stored data" not in r.json()["next_step"]
    run(check, monkeypatch)


@pytest.mark.parametrize("made", ["before_the_metadata", "naming_its_destination"])
@pytest.mark.parametrize("rail", ["card", "bank_transfer"])
@pytest.mark.parametrize("case", ["confirmed", "paid_elsewhere"])
def test_a_lookup_bound_payment_settles_only_once_stripe_confirms_its_destination(monkeypatch, case, rail, made):
    """Q34 on #1670, point 3: when a lookup-bound session is paid, the payment webhook reads its PaymentIntent and
    confirms the destination against the recorded account before it marks the invoice paid: on a card, at
    checkout.session.completed; on a bank transfer, at checkout.session.async_payment_succeeded, which settles it.
    A different destination does not settle: the invoice stays held and the delivery is recorded as needing
    reconciliation. That holds for every lookup-bound invoice (Q35): one bound by inference, from a session made
    before the checkout named its destination, and one bound by the destination its session names."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row, rail, before_metadata=made == "before_the_metadata")
        session = fake.sessions[-1]
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        assert (await db.provider_invoices.find_one({"id": row["id"]}))["checkout_lookup_bind"]["destination_basis"] == (
            "inferred" if made == "before_the_metadata" else "session_metadata")
        fake.pay(session)
        if case == "paid_elsewhere":
            fake.intents["pi_test_1"]["transfer_data"] = {"destination": "acct_someone_else"}
        kind = "checkout.session.completed"
        if rail == "bank_transfer":  # authorised first, settled later
            authorised = _event("evt_auth", kind, session, row, payment_status="unpaid",
                                payment_intent=session["payment_intent"])
            assert (await c.post(WEBHOOK, json=authorised)).status_code == 200
            assert (await db.provider_invoices.find_one({"id": row["id"]}))["settlement_status"] == "processing"
            kind = "checkout.session.async_payment_succeeded"
        done = _event("evt_done", kind, session, row, payment_status="paid", payment_intent=session["payment_intent"])
        assert (await c.post(WEBHOOK, json=done)).status_code == 200
        stored = await db.provider_invoices.find_one({"id": row["id"]})
        delivery = await db.provider_billing_events.find_one({"id": "evt_done"})
        if case == "confirmed":
            assert stored["status"] == "paid" and delivery["processing_status"] == "ok"
            if rail == "bank_transfer":
                assert stored["settlement_status"] == "settled"
            return
        assert stored["status"] == "open" and "paid_at" not in stored
        if rail == "card":
            assert "stripe_payment_intent_id" not in stored
        else:
            assert stored["settlement_status"] == "processing"
        assert delivery["processing_status"] == "failed"
        assert "invoice_destination_requires_reconciliation" in delivery["summary"]
    run(check, monkeypatch)


def test_only_the_session_the_lookup_bound_is_confirmed_against_stripe(monkeypatch):
    """The invoice's marker names the session the lookup bound, and only that session's payment is read again. A
    later session recorded on the invoice by an ordinary checkout (FF-33-R001 PR 4's release of an expired
    session lets one be made) settles as ordinary checkouts do, with no PaymentIntent read, so Stripe being
    unreachable does not fail its delivery."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        bound = fake.sessions[-1]
        assert (await db.provider_invoices.find_one({"id": row["id"]}))["checkout_lookup_bind"]["session_id"] == bound["id"]
        later = fake.add(amount_total=bound["amount_total"], status="complete", payment_status="paid",
                         payment_intent="pi_later")
        await db.provider_invoices.update_one({"id": row["id"]}, {"$set": {"stripe_checkout_session_id": later["id"]}})
        fake.intent_error = stripe.APIConnectionError("Stripe is unreachable")  # a read would fail the delivery
        done = _event("evt_later", "checkout.session.completed", later, row, payment_status="paid",
                      payment_intent="pi_later")
        assert (await c.post(WEBHOOK, json=done)).status_code == 200
        paid = await db.provider_invoices.find_one({"id": row["id"]})
        assert (paid["status"], paid["stripe_payment_intent_id"]) == ("paid", "pi_later")
    run(check, monkeypatch)


def test_a_marker_that_names_no_session_is_still_confirmed_against_stripe(monkeypatch):
    """A lookup-bound invoice whose marker names no session (written before markers named one) is read again, never
    passed over: a payment Stripe sent elsewhere does not settle it."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        session = fake.sessions[-1]
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        await db.provider_invoices.update_one({"id": row["id"]}, {"$unset": {"checkout_lookup_bind.session_id": ""}})
        fake.pay(session)
        fake.intents["pi_test_1"]["transfer_data"] = {"destination": "acct_someone_else"}
        done = _event("evt_done", "checkout.session.completed", session, row, payment_status="paid",
                      payment_intent=session["payment_intent"])
        assert (await c.post(WEBHOOK, json=done)).status_code == 200
        assert (await db.provider_invoices.find_one({"id": row["id"]}))["status"] == "open"
        delivery = await db.provider_billing_events.find_one({"id": "evt_done"})
        assert "invoice_destination_requires_reconciliation" in delivery["summary"]
    run(check, monkeypatch)


PRACTICE_ACCOUNT = "acct_practice_payee"


async def _bill_through_practice(c, world):
    """An invoice billed through a practice (KYC-3): its money goes to the practice's own Connected Account, and
    when that account was created is on the practice's row. The provider's own row shows an account made long
    before any claim, so a lookup that read the provider's row instead would bind where it must not."""
    db = world.db
    row = await _issue(c, world)
    await db.provider_practices.insert_one({"id": "practice_1", "name": "Valley Practice",
                                            "stripe_connect_account_id": PRACTICE_ACCOUNT,
                                            "stripe_connect_created_at": ACCOUNT_SINCE})
    await db.provider_invoices.update_one({"id": row["id"]}, {"$set": {
        "payee_kind": "practice", "payee_id": "practice_1", "payee_connect_account_id": PRACTICE_ACCOUNT}})
    return row


@pytest.mark.parametrize("made", ["before_the_metadata", "naming_its_destination"])
@pytest.mark.parametrize("case", ["inferred", "practice_onboarded_after_the_claim", "paid_to_the_practice",
                                  "paid_to_the_provider"])
def test_a_practice_invoice_is_judged_on_the_practices_own_account(monkeypatch, case, made):
    """A practice invoice pays the practice's Connected Account (`provider_payee.load_payee_row`), so the lookup
    compares with that account and reads when the practice's row says it was created, never the provider's: an
    unpaid session binds by inference on the practice's stamp, and the payment webhook confirms the practice's
    account; a practice account made after the claim stays held; a paid session binds only when Stripe paid the
    practice. A session that names its destination (the metadata PR, Q35) binds unpaid by the practice's account it
    names, needing no inference and so no stamp before the claim; paid to the provider instead, it stays held as
    `destination_metadata_differs`."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _bill_through_practice(c, world)
        await _lose_reply(c, world, row, before_metadata=made == "before_the_metadata")
        session = fake.sessions[-1]
        assert fake.made[session["id"]]["destination"] == PRACTICE_ACCOUNT
        held = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        if case == "practice_onboarded_after_the_claim":
            claim = datetime.fromisoformat(held["financial_effect"]["started_at"])
            await db.provider_practices.update_one({"id": "practice_1"}, {"$set": {
                "stripe_connect_created_at": (claim + timedelta(minutes=1)).isoformat()}})
        if case.startswith("paid_"):
            fake.pay(session)
        if case == "paid_to_the_provider":
            fake.intents["pi_test_1"]["transfer_data"] = {"destination": ACCOUNT}
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        named = made == "naming_its_destination"
        if case in ("inferred", "paid_to_the_practice") or (named and case == "practice_onboarded_after_the_claim"):
            assert body["verdict"] == "bound", r.text
            stored = await db.provider_invoices.find_one({"id": row["id"]})
            basis = "stripe" if case == "paid_to_the_practice" else "session_metadata" if named else "inferred"
            assert (stored["payee_connect_account_id"], stored["checkout_lookup_bind"]["destination_basis"]) == (
                PRACTICE_ACCOUNT, basis)
            if case != "paid_to_the_practice":
                fake.pay(session)
                done = _event("evt_done", "checkout.session.completed", session, row, payment_status="paid",
                              payment_intent=session["payment_intent"])
                assert (await c.post(WEBHOOK, json=done)).status_code == 200
                assert (await db.provider_invoices.find_one({"id": row["id"]}))["status"] == "paid"
            return
        expected = {"practice_onboarded_after_the_claim": "payee_account_unproven",
                    "paid_to_the_provider": "destination_metadata_differs" if named else "destination"}[case]
        assert (body["verdict"], [s["differs"] for s in body["sessions"]]) == ("mismatch", [[expected]])
        await _unchanged(db, row, held)
    run(check, monkeypatch)


@pytest.mark.parametrize("case", ["no_write_between", "authorised_during_the_check", "returned_during_the_check"])
def test_a_lookup_bound_transfer_settles_even_when_its_authorisation_lands_during_the_check(monkeypatch, case):
    """CodeRabbit on #1714: the settle reads the invoice, waits for Stripe's PaymentIntent, then writes on the invoice
    as read. A bank transfer's authorisation (checkout.session.completed, unpaid) landing during that wait changes the
    invoice: the settle reads it again, checks it again, and settles, rather than failing a delivery Stripe will not
    send again. A return that lands meanwhile is never settled over: the delivery fails, as before. Ordinary
    checkouts are not read again, so their write is unchanged."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row, "bank_transfer")
        session = fake.sessions[-1]
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        fake.pay(session)
        sync = _direct_client(os.environ["PAYER_TEST_MONGO_URL"])
        try:
            if case != "no_write_between":
                invoices, real = sync[db.name].provider_invoices, fake._retrieve
                lands = ({"settlement_status": "processing", "authorized_at": "2026-11-28T00:00:00+00:00"}
                         if case == "authorised_during_the_check" else
                         {"settlement_status": "returned", "payment_returned_at": "2026-11-28T00:00:00+00:00"})

                def retrieve_while_the_authorisation_lands(intent, params=None, options=None):
                    invoices.update_one({"id": row["id"]}, {"$set": {
                        **lands, "stripe_payment_intent_id": session["payment_intent"]}})
                    return real(intent, params, options)
                fake.payment_intents = SimpleNamespace(retrieve=retrieve_while_the_authorisation_lands)
            done = _event("evt_settled", "checkout.session.async_payment_succeeded", session, row,
                          payment_status="paid", payment_intent=session["payment_intent"])
            assert (await c.post(WEBHOOK, json=done)).status_code == 200
        finally:
            sync.close()
        stored = await db.provider_invoices.find_one({"id": row["id"]})
        delivery = await db.provider_billing_events.find_one({"id": "evt_settled"})
        if case == "returned_during_the_check":
            assert (stored["status"], stored["settlement_status"], delivery["processing_status"]) == (
                "open", "returned", "failed")
            assert "invoice_state_requires_reconciliation" in delivery["summary"]
            return
        assert (stored["status"], stored["settlement_status"], delivery["processing_status"]) == ("paid", "settled", "ok")
        assert stored["stripe_payment_intent_id"] == session["payment_intent"]
    run(check, monkeypatch)


@pytest.mark.parametrize("case", ["returned_before", "another_intent_before"])
def test_a_lookup_bound_settle_never_settles_over_a_return_or_another_payment(monkeypatch, case):
    """CodeRabbit on #1714: a lookup-bound invoice already returned, or already recording another PaymentIntent, when
    the paid event is first read is never marked paid over it: the delivery fails for reconciliation, before Stripe
    is read, and what is recorded stays as it was."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row, "bank_transfer")
        session = fake.sessions[-1]
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        fake.pay(session)
        recorded = ({"settlement_status": "returned", "stripe_payment_intent_id": session["payment_intent"]}
                    if case == "returned_before" else
                    {"settlement_status": "processing", "stripe_payment_intent_id": "pi_another"})
        await db.provider_invoices.update_one({"id": row["id"]}, {"$set": recorded})
        fake.intent_error = stripe.APIConnectionError("must not be read")
        done = _event("evt_settled", "checkout.session.async_payment_succeeded", session, row, payment_status="paid",
                      payment_intent=session["payment_intent"])
        assert (await c.post(WEBHOOK, json=done)).status_code == 200
        stored = await db.provider_invoices.find_one({"id": row["id"]})
        delivery = await db.provider_billing_events.find_one({"id": "evt_settled"})
        assert stored["status"] == "open" and {k: stored[k] for k in recorded} == recorded
        assert delivery["processing_status"] == "failed"
        assert "invoice_state_requires_reconciliation" in delivery["summary"]
        # The failed delivery resent (as an operator would, from Stripe) fails the same way and settles nothing.
        assert (await c.post(WEBHOOK, json=done)).status_code == 200
        again = await db.provider_invoices.find_one({"id": row["id"]})
        assert again["status"] == "open" and {k: again[k] for k in recorded} == recorded
        assert (await db.provider_billing_events.find_one({"id": "evt_settled"}))["processing_status"] == "failed"
    run(check, monkeypatch)


@pytest.mark.parametrize("case", ["another_intent_recorded", "same_intent_recorded", "no_intent_recorded",
                                  "ordinary_checkout_another_intent", "marker_names_no_session_another_intent",
                                  "later_ordinary_session_another_intent"])
def test_a_lookup_bound_authorisation_never_replaces_another_payment(monkeypatch, case):
    """CodeRabbit on #1714: a bank transfer's authorisation (checkout.session.completed, unpaid) on a lookup-bound
    invoice that already records another PaymentIntent fails for reconciliation and leaves the invoice as it was, so
    the paid event after it cannot settle over that PaymentIntent either. That holds for a marker that names no
    session too, as the paid event's check reads one. The same PaymentIntent, or none, is authorised as before. An
    ordinary checkout's authorisation is unchanged: it records the event's PaymentIntent, and so does a later
    session an ordinary checkout recorded on an invoice whose marker names the session the lookup bound (the
    independent review of fc1f4b07)."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        if case.startswith("ordinary"):
            fake.lose_reply = False
            assert (await _checkout(c, row, "bank_transfer")).status_code == 200
        else:
            await _lose_reply(c, world, row, "bank_transfer")
            capture_audit(monkeypatch, [])
            r = await _lookup(db, row)
            assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        session = fake.sessions[-1]
        fake.pay(session)
        if case.startswith("marker_names_no_session"):
            await db.provider_invoices.update_one({"id": row["id"]}, {"$unset": {"checkout_lookup_bind.session_id": ""}})
        if case.startswith("later_ordinary_session"):
            # A later session an ordinary checkout recorded (FF-33-R001 PR 4's release lets one be made).
            session = fake.add(amount_total=session["amount_total"], status="complete", payment_status="unpaid",
                               payment_intent="pi_later", payment_method_types=["us_bank_account"])
            await db.provider_invoices.update_one({"id": row["id"]}, {"$set": {"stripe_checkout_session_id": session["id"]}})
        recorded = {"same_intent_recorded": session["payment_intent"], "no_intent_recorded": None}.get(case, "pi_another")
        if recorded:
            await db.provider_invoices.update_one({"id": row["id"]}, {"$set": {"stripe_payment_intent_id": recorded}})
        held = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        authorised = _event("evt_auth", "checkout.session.completed", session, row, payment_status="unpaid",
                            payment_intent=session["payment_intent"])
        assert (await c.post(WEBHOOK, json=authorised)).status_code == 200
        delivery = await db.provider_billing_events.find_one({"id": "evt_auth"})
        stored = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        if case in ("another_intent_recorded", "marker_names_no_session_another_intent"):
            assert delivery["processing_status"] == "failed"
            assert "invoice_state_requires_reconciliation" in delivery["summary"]
            assert stored == held
            settled = _event("evt_settled", "checkout.session.async_payment_succeeded", session, row,
                             payment_status="paid", payment_intent=session["payment_intent"])
            assert (await c.post(WEBHOOK, json=settled)).status_code == 200
            assert await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0}) == held
            assert (await db.provider_billing_events.find_one({"id": "evt_settled"}))["processing_status"] == "failed"
            return
        assert (delivery["processing_status"], stored["status"], stored["settlement_status"],
                stored["stripe_payment_intent_id"]) == ("ok", "open", "processing", session["payment_intent"])
    run(check, monkeypatch)


@pytest.mark.parametrize("case", ["another_intent_recorded", "same_intent_recorded", "no_intent_recorded",
                                  "ordinary_checkout_another_intent", "marker_names_no_session_another_intent",
                                  "later_ordinary_session_another_intent", "returned_before_another_intent",
                                  "returned_before_same_intent"])
def test_a_lookup_bound_return_never_replaces_another_payment(monkeypatch, case):
    """CodeRabbit on #1714 (51d08267): a bank transfer's return (checkout.session.async_payment_failed) on a
    lookup-bound invoice that already records another PaymentIntent fails for reconciliation: the invoice is left as it
    was, no returned-payment fee is recorded and no one is told, as the authorisation and the paid event refuse it. The
    same PaymentIntent, or none, is returned as before. An ordinary checkout's return is unchanged, and so is a later
    session an ordinary checkout recorded on an invoice whose marker names the session the lookup bound. The check
    comes before the answer for an invoice already returned (the seventh independent review): a return resent on
    another PaymentIntent fails the same way, and one resent on the same PaymentIntent is answered as applied, with
    nothing written again."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        if case.startswith("ordinary"):
            fake.lose_reply = False
            assert (await _checkout(c, row, "bank_transfer")).status_code == 200
        else:
            await _lose_reply(c, world, row, "bank_transfer")
            capture_audit(monkeypatch, [])
            r = await _lookup(db, row)
            assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        session = fake.sessions[-1]
        fake.pay(session)
        if case.startswith("marker_names_no_session"):
            await db.provider_invoices.update_one({"id": row["id"]}, {"$unset": {"checkout_lookup_bind.session_id": ""}})
        if case.startswith("later_ordinary_session"):
            # A later session an ordinary checkout recorded (FF-33-R001 PR 4's release lets one be made).
            session = fake.add(amount_total=session["amount_total"], status="complete", payment_status="unpaid",
                               payment_intent="pi_later", payment_method_types=["us_bank_account"])
            await db.provider_invoices.update_one({"id": row["id"]}, {"$set": {"stripe_checkout_session_id": session["id"]}})
        recorded = {"same_intent_recorded": session["payment_intent"], "no_intent_recorded": None,
                    "returned_before_same_intent": session["payment_intent"]}.get(case, "pi_another")
        await db.provider_invoices.update_one({"id": row["id"]}, {"$set": {
            "settlement_status": "returned" if case.startswith("returned_before") else "processing",
            **({"stripe_payment_intent_id": recorded} if recorded else {})}})
        held = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        returned = _event("evt_returned", "checkout.session.async_payment_failed", session, row,
                          payment_status="unpaid", payment_intent=session["payment_intent"])
        assert (await c.post(WEBHOOK, json=returned)).status_code == 200
        delivery = await db.provider_billing_events.find_one({"id": "evt_returned"})
        stored = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        told = await db.notifications.count_documents({"event_type": "provider_invoice.payment_returned"})
        if case in ("another_intent_recorded", "marker_names_no_session_another_intent",
                    "returned_before_another_intent"):
            assert delivery["processing_status"] == "failed"
            assert "invoice_state_requires_reconciliation" in delivery["summary"]
            assert stored == held and told == 0
            return
        if case == "returned_before_same_intent":  # answered as applied, nothing written or sent again
            assert delivery["processing_status"] == "ok" and stored == held and told == 0
            return
        assert (delivery["processing_status"], stored["status"], stored["settlement_status"],
                stored["stripe_payment_intent_id"]) == ("ok", "open", "returned", session["payment_intent"])
        assert stored["returned_payment_fee_due_cents"] > 0 and told >= 1
    run(check, monkeypatch)


@pytest.mark.parametrize("status", ["open", "complete", "expired", "not_recorded"])
def test_a_lookup_again_says_what_an_unpaid_session_could_have_become(status):
    """CodeRabbit on #1714 and the seventh independent review: a lookup again answers from the bind's row, whose
    statuses are the session's when it was bound. An open, unpaid session may since have been paid or have expired; a
    complete, unpaid one is a bank transfer, which settles or is returned; one already expired is released by its
    expiry event (FF-33-R001 PR 4), as the barn lookup answers it. None of them is spoken of as still to be paid."""
    from core import provider_checkout_lookup as plookup
    from core import invoice_checkout_lookup as shared
    row = {"lookup_id": "lk_1", "session_id": "cs_1", "session_payment_status": "unpaid",
           "session_expires_at": 1_700_000_000, "destination_basis": plookup.INFERRED}
    if status != "not_recorded":
        row["session_status"] = status
    step = plookup.already_bound(row, [])["next_step"]
    # Each asks for a resend, with Stripe's limits; an expired session is told when its expiry event can last be resent,
    # and gets no payment webhook to confirm an inference (the ninth review).
    assert shared.RESEND_LIMIT in step, step
    assert (shared.resend_deadline("expired", row["session_expires_at"]) in step) == (status == "expired"), step
    assert (plookup.INFERRED_STEP in step) == (status != "expired"), step
    # The eleventh review: an open session may still be open, or have become a bank transfer since returned, so its
    # resend is asked only once it was paid, expired, settled or returned.
    asked = (" If it was paid or has expired, or completed as a bank transfer that has since settled or been returned, "
             "and the invoice still shows this attempt held, resend its events from Stripe.")
    want = {"open": "was open and unpaid when it was bound, so it may since have been paid or have expired; its own "
                    "webhooks finish the attempt either way, as an expiry releases the invoice." + asked,
            "complete": "was complete but not yet paid when it was bound: a bank transfer, which "
                        "checkout.session.async_payment_succeeded settles or checkout.session.async_payment_failed "
                        "marks returned. If it has settled or been returned",
            "expired": "had already expired unpaid when it was bound, so its expiry event releases the invoice. If "
                       "the invoice still shows this attempt held, resend that event from Stripe.",
            "not_recorded": "was not paid when it was bound, so it may since have been paid or have expired."
                            + asked}[status]
    assert want in step, step
    assert "once the session is paid" not in step
    if status in ("complete", "expired"):
        assert "may since have been paid" not in step, step
    # The webhook record was read and holds no expiry recorded as ignored (the first review of FF-33-R001 PR 4), so
    # nothing is said of one; an expiry ignored before the release was in effect is answered by
    # test_an_expiry_ignored_while_the_release_was_off_is_answered_held.
    assert plookup.IGNORED_UNREAD not in step and plookup.IGNORED_EXPIRY not in step, step
    # Past Stripe's resend limits an expired session's invoice is released by the checkout release step (FF-33-R001
    # PR 5); any other may be paid, and the settle step follows, beside what an expiry or a return past the limits
    # leaves (the reviews of the settle PR).
    if status == "expired":
        assert step.count(shared.RELEASE_PAST_LIMIT) == 1 and "checkout settle step" not in step, step
        assert "webhooks finish" not in step, step
    else:
        assert shared.RELEASE_PAST_LIMIT not in step and "checkout settle step" in step, step
        held = shared.RETURNED_PAST_LIMIT if status == "complete" else shared.UNPAID_PAST_LIMIT
        assert held in step, step


def _answer_combinations():
    """Every bind and lookup-again answer a provider lookup can give (the tenth independent review): each status Stripe
    sends, with the payment statuses it can have, each destination basis, and a record unreadable, empty or listing a
    delivery. Open and expired sessions are never paid. Where the record was read and the session can have expired
    (any unpaid one but a bank transfer, at the bind as when asked about again: Stripe can expire an open one during the
    bind, the third review), it may also hold the session's expiry recorded as ignored before the release was in effect
    (the reviews of FF-33-R001 PR 4)."""
    from core import provider_checkout_lookup as plookup
    now = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
    future, past = int(now.timestamp()) + 3600, int(now.timestamp()) - 3600
    for status, expires, payments in (("open", future, ("unpaid",)), ("open", past, ("unpaid",)),
                                      ("complete", future, ("paid", "unpaid")), ("expired", past, ("unpaid",))):
        for payment in payments:
            for basis in (plookup.STRIPE, plookup.SESSION_METADATA, plookup.INFERRED):
                for resend in (None, [], [{"id": "evt_a"}]):
                    session = {"id": "cs_1", "status": status, "payment_status": payment, "expires_at": expires}
                    row = {"lookup_id": "lk_1", "session_id": "cs_1", "session_status": status,
                           "session_payment_status": payment, "session_expires_at": expires, "destination_basis": basis}
                    case = f"{status}{'-past' if status == 'open' and expires == past else ''}-{payment}-{basis}-{resend}"
                    for ignored in ((None,) if resend is None else (False, True)):
                        named = case + ("-ignored" if ignored else "")
                        if ignored and (payment != "unpaid" or status == "complete"):
                            continue  # Stripe never expires a completed session
                        yield named, "bind", status, payment, basis, resend, ignored, plookup.bound_next_step(
                            session, resend, now=now, basis=basis, ignored=ignored)
                        yield named, "again", status, payment, basis, resend, ignored, plookup.already_bound(
                            row, resend, ignored=ignored)["next_step"]


def test_every_answer_is_true_for_what_the_session_can_still_do():
    """The tenth independent review: each answer is read against what can still happen to the session. A record that
    could not be read is never said to show no unapplied delivery; Stripe's resend limits come only with a resend to
    make; an expired session is released by its expiry event (FF-33-R001 PR 4), so it is asked for that event and
    promised no payment, unless the record shows that event ignored before the release was in effect, when no resend
    can release it and the invoice stays held (the first review of PR 4), and an unreadable record is answered with what
    a resend of an ignored one does; a bank transfer still to settle is not taken for a lost event; and an open session
    asked about again may since have expired."""
    import re
    from core import invoice_checkout_lookup as shared, provider_checkout_lookup as plookup
    resend_word = re.compile(r"\bresend\b")  # any instruction to resend, however worded (CodeRabbit on f308073c)
    released = re.compile(r"\bexpiry (event )?releases the invoice\b")
    wrong = []
    for case, fn, status, payment, basis, resend, ignored, text in _answer_combinations():
        low = text.lower()
        if ignored:
            # Its expiry is recorded as ignored, and the ledger answers a resend of it as a duplicate: no event
            # releases the invoice. The answer says so, asks for no resend, names no limit or deadline, promises no
            # release by an event or payment, and names the checkout release step (FF-33-R001 PR 5).
            rest = text.replace(plookup.IGNORED_EXPIRY, "").lower()
            if plookup.IGNORED_EXPIRY not in text or plookup.IGNORED_UNREAD in text:
                wrong.append((fn, case, "an expiry recorded as ignored is not answered as one"))
            if shared.RELEASE_STEP not in text:
                wrong.append((fn, case, "an expiry recorded as ignored is not told of the release step"))
            if (resend_word.search(rest) or shared.RESEND_LIMIT in text or released.search(rest) or "30 days" in text
                    or "settle step" in rest or plookup.INFERRED_STEP in text or "webhooks finish" in rest):
                wrong.append((fn, case, "an expiry recorded as ignored is answered as if something could finish it"))
            continue
        if plookup.IGNORED_EXPIRY in text:
            wrong.append((fn, case, "an expiry not recorded as ignored is said to be"))
        without_limit = text.replace(shared.RESEND_LIMIT, "").replace(plookup.IGNORED_UNREAD, "")
        if resend is None and "no unapplied delivery" in low:
            wrong.append((fn, case, "claims an unreadable record shows no unapplied delivery"))
        # The webhook answers 200 to a delivery it records as not applied, so Stripe shows it delivered: with the
        # record unreadable, the operator is told to resend those too, not only the ones Stripe shows failed
        # (CodeRabbit on f308073c).
        if resend is None and ("shows as delivered" not in low or "any that failed" in low):
            wrong.append((fn, case, "an unreadable record's resend left to the deliveries Stripe shows failed"))
        # Q33 on #1670: a session not paid at the bind may since have been paid; where its resend limits are named,
        # the answer says what follows if its payment event can no longer be resent (CodeRabbit on f308073c).
        if (payment != "paid" and status != "expired" and shared.RESEND_LIMIT in text
                and shared.SETTLE_STEP_IF_PAID not in text):
            wrong.append((fn, case, "a session that may since have been paid is not told what follows past the limits"))
        if shared.SETTLE_STEP_IF_PAID in text and (payment == "paid" or status == "expired"):
            wrong.append((fn, case, "a session paid, or expired, at the bind told what follows if it was since paid"))
        # The review of the settle PR: never "settle it" and, unconditionally, "it stays held". What an expiry or a
        # return past the limits leaves is said as a condition (CodeRabbit on #1783).
        conditional = text.replace(shared.RETURNED_PAST_LIMIT, "").replace(shared.UNPAID_PAST_LIMIT, "")
        if "checkout settle step" in text and "stays held" in conditional:
            wrong.append((fn, case, "tells the operator to settle the invoice and that it stays held"))
        # CodeRabbit on #1783: a session not paid at the bind may be a bank transfer since returned, or (unless it is
        # one) have expired, either of whose events past the limits leaves the invoice held; the settle step is never
        # said without it, and a bank transfer, which cannot expire, is not told it may have (the barn's rules).
        transfer = status == "complete" and payment == "unpaid"
        if shared.SETTLE_STEP_IF_PAID in text and (shared.RETURNED_PAST_LIMIT if transfer
                                                   else shared.UNPAID_PAST_LIMIT) not in text:
            wrong.append((fn, case, "a session that may be paid yet is not told what an expiry or return leaves"))
        if transfer and shared.UNPAID_PAST_LIMIT in text:
            wrong.append((fn, case, "a bank transfer still to settle is told it may have expired"))
        asked = bool(resend_word.search(without_limit.lower()))
        if shared.RESEND_LIMIT in text and not asked:
            wrong.append((fn, case, "names the resend limits with no resend to make"))
        if asked and shared.RESEND_LIMIT not in text:  # the eleventh review: the rule runs both ways
            wrong.append((fn, case, "asks for a resend without Stripe's resend limits"))
        if basis == plookup.INFERRED and status != "expired" and plookup.INFERRED_STEP not in text:
            wrong.append((fn, case, "an inferred destination a payment can still reach is not named as inferred"))
        asking = [s for s in without_limit.lower().split(". ") if resend_word.search(s)]
        if "does not release" in low or "not released" in low:
            wrong.append((fn, case, "says an expiry does not release the invoice"))
        # A record that could not be read cannot show whether the session's expiry was ignored while the release was
        # not in effect: said where the session can have expired (the reviews of PR 4), and nowhere else, just
        # after the answer says an expiry releases the invoice (the second review). Stripe can expire an open session
        # during the bind as after it, so the bind and a lookup again say the same (the fourth review).
        may_have_expired = payment == "unpaid" and status != "complete"
        if (plookup.IGNORED_UNREAD in text) != (resend is None and may_have_expired):
            wrong.append((fn, case,
                          "what a resend of an ignored expiry does is said where it does not apply, or omitted"))
        if plookup.IGNORED_UNREAD in text and "releases the invoice." + plookup.IGNORED_UNREAD not in text:
            wrong.append((fn, case, "the exception to the release is not said where the release is"))
        # FF-33-R001 PR 5: that exception names the checkout release step, written out.
        if plookup.IGNORED_UNREAD in text and ("so it cannot release the invoice; release it with the checkout release "
                                               "step (FF-33-R001 PR 5, Q4 on #1670).") not in text:
            wrong.append((fn, case, "the exception to the release does not name the checkout release step"))
        if status == "open" and not resend and not released.search(low):
            wrong.append((fn, case, "an open session's answer does not say an expiry releases the invoice"))
        if status == "open" and resend == []:
            # Nothing is listed and the session may still be open: a resend is asked only once something has
            # happened to it (the eleventh review), and a lookup again names a bank transfer since returned. Whole
            # words, so "unpaid" is no such condition (the twelfth review).
            unconditioned = [s for s in asking if not re.search(r"\b(paid|settled|returned|expired)\b", s)]
            if unconditioned:
                wrong.append((fn, case, "asks an open session with nothing listed for a resend unconditionally"))
            if fn == "again" and "returned" not in low:
                wrong.append((fn, case, "an open session asked about again omits a bank transfer since returned"))
        if status == "expired":
            # Its expiry event releases the invoice (FF-33-R001 PR 4): it is asked for, within Stripe's limits and
            # the expiry's own 30 days, past which the release step releases it (FF-33-R001 PR 5); no payment comes to
            # finish it.
            if not asked or (not resend and not released.search(low)):
                wrong.append((fn, case, "an expired session is not asked for the expiry that releases it"))
            if shared.RELEASE_PAST_LIMIT not in text or "For this session's expiry event, the 30 days" not in text:
                wrong.append((fn, case, "an expired session is not told what follows past the limits"))
            if plookup.INFERRED_STEP in text or "webhooks finish" in low or "checkout settle step" in text:
                wrong.append((fn, case, "an expired session's answer promises what will not come"))
        if status == "complete" and payment == "unpaid":
            if "bank transfer" not in low or "returned" not in low:
                wrong.append((fn, case, "a bank transfer still to settle is not named as one"))
            if resend == [] and "settled or been returned" not in low:
                wrong.append((fn, case, "asks for a resend before the transfer has settled or been returned"))
        if (fn == "again" and status == "open" and resend == []  # the eleventh review
                and "expired" not in low):
            wrong.append((fn, case, "an open session asked about again is not said to have possibly expired"))
    assert not wrong, wrong


def test_a_server_without_a_stripe_key_answers_503_and_changes_nothing(monkeypatch):
    """CodeRabbit on #1714: with the switch on but no Stripe key configured, the lookup answers 503 before anything is
    looked up or written, never an unhandled error; the invoice stays held."""
    from core.stripe_client import stripe_client as real_client

    async def check(c, world):
        db = world.db
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        held = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        monkeypatch.setattr("routes.admin_billing_actions.stripe_client", real_client)
        monkeypatch.delenv("STRIPE_API_KEY", raising=False)
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 503 and "Stripe is not configured" in r.text, r.text
        assert await db.billing_actions.count_documents({}) == 0
        await _unchanged(db, row, held)
    run(check, monkeypatch)


def test_a_payment_stripe_cannot_show_changes_nothing(monkeypatch):
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        fake.pay(fake.sessions[-1])
        fake.intent_error = stripe.APIConnectionError("Read timed out")
        held = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _lookup(db, row)
        assert r.status_code == 502 and "nothing was changed" in r.json()["detail"], r.text
        await _unchanged(db, row, held)
        assert await db.billing_actions.count_documents({}) == 0 and _outcomes(sink) == []
    run(check, monkeypatch)


def test_no_session_found_keeps_the_invoice_held_and_records_the_lookup(monkeypatch):
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        fake.sessions.clear()  # Stripe made no session
        held = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["verdict"], body["bound"], body["bound_session"], body["sessions"]) == ("not_found", False, None, [])
        assert "stays held" in body["next_step"] and "release it with the checkout release step" in body["next_step"]
        await _unchanged(db, row, held)
        [entry] = await db.billing_actions.find({}, {"_id": 0}).to_list(10)
        assert (entry["verdict"], entry["session_id"], entry["command_id"]) == ("not_found", None,
                                                                               held["financial_effect"]["id"])
        assert [(a["outcome"], a["metadata"]["verdict"]) for a in _outcomes(sink)] == [("success", "not_found")]
        assert (await _checkout(c, row)).status_code == 409  # still held for the release
        again = await _lookup(db, row)
        assert again.status_code == 200 and again.json()["verdict"] == "not_found", again.text
    run(check, monkeypatch)


def test_stripe_unreadable_changes_nothing_and_a_page_cap_keeps_it_held(monkeypatch):
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        held = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        capture_audit(monkeypatch, [])
        fake.list_error = stripe.APIConnectionError("down")
        r = await _lookup(db, row)
        assert r.status_code == 502 and "nothing was changed" in r.json()["detail"], r.text
        assert await db.billing_actions.count_documents({}) == 0
        fake.list_error = None
        later = int(time.time()) + 60
        for n in range(1001):  # more sessions in the window than the lookup reads
            fake.add(amount_total=1, created=later, metadata={"provider_invoice_id": f"pinv_other_{n}"})
        r = await _lookup(db, row)
        assert r.status_code == 200 and (r.json()["verdict"], r.json()["bound"]) == ("incomplete", False), r.text
        await _unchanged(db, row, held)
    run(check, monkeypatch)


CHANGES = {  # what may land on the invoice while Stripe is read: each one is in the writes' condition
    "late_reply": {"financial_effect": None, "stripe_checkout_session_id": "cs_late_reply"},
    "claim_changed": {"financial_effect.request_id": "another-request"},
    "session_recorded": {"stripe_checkout_session_id": "cs_elsewhere"},
    "payee_changed": {"payee_connect_account_id": "acct_other"},
    "status_changed": {"status": "void"},
    "total_changed": {"total": 999.0},
    "currency_changed": {"currency": "CAD"},
    "settlement_changed": {"settlement_status": "processing"},
    "intent_recorded": {"stripe_payment_intent_id": "pi_elsewhere"},
    "charge_recorded": {"amount_charged_cents": 1},
    "refund_recorded": {"refunded_amount_cents": 1},
    "payee_kind_changed": {"payee_kind": "practice"},
    "payee_id_changed": {"payee_id": "someone_else"},
    "provider_changed": {"provider_user_id": "someone_else"},
    "returned_fee_due": {"returned_payment_fee_due_cents": 1500},
    "paid_amount_recorded": {"paid_amount": 1.0},
    "amount_paid_recorded": {"amount_paid": 1.0},
    "amount_remaining_recorded": {"amount_remaining": 1.0},
    "allocations_recorded": {"allocations": []},
}


def test_every_field_the_writes_are_conditioned_on_has_a_change_case():
    from core import provider_checkout_lookup as plookup
    changed = {key.split(".")[0] for change in CHANGES.values() for key in change}
    assert set(plookup.AS_READ_FIELDS) | {"financial_effect", "stripe_checkout_session_id"} <= changed


@pytest.mark.parametrize("found", [True, False], ids=["found", "not_found"])
@pytest.mark.parametrize("change", list(CHANGES))
def test_a_change_while_stripe_is_read_binds_nothing(monkeypatch, change, found):
    """The checkout's own late reply, or any other write to what the lookup read, lands while Stripe is read:
    the lookup finds the invoice moved and writes nothing to it."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        if not found:
            fake.sessions.clear()
        listing = fake._list
        writer = _direct_client(os.environ["PAYER_TEST_MONGO_URL"], serverSelectionTimeoutMS=1500)
        moved = {}

        def list_then_change(params=None, options=None):
            coll = writer[db.name].provider_invoices
            coll.update_one({"id": row["id"]}, {"$set": CHANGES[change]})
            moved["invoice"] = coll.find_one({"id": row["id"]}, {"_id": 0})
            return listing(params, options)
        fake.checkout.sessions.list = list_then_change
        sink = []
        capture_audit(monkeypatch, sink)
        try:
            r = await _lookup(db, row)
        finally:
            writer.close()
        assert r.status_code == 409 and "nothing was bound" in r.json()["detail"], r.text
        await _unchanged(db, row, moved["invoice"])
        [entry] = await db.billing_actions.find({}, {"_id": 0}).to_list(10)
        assert (entry["verdict"], entry["session_id"]) == ("changed_during_read", None)
        assert [(a["outcome"], a["metadata"]["verdict"]) for a in _outcomes(sink)] == [("refused",
                                                                                        "changed_during_read")]
        # The refused outcome records the hold as it is now, with the change, not as it was read (CodeRabbit round 2
        # on #1928, a follow-up for the lookups). A change to a field outside the hold leaves the hold as it was.
        [outcome] = _outcomes(sink)
        assert outcome["metadata"]["before"] == {"claim_state": "pending", "session_id": None}
        held = moved["invoice"]
        assert outcome["metadata"]["after"] == {
            "status": held["status"], "claim_state": (held.get("financial_effect") or {}).get("state"),
            "session_id": held.get("stripe_checkout_session_id"),
            "settlement_status": held.get("settlement_status")}, outcome["metadata"]
        assert HOLD_MOVED.get(change, {"claim_state": "pending", "session_id": None}).items() <= (
            outcome["metadata"]["after"].items()), outcome["metadata"]
    run(check, monkeypatch)


HOLD_MOVED = {  # the changes that move the hold itself, as the refused outcome records it
    "late_reply": {"claim_state": None, "session_id": "cs_late_reply"},
    "session_recorded": {"session_id": "cs_elsewhere"},
    "status_changed": {"status": "void"},
    "settlement_changed": {"settlement_status": "processing"},
}


def test_a_refused_lookup_whose_invoice_cannot_be_read_again_records_its_hold_not_read(monkeypatch):
    """The refused outcome reads the invoice again for its hold; when it cannot, each field is recorded `not_read`, and
    the refusal and its words stand (CodeRabbit round 2 on #1928, a follow-up for the lookups). The read fails here
    once the lookup's record has been refused."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        fake.sessions.clear()
        listing = fake._list
        writer = _direct_client(os.environ["PAYER_TEST_MONGO_URL"], serverSelectionTimeoutMS=1500)

        def list_then_change(params=None, options=None):
            writer[db.name].provider_invoices.update_one({"id": row["id"]}, {"$set": CHANGES["total_changed"]})
            return listing(params, options)
        fake.checkout.sessions.list = list_then_change
        from motor.motor_asyncio import AsyncIOMotorCollection

        from core import provider_checkout_lookup as plookup
        record, refused = plookup.record_unbound, []

        async def noting(*args, **kwargs):
            written = await record(*args, **kwargs)
            refused.append(written is None)
            return written
        monkeypatch.setattr(plookup, "record_unbound", noting)
        find_one = AsyncIOMotorCollection.find_one

        def unreadable(self, *args, **kwargs):
            if refused and refused[-1] and self.database.name == db.name and self.name == "provider_invoices":
                raise pymongo.errors.AutoReconnect("the invoice could not be read")
            return find_one(self, *args, **kwargs)
        monkeypatch.setattr(AsyncIOMotorCollection, "find_one", unreadable)
        sink = []
        capture_audit(monkeypatch, sink)
        try:
            r = await _lookup(db, row)
        finally:
            writer.close()
        assert refused == [True], refused
        assert r.status_code == 409 and r.json()["detail"] == (
            "This invoice changed while Stripe was being read; nothing was bound. Open it again to see the latest."), r.text
        [entry] = await db.billing_actions.find({}, {"_id": 0}).to_list(10)
        assert (entry["verdict"], entry["session_id"]) == ("changed_during_read", None)
        [outcome] = _outcomes(sink)
        assert (outcome["outcome"], outcome["metadata"]["verdict"]) == ("refused", "changed_during_read")
        assert outcome["metadata"]["after"] == dict.fromkeys(
            ("status", "claim_state", "session_id", "settlement_status"), "not_read"), outcome["metadata"]
    run(check, monkeypatch)


def test_the_checkouts_late_reply_after_a_bind_is_refused_and_changes_nothing(monkeypatch):
    """The checkout request that lost its reply completes its claim late, after the lookup bound it: the claim is
    no longer the one it holds, so its write matches nothing."""
    from fastapi import HTTPException
    from core import financial_effect_claims as effects

    async def check(c, world):
        db = world.db
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        held = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        bound = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        with pytest.raises(HTTPException) as late:
            await effects.complete(db.provider_invoices, held, held["financial_effect"],
                                   {"stripe_checkout_session_id": "cs_other"}, provider_id="cs_other")
        assert late.value.status_code == 409
        await _unchanged(db, row, bound)
    run(check, monkeypatch)


def test_a_payer_is_recorded_as_the_checkout_records_it(monkeypatch):
    """With payer designation on, the checkout records who opened the payment (FF-27-R010), so a returned
    transfer reaches them; a bind records the same, from the session's metadata and the claim."""
    async def check(c, world):
        monkeypatch.setenv("PROVIDER_FEATURES", "payer_designation")
        db, fake = world.db, world.fake
        fake.lose_reply = False
        reference = await _issue(c, world)
        assert (await _checkout(c, reference)).status_code == 200
        expected = (await db.provider_invoices.find_one({"id": reference["id"]}))["checkout_payer"]
        assert expected["kind"] and expected["by"] == "owner"
        fake.lose_reply = True
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        assert (await db.provider_invoices.find_one({"id": row["id"]}))["checkout_payer"] == expected
    run(check, monkeypatch)


def test_an_open_session_past_its_expiry_time_says_so(monkeypatch):
    async def check(c, world):
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        world.fake.sessions[-1]["expires_at"] = int(time.time()) - 60
        capture_audit(monkeypatch, [])
        r = await _lookup(world.db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        assert "its expiry time has passed" in r.json()["next_step"]
        assert "Stripe expires it unpaid at" not in r.json()["next_step"]
    run(check, monkeypatch)


def test_an_expired_session_stripe_gives_no_expiry_time_for_changes_nothing(monkeypatch):
    async def check(c, world):
        db = world.db
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        world.fake.sessions[-1].update(status="expired", expires_at=None)
        held = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _lookup(db, row)
        assert r.status_code == 502 and "did not give its expiry time" in r.json()["detail"], r.text
        await _unchanged(db, row, held)
        assert await db.billing_actions.count_documents({}) == 0 and _outcomes(sink) == []
    run(check, monkeypatch)


async def _expired_days_ago(db, row, session, *, days):
    """Make the held attempt and its session as old as a session Stripe expired `days` days ago, a day after
    it made it."""
    started = await _age(db, row, minutes=(days + 1) * 24 * 60)
    created = int(started.timestamp()) + 2
    session.update(created=created, expires_at=created + 86400, status="expired")


@pytest.mark.parametrize("days, verdict", [(29, "bound"), (31, "expired_past_resend")], ids=["29_days", "31_days"])
def test_a_session_stripe_expired_more_than_30_days_ago_is_left_held(monkeypatch, days, verdict):
    from core import invoice_checkout_lookup as shared_lookup, provider_checkout_lookup as plookup_mod

    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        session = fake.sessions[-1]
        await _expired_days_ago(db, row, session, days=days)
        held = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["verdict"] == verdict, body
        if verdict == "bound":
            ends = datetime.fromtimestamp(session["expires_at"], tz=timezone.utc) + timedelta(days=30)
            # FF-33-R001 PR 4: its expiry event releases the provider invoice, as the barn's does, so it is asked for
            # within Stripe's limits and the expiry's own 30 days, past which the release step acts. The record holds
            # no expiry ignored before the release was in effect, so none is spoken of (the reviews of PR 4).
            # The 30-day rule still decides what is bound (31 days: expired_past_resend).
            step = body["next_step"]
            assert ("Stripe reports it expired, so its expiry event releases the invoice. No unapplied delivery of its "
                    "events is on record here; if the invoice still shows this attempt held, resend that event from "
                    "Stripe.") in step, step
            assert ends.strftime("%d %b %Y %H:%M UTC") in step, step
            assert shared_lookup.RESEND_LIMIT + shared_lookup.RELEASE_PAST_LIMIT in step, step
            assert plookup_mod.IGNORED_UNREAD not in step and plookup_mod.IGNORED_EXPIRY not in step, step
            assert plookup_mod.INFERRED_STEP not in step  # no payment webhook will confirm anything
            stored = await db.provider_invoices.find_one({"id": row["id"]})
            assert stored["stripe_checkout_session_id"] == session["id"] and stored["financial_effect"] is None
            # A lookup again, as after a lost answer, is answered the same way from the lookup's row.
            again = await _lookup(db, row)
            assert again.status_code == 409, again.text
            step = again.json()["detail"]["next_step"]
            assert ends.strftime("%d %b %Y %H:%M UTC") in step and shared_lookup.RESEND_LIMIT in step, step
            assert ("so its expiry event releases the invoice. If the invoice still shows this attempt held"
                    in step), step
            assert plookup_mod.INFERRED_STEP not in step and plookup_mod.IGNORED_UNREAD not in step, step
            assert plookup_mod.IGNORED_EXPIRY not in step, step
            return
        assert body["bound"] is False and "needs the release" in body["next_step"]
        await _unchanged(db, row, held)
    run(check, monkeypatch)


def test_a_lookup_again_after_a_bind_answers_from_its_row(monkeypatch):
    """A bind's answer can be lost. A lookup again finds the claim completed by that lookup and answers from its
    row, with the deliveries to resend; Stripe is not read again and nothing is written."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row, before_metadata=True)  # made before the checkout named its destination: the rule it tests is for such sessions
        capture_audit(monkeypatch, [])
        first = await _lookup(db, row)
        assert first.status_code == 200 and first.json()["verdict"] == "bound", first.text
        stored = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        session = fake.sessions[-1]
        await db.provider_billing_events.insert_one({"id": "evt_failed", "type": "checkout.session.completed",
                                                     "object_id": session["id"], "processing_status": "failed",
                                                     "received_at": "2026-01-01T00:00:00+00:00"})
        again = await _lookup(db, row)
        assert again.status_code == 409, again.text
        detail = again.json()["detail"]
        assert detail["code"] == "already_bound_by_lookup" and detail["action"] == first.json()["action"]
        assert [e["id"] for e in detail["events_to_resend"]] == ["evt_failed"]  # read from the provider ledger
        await db.provider_billing_events.delete_many({})
        again = await _lookup(db, row)
        detail = again.json()["detail"]
        assert detail["events_to_resend"] == []
        # Its own webhooks finish it either way: a payment, or an expiry, which releases a provider invoice (FF-33-R001
        # PR 4). An open session may since have been paid or have expired (the tenth review): a resend only if one of
        # those has happened.
        assert ("may since have been paid or have expired; its own webhooks finish the attempt either way, as an "
                "expiry releases the invoice. If it was paid or has expired") in detail["next_step"]
        assert "does not release" not in detail["next_step"]
        # And past the limits, what an expiry or a return leaves beside the settle step (the barn's words).
        assert detail["next_step"].endswith(
            IF_PAID_Q33 + " If it expired instead, and that event can no longer be resent, release the invoice with the "
            "checkout release step (FF-33-R001 PR 5, Q4 on #1670); if it was returned instead, and that event can no "
            "longer be resent, the invoice stays held."), detail["next_step"]
        # CodeRabbit on #1714 (51d08267): the row keeps the status the session had when it was bound.
        assert "unpaid when it was bound, so it may since have been paid" in detail["next_step"]
        assert "once the session is paid" not in detail["next_step"]
        # Not paid at the bind: no paid session's Q33 sentence, but what follows if it has been paid since
        # (CodeRabbit on #1714).
        assert PAID_Q33 not in detail["next_step"] and IF_PAID_Q33 in detail["next_step"]
        assert "inferred from stored data" in detail["next_step"]  # an inferred bind is answered as one again
        assert len(fake.list_calls) == 1 and await db.billing_actions.count_documents({}) == 1
        await _unchanged(db, row, stored)
    run(check, monkeypatch)


def test_a_lookup_again_after_binding_a_paid_session_names_the_settle_step(monkeypatch):
    """Q33 on #1670: an answer about a paid session says that, if its payment event can no longer be resent, the
    checkout settle step settles the invoice from Stripe's record. The answer to a lookup again (the first answer
    may have been lost) says it too, and does not speak of the session as one still to be paid."""
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        fake.pay(fake.sessions[-1])
        capture_audit(monkeypatch, [])
        first = await _lookup(db, row)
        assert first.status_code == 200 and first.json()["verdict"] == "bound", first.text
        assert PAID_Q33 in first.json()["next_step"]
        again = await _lookup(db, row)
        assert again.status_code == 409, again.text
        detail = again.json()["detail"]
        assert detail["action"]["session_payment_status"] == "paid" and detail["events_to_resend"] == []
        assert PAID_Q33 in detail["next_step"]
        assert "once the session is paid" not in detail["next_step"]
        assert "was paid when it was bound" in detail["next_step"]
        # Answered as the bind was: a complete session gets no expiry note, and Stripe's record no inference note.
        assert "expir" not in detail["next_step"]
        assert "inferred from stored data" not in detail["next_step"]
    run(check, monkeypatch)


def test_an_event_answered_before_the_bind_is_named_and_applies_when_resent(monkeypatch):
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        session = fake.sessions[-1]
        fake.pay(session)
        done = _event("evt_early", "checkout.session.completed", session, row, payment_status="paid",
                      payment_intent=session["payment_intent"])
        assert (await c.post(WEBHOOK, json=done)).status_code == 200
        assert (await db.provider_billing_events.find_one({"id": "evt_early"}))["processing_status"] == "failed"
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        assert [e["id"] for e in r.json()["events_to_resend"]] == ["evt_early"]
        assert "evt_early" in r.json()["next_step"] and "`stripe events resend` for 30" in r.json()["next_step"]
        assert (await c.post(WEBHOOK, json=done)).status_code == 200  # Stripe resends it
        assert (await db.provider_invoices.find_one({"id": row["id"]}))["status"] == "paid"
    run(check, monkeypatch)


def _failing(monkeypatch, db, collection_name, method):
    """Make the first `method` call on `collection_name` raise, as a database that stops mid-write."""
    cls = type(db[collection_name])
    original = getattr(cls, method)
    state = {"failed": False}

    def failing(coll, *args, **kwargs):
        if coll.name == collection_name and not state["failed"]:
            state["failed"] = True
            raise RuntimeError(f"{collection_name} unavailable")
        return original(coll, *args, **kwargs)
    monkeypatch.setattr(cls, method, failing)
    return lambda: monkeypatch.setattr(cls, method, original)


def _failing_commit(monkeypatch):
    """Make the next transaction's commit fail after its writes, as a primary that steps down first."""
    from motor.motor_asyncio import AsyncIOMotorClientSession
    original = AsyncIOMotorClientSession.commit_transaction
    state = {"failed": False}

    async def failing(session, *args, **kwargs):
        if not state["failed"]:
            state["failed"] = True
            raise pymongo.errors.OperationFailure("commit failed")
        return await original(session, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorClientSession, "commit_transaction", failing)
    return lambda: monkeypatch.setattr(AsyncIOMotorClientSession, "commit_transaction", original)


def _fail(monkeypatch, db, collection_name, method):
    return _failing_commit(monkeypatch) if collection_name == "commit" else _failing(monkeypatch, db, collection_name, method)


FAILURES = [("provider_invoices", "update_one"), ("billing_actions", "insert_one"), ("commit", None)]


@pytest.mark.parametrize("collection_name, method", FAILURES)
def test_a_failure_inside_the_bind_writes_nothing_and_the_next_lookup_binds(monkeypatch, collection_name, method):
    async def check(c, world):
        db = world.db
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        held = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        sink = []
        capture_audit(monkeypatch, sink)
        restore = _fail(monkeypatch, db, collection_name, method)
        r = await _lookup(db, row)
        restore()
        assert r.status_code == 500 and "nothing is recorded unless all of its writes were" in r.json()["detail"], r.text
        await _unchanged(db, row, held)
        assert await db.billing_actions.count_documents({}) == 0
        assert [a["outcome"] for a in _outcomes(sink)] == ["uncertain"]
        again = await _lookup(db, row)
        assert again.status_code == 200 and again.json()["verdict"] == "bound", again.text
    run(check, monkeypatch)


def test_a_bind_whose_commit_is_not_acknowledged_is_answered_from_its_row_next_time(monkeypatch):
    """The bind's transaction commits, but its acknowledgement is lost, so the lookup answers 500 and says to run it
    again (CodeRabbit on #1714). The next lookup finds the claim completed by that bind and answers from its row:
    Stripe is not listed again, and no second row or completion is written."""
    from core import provider_checkout_lookup as plookup

    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        capture_audit(monkeypatch, [])
        commit = plookup.bind_and_record

        async def committed_then_lost(*args, **kwargs):
            await commit(*args, **kwargs)
            raise pymongo.errors.AutoReconnect("connection closed")
        monkeypatch.setattr(plookup, "bind_and_record", committed_then_lost)
        first = await _lookup(db, row)
        monkeypatch.setattr(plookup, "bind_and_record", commit)
        assert first.status_code == 500 and "Run the lookup again" in first.json()["detail"], first.text
        stored = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        assert stored["financial_effect"] is None and len(stored["financial_effects"]) == 1
        again = await _lookup(db, row)
        assert again.status_code == 409, again.text
        detail = again.json()["detail"]
        assert detail["code"] == "already_bound_by_lookup" and detail["action"]["session_id"] == fake.sessions[-1]["id"]
        assert len(fake.list_calls) == 1 and await db.billing_actions.count_documents({}) == 1
        await _unchanged(db, row, stored)
    run(check, monkeypatch)


@pytest.mark.parametrize("collection_name, method", FAILURES)
def test_a_failure_recording_an_answer_that_binds_nothing_writes_nothing(monkeypatch, collection_name, method):
    async def check(c, world):
        db, fake = world.db, world.fake
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        fake.sessions.clear()
        held = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        sink = []
        capture_audit(monkeypatch, sink)
        restore = _fail(monkeypatch, db, collection_name, method)
        r = await _lookup(db, row)
        restore()
        assert r.status_code == 500 and "the invoice was not changed" in r.json()["detail"], r.text
        await _unchanged(db, row, held)
        assert await db.billing_actions.count_documents({}) == 0
        assert [a["outcome"] for a in _outcomes(sink)] == ["uncertain"]
    run(check, monkeypatch)


@pytest.mark.parametrize("change, hold", [({"currency": "CAD"}, "currency"),
                                          ({"status": "void"}, "The invoice has no payable balance (status void).")],
                         ids=["currency", "void"])
def test_an_invoice_not_payable_today_names_its_hold(monkeypatch, change, hold):
    async def check(c, world):
        db = world.db
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        await db.provider_invoices.update_one({"id": row["id"]}, {"$set": change})
        held = await db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        assert (r.json()["verdict"], r.json()["bound"]) == ("quote_changed", False)
        assert r.json()["next_step"].startswith("The invoice has no payment quote today: ")
        assert hold in r.json()["next_step"]
        await _unchanged(db, row, held)
    run(check, monkeypatch)


def test_two_lookups_at_once_bind_once(monkeypatch):
    async def check(c, world):
        db = world.db
        row = await _issue(c, world)
        await _lose_reply(c, world, row)
        sink = []
        capture_audit(monkeypatch, sink)
        gate = threading.Barrier(2)
        listing = world.fake._list

        def list_together(params=None, options=None):
            gate.wait(timeout=10)
            return listing(params, options)
        world.fake.checkout.sessions.list = list_together
        first, second = await asyncio.gather(_lookup(db, row), _lookup(db, row))
        answers = sorted([first.status_code, second.status_code])
        assert answers == [200, 409], (first.text, second.text)
        assert sorted(e["verdict"] for e in await db.billing_actions.find({}).to_list(10)) == ["bound",
                                                                                                "changed_during_read"]
        stored = await db.provider_invoices.find_one({"id": row["id"]})
        [proof] = stored["financial_effects"]
        assert proof["state"] == "completed"
        # The refused lookup records the hold as the other lookup's bind left it: no claim, the bound session.
        bound = await db.billing_actions.find_one({"verdict": "bound"})
        [refused] = [a for a in _outcomes(sink) if a["outcome"] == "refused"]
        assert refused["metadata"]["after"] == {
            "status": stored["status"], "claim_state": None, "session_id": bound["session_id"],
            "settlement_status": stored.get("settlement_status")}, refused["metadata"]
        assert stored["stripe_checkout_session_id"] == bound["session_id"]
    run(check, monkeypatch)

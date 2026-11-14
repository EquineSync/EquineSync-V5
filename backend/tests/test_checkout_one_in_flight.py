"""One subscription Checkout in flight for an account, and for a person (core/checkout_in_flight.py).

Lead, 13 Nov 2026. Between paying at Checkout and ``checkout.session.completed`` being processed, the account still
read as never subscribed, and a second press opened a second Checkout with a second trial: two subscriptions on one
customer, both charging, and the app showing one.

Real routers and MongoDB. Every request is the one the Billing page sends (the pay button and the plan grid post the
same body). Only the Stripe client is a stand-in: its Checkout sessions have a status the tests move, as Stripe's do.
"""
from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import motor.motor_asyncio
import pytest
from fastapi import FastAPI

from core import billing_workspace, checkout_in_flight
from routes import subscriptions as S
from routes import subscriptions_webhook_handlers as H

ORIGIN = {"origin_url": "http://localhost:3000"}
FACILITY = "barn_one_checkout"


class _Stripe:
    """Checkout sessions with a status, as Stripe keeps them: open until paid or expired."""

    def __init__(self):
        self.sessions, self.made, self.unreadable, self.fail_expire = {}, [], False, False
        self.complete_on_expire = False
        outer = self

        class _Customers:
            def create(self, params=None, **_):
                return {"id": f"cus_{uuid.uuid4().hex[:10]}"}

        class _CheckoutSessions:
            def create(self, params=None, **_):
                session_id = f"cs_{uuid.uuid4().hex[:8]}"
                outer.sessions[session_id] = {"id": session_id, "status": "open", "subscription": None,
                                              "url": f"https://stripe.test/{session_id}", "params": params}
                outer.made.append(session_id)
                return dict(outer.sessions[session_id])

            def retrieve(self, session_id, **_):
                if outer.unreadable:
                    raise ConnectionError("Stripe unreachable")
                return dict(outer.sessions[session_id])

            def expire(self, session_id, **_):
                if outer.complete_on_expire:        # the person paid in the instant before the expire arrived
                    outer.sessions[session_id].update(status="complete", subscription=f"sub_{session_id}")
                    raise ValueError("Only Checkout Sessions with a status of open can be expired.")
                if outer.fail_expire:
                    raise ConnectionError("Stripe unreachable")
                outer.sessions[session_id]["status"] = "expired"
                return dict(outer.sessions[session_id])

        class _NS:
            pass
        self.v1 = _NS()
        self.v1.customers = _Customers()
        self.v1.checkout = _NS()
        self.v1.checkout.sessions = _CheckoutSessions()

    def open_ones(self):
        return [sid for sid, session in self.sessions.items() if session["status"] == "open"]

    def pay(self, session_id):
        """The person pays: Stripe completes the session and creates its subscription."""
        self.sessions[session_id].update(status="complete", subscription=f"sub_{session_id}")
        return f"sub_{session_id}"


def _solo(uid, role, **extra):
    person = {"id": uid, "role": role, "minor_status": "adult", "email": f"{uid}@example.test", **extra}
    person["barn_id"] = billing_workspace.personal_workspace_id(person)
    return person


TRAINER = _solo("u_one_trainer", "trainer")
PROVIDER = _solo("u_one_provider", "service_provider", via_invite_id="inv_1")       # invited: no trial
OWNER = _solo("u_one_owner", "barn_owner")                                           # buys a barn plan before the barn exists
MANAGER_A = {"id": "u_one_mgr_a", "role": "barn_manager", "barn_id": FACILITY, "minor_status": "adult", "email": "a@example.test"}
MANAGER_B = {"id": "u_one_mgr_b", "role": "barn_owner", "barn_id": FACILITY, "minor_status": "adult", "email": "b@example.test"}


class _World:
    def __init__(self, client, db, stripe):
        self.c, self.db, self.stripe, self.actor = client, db, stripe, None

    async def press(self, person, tier="trainer_no_lesson", cycle="monthly"):
        """POST /subscriptions/checkout as the page sends it. Returns the response."""
        self.actor = person
        return await self.c.post("/api/subscriptions/checkout", json={"plan_tier_code": tier, "billing_cycle": cycle, **ORIGIN})

    async def webhook(self, session_id):
        """checkout.session.completed for a paid session, to the real webhook writer."""
        session = self.stripe.sessions[session_id]
        metadata = session["params"]["metadata"]
        status, _ = await H.process_event(self.db, {
            "id": f"evt_{uuid.uuid4().hex[:10]}", "type": "checkout.session.completed",
            "data": {"object": {"id": session_id, "mode": "subscription", "subscription": session["subscription"],
                                "customer": session["params"]["customer"], "metadata": metadata}}})
        assert status == 200
        return session["subscription"]

    async def memory(self, collection, key):
        return (await self.db[collection].find_one({"id": key}) or {}).get(checkout_in_flight.FIELD)


def _scenario(check, monkeypatch):
    stripe = _Stripe()
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_one_checkout")
    monkeypatch.setenv("APP_BASE_URL", "http://localhost:3000")
    monkeypatch.setattr(S, "stripe_client", lambda *_a, **_k: stripe)
    monkeypatch.setattr(H, "_retrieve_stripe_subscription", lambda sid: {
        "id": sid, "status": "trialing", "items": {"data": [{}]},
        "metadata": stripe.sessions[sid[len("sub_"):]]["params"]["metadata"]})

    async def run():
        mongo = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = mongo[f"{os.environ.get('DB_NAME', 'equinesync_test')}_onecheckout_{uuid.uuid4().hex[:8]}"]
        await db.users.insert_many([dict(p) for p in (TRAINER, PROVIDER, OWNER, MANAGER_A, MANAGER_B)])
        await db.barns.insert_one({"id": FACILITY, "name": "Facility"})
        await db.plans.insert_many([{**tier, "active": True, "stripe_price_id_monthly": f"price_{tier['tier_code']}",
                                     "stripe_price_id_annual": f"price_{tier['tier_code']}_annual"}
                                    for tier in S.PLAN_CATALOG if tier["tier_code"] in S.SUBSCRIBABLE_TIERS])
        world = _World(None, db, stripe)

        async def current():
            return await db.users.find_one({"id": world.actor["id"]}, {"_id": 0})
        app = FastAPI()
        app.include_router(S.build_router(db=db, get_current_user=current), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                world.c = client
                await check(world)
        finally:
            await mongo.drop_database(db.name)
            mongo.close()
    asyncio.run(run())


def test_a_second_press_while_the_first_checkout_is_open_gets_the_same_checkout(monkeypatch):
    async def check(w):
        first = await w.press(TRAINER)
        again = await w.press(TRAINER)
        assert first.status_code == again.status_code == 200
        assert again.json() == first.json()                       # the same URL, session and trial
        assert len(w.stripe.made) == 1
        assert first.json()["trial_days"] == S.TRIAL_DAYS
        # Remembered on the account and on the person, with nothing of Stripe's but the session id.
        account, person = await w.memory("barns", TRAINER["barn_id"]), await w.memory("users", TRAINER["id"])
        assert account == person and account["session_id"] == first.json()["session_id"]
        assert account["terms"] == {"price_id": "price_trainer_no_lesson", "trial_days": S.TRIAL_DAYS, "tax_at_checkout": False}
    _scenario(check, monkeypatch)


@pytest.mark.parametrize("who, tier", [(TRAINER, "trainer_no_lesson"), (PROVIDER, "service_provider_premium")],
                         ids=["a trainer with a trial", "an invited provider, charged today"])
def test_after_paying_and_before_the_webhook_a_second_press_sells_nothing(monkeypatch, who, tier):
    """The fault. The account still reads as never subscribed, so the second Checkout carried a second trial; an
    invited provider, who has none, was charged twice the same day."""
    async def check(w):
        first = await w.press(who, tier)
        w.stripe.pay(first.json()["session_id"])
        again = await w.press(who, tier)
        assert again.status_code == 409 and again.json()["detail"] == checkout_in_flight.CONFIRMING
        assert len(w.stripe.made) == 1 and w.stripe.open_ones() == []
        assert await w.db.subscriptions.count_documents({}) == 0
        # The webhook lands: the memory is cleared where it was written, and the page's next read shows the plan.
        await w.webhook(first.json()["session_id"])
        assert await w.memory("barns", who["barn_id"]) is None and await w.memory("users", who["id"]) is None
        w.actor = who
        assert (await w.c.get("/api/subscriptions/me")).json()["subscription"]["plan_tier_code"] == tier
    _scenario(check, monkeypatch)


def test_a_paid_checkout_whose_webhook_was_processed_no_longer_holds_the_account(monkeypatch):
    """The route clears the memory itself when it finds the session complete with its subscription stored, so a
    clear the webhook lost cannot strand anyone. The request then goes on exactly as it did before this guard."""
    async def check(w):
        first = await w.press(TRAINER)
        plan_id = w.stripe.pay(first.json()["session_id"])
        await w.webhook(first.json()["session_id"])
        # As if the webhook's own clear had been lost.
        lost = {"session_id": first.json()["session_id"], "account_id": TRAINER["barn_id"], "user_id": TRAINER["id"]}
        await w.db.users.update_one({"id": TRAINER["id"]}, {"$set": {checkout_in_flight.FIELD: lost}})
        assert await w.db.subscriptions.count_documents({"stripe_subscription_id": plan_id}) == 1
        again = await w.press(TRAINER, cycle="annual")
        assert again.status_code == 200 and again.json()["session_id"] != first.json()["session_id"]
        assert again.json()["trial_days"] is None                   # a plan exists now: no second trial, as before
        assert (await w.memory("users", TRAINER["id"]))["session_id"] == again.json()["session_id"]
    _scenario(check, monkeypatch)


def test_an_expired_checkout_is_replaced(monkeypatch):
    async def check(w):
        first = await w.press(TRAINER)
        w.stripe.sessions[first.json()["session_id"]]["status"] = "expired"
        again = await w.press(TRAINER)
        assert again.status_code == 200 and again.json()["session_id"] != first.json()["session_id"]
        assert w.stripe.open_ones() == [again.json()["session_id"]]
        assert (await w.memory("barns", TRAINER["barn_id"]))["session_id"] == again.json()["session_id"]
    _scenario(check, monkeypatch)


def test_choosing_another_cycle_expires_the_open_checkout_and_opens_one(monkeypatch):
    async def check(w):
        first = await w.press(TRAINER, cycle="monthly")
        other = await w.press(TRAINER, cycle="annual")
        assert other.status_code == 200 and other.json()["session_id"] != first.json()["session_id"]
        assert w.stripe.sessions[first.json()["session_id"]]["status"] == "expired"
        assert w.stripe.open_ones() == [other.json()["session_id"]]         # never two open
    _scenario(check, monkeypatch)


def test_an_open_checkout_is_handed_back_only_while_it_carries_todays_terms(monkeypatch):
    """Lead, 13 Nov 2026. The page says what today's Checkout does. A session made earlier carries the trial, price
    and tax decided then; when any of them would differ now, it is expired and a new one made."""
    async def check(w):
        first = await w.press(TRAINER)
        assert first.json()["trial_days"] == S.TRIAL_DAYS
        # The terms change between two presses: a subscription row now exists on the account, so no trial is due.
        await w.db.subscriptions.insert_one({"id": "sub_earlier", "barn_id": TRAINER["barn_id"], "status": "canceled",
                                             "stripe_subscription_id": "sub_earlier", "owner_user_id": TRAINER["id"]})
        again = await w.press(TRAINER)
        assert again.status_code == 200 and again.json()["session_id"] != first.json()["session_id"]
        assert again.json()["trial_days"] is None
        assert w.stripe.sessions[first.json()["session_id"]]["status"] == "expired"
        sent = w.stripe.sessions[again.json()["session_id"]]["params"]["subscription_data"]
        assert "trial_period_days" not in sent
        # Tax is a term too.
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("STRIPE_API_KEY", "sk_live_never_called")
            patch.setenv("STRIPE_LIVE_CHECKOUT_ENABLED", "true")
            patch.setenv("STRIPE_LIVE_AUTOMATIC_TAX_ENABLED", "true")
            taxed = await w.press(TRAINER)
        assert taxed.status_code == 200 and taxed.json()["session_id"] != again.json()["session_id"]
        assert w.stripe.open_ones() == [taxed.json()["session_id"]]
    _scenario(check, monkeypatch)


def test_when_stripe_cannot_be_read_nothing_is_created(monkeypatch):
    async def check(w):
        first = await w.press(TRAINER)
        w.stripe.unreadable = True
        refused = await w.press(TRAINER)
        assert refused.status_code == 503 and refused.json()["detail"] == checkout_in_flight.UNREADABLE
        assert len(w.stripe.made) == 1
        assert (await w.memory("users", TRAINER["id"]))["session_id"] == first.json()["session_id"]     # still remembered
        # With nothing remembered there is nothing to read, and a first press is not held up by this guard.
        w.stripe.unreadable = False
        assert (await w.press(PROVIDER, "service_provider_premium")).status_code == 200
    _scenario(check, monkeypatch)


def test_an_open_checkout_that_cannot_be_expired_refuses_and_is_confirmed_on_the_next_press(monkeypatch):
    """Lead, 13 Nov 2026. The expire can fail because the person paid in that instant. It is a 503 now, and the next
    press reads the session as complete and says the payment is being confirmed. Two sessions are never left open."""
    async def check(w):
        first = await w.press(TRAINER, cycle="monthly")
        w.stripe.complete_on_expire = True
        refused = await w.press(TRAINER, cycle="annual")
        assert refused.status_code == 503 and len(w.stripe.made) == 1
        w.stripe.complete_on_expire = False
        confirming = await w.press(TRAINER, cycle="annual")
        assert confirming.status_code == 409 and confirming.json()["detail"] == checkout_in_flight.CONFIRMING
        assert len(w.stripe.made) == 1 and first.json()["session_id"] in w.stripe.sessions
        # A plain failure to expire is a 503 too, and the open session stays the one remembered.
        other = await w.press(PROVIDER, "service_provider_premium")
        w.stripe.fail_expire = True
        assert (await w.press(PROVIDER, "service_provider_premium", cycle="annual")).status_code == 503
        assert (await w.memory("users", PROVIDER["id"]))["session_id"] == other.json()["session_id"]
    _scenario(check, monkeypatch)


def test_a_barn_owner_who_paid_and_then_created_their_barn_is_not_sold_a_second_plan(monkeypatch):
    """Lead, 13 Nov 2026: the person as well as the account. A barn owner pays in their private workspace, creates
    the barn before the webhook lands, and opens Billing as the new barn's manager. That request resolves the NEW
    barn, which remembers nothing; the person's own row is what answers it."""
    async def check(w):
        first = await w.press(OWNER, "starter_barn")
        assert first.status_code == 200
        w.stripe.pay(first.json()["session_id"])
        # They create their barn (what core.barn_joining.create_own_barn leaves on their row).
        await w.db.barns.insert_one({"id": "barn_new", "name": "Oak Hill", "created_by": OWNER["id"], "source": "self_serve_signup"})
        await w.db.users.update_one({"id": OWNER["id"]}, {"$set": {"barn_id": "barn_new", "role": "barn_manager", "workspace": "barn"}})
        assert await w.memory("barns", "barn_new") is None
        again = await w.press(OWNER, "starter_barn")
        assert again.status_code == 409 and again.json()["detail"] == checkout_in_flight.CONFIRMING
        assert len(w.stripe.made) == 1
        # Had they NOT paid, that open session was an offer to their old workspace, not to the new barn: it is not
        # handed back there. It is expired and a new one is made for the barn.
        w.stripe.sessions[first.json()["session_id"]].update(status="open", subscription=None)
        moved = await w.press(OWNER, "starter_barn")
        assert moved.status_code == 200 and moved.json()["session_id"] != first.json()["session_id"]
        assert w.stripe.open_ones() == [moved.json()["session_id"]]
        assert (await w.memory("barns", "barn_new"))["session_id"] == moved.json()["session_id"]
    _scenario(check, monkeypatch)


def test_two_managers_of_one_barn_pressing_at_once_open_one_checkout(monkeypatch):
    """The memory is written only where nothing is remembered. Of two requests that both found nothing in flight,
    one loses: its session is expired and it answers with the winner's, which is never expired from there."""
    async def check(w):
        real, state = checkout_in_flight.remember, {}

        async def the_other_manager_gets_there_first(db, **kwargs):
            if not state:
                state["first"] = True
                state["winner"] = await w.press(MANAGER_B, "starter_barn")       # the other request, start to finish
                w.actor = MANAGER_A
            return await real(db, **kwargs)
        monkeypatch.setattr(checkout_in_flight, "remember", the_other_manager_gets_there_first)
        loser = await w.press(MANAGER_A, "starter_barn")
        winner = state["winner"]
        assert winner.status_code == 200 and loser.status_code == 200
        assert loser.json()["session_id"] == winner.json()["session_id"] and loser.json()["url"] == winner.json()["url"]
        assert w.stripe.open_ones() == [winner.json()["session_id"]] and len(w.stripe.made) == 2
        assert (await w.memory("barns", FACILITY))["session_id"] == winner.json()["session_id"]
        assert await w.memory("users", MANAGER_A["id"]) is None                # the loser remembers nothing of its own
    _scenario(check, monkeypatch)


def test_the_loser_of_that_race_never_expires_the_winners_checkout_when_it_wanted_another_plan(monkeypatch):
    async def check(w):
        real, state = checkout_in_flight.remember, {}

        async def the_other_manager_gets_there_first(db, **kwargs):
            if not state:
                state["first"] = True
                state["winner"] = await w.press(MANAGER_B, "starter_barn", cycle="annual")
                w.actor = MANAGER_A
            return await real(db, **kwargs)
        monkeypatch.setattr(checkout_in_flight, "remember", the_other_manager_gets_there_first)
        loser = await w.press(MANAGER_A, "starter_barn", cycle="monthly")
        assert loser.status_code == 409 and loser.json()["detail"] == checkout_in_flight.ANOTHER_OPEN
        assert w.stripe.open_ones() == [state["winner"].json()["session_id"]]      # someone may be paying on it
    _scenario(check, monkeypatch)


def test_a_person_who_paid_and_is_still_not_confirmed_is_sent_to_support_and_support_is_told(monkeypatch, caplog):
    """Lead, 13 Nov 2026. A completed session with no subscription stored after ten minutes is a customer who has
    paid and cannot get in. The words change to send them to support, with the address. The admin alert that lists
    them is tested through its route, below."""
    async def check(w):
        first = await w.press(TRAINER)
        w.stripe.pay(first.json()["session_id"])
        assert (await w.press(TRAINER)).json()["detail"] == checkout_in_flight.CONFIRMING
        seen = (await w.memory("users", TRAINER["id"]))["complete_seen_at"]
        assert seen and (await w.memory("barns", TRAINER["barn_id"]))["complete_seen_at"] == seen
        assert (await w.press(TRAINER)).json()["detail"] == checkout_in_flight.CONFIRMING      # still inside ten minutes
        assert (await w.memory("users", TRAINER["id"]))["complete_seen_at"] == seen                # stamped once
        long_ago = (datetime.now(timezone.utc) - checkout_in_flight.STUCK_AFTER - timedelta(seconds=1)).isoformat()
        for collection in (w.db.users, w.db.barns):
            await collection.update_many({f"{checkout_in_flight.FIELD}.session_id": first.json()["session_id"]},
                                         {"$set": {f"{checkout_in_flight.FIELD}.complete_seen_at": long_ago}})
        stuck = await w.press(TRAINER)
        assert stuck.status_code == 409 and stuck.json()["detail"] == checkout_in_flight.NOT_CONFIRMED
        assert "support@equine-sync.com" in stuck.json()["detail"]["message"] and len(w.stripe.made) == 1
    with caplog.at_level("ERROR", logger=checkout_in_flight.logger.name):
        _scenario(check, monkeypatch)
    assert any("was paid and has had no subscription stored" in r.getMessage() and TRAINER["barn_id"] in r.getMessage()
               for r in caplog.records)


def test_support_is_shown_a_paid_checkout_that_is_not_confirmed_after_ten_minutes(client, isolated_app_database):
    """The alert, through the admin route: not before ten minutes, listed after, and gone when the webhook clears
    the memory. It names the account; no Stripe id is shown, as nowhere in the admin portal."""
    from core.auth import hash_pwd
    from privileged_session_support import establish_privileged_session

    db = isolated_app_database
    admin_id = "plat_checkout_alert"
    db.users.insert_one({"id": admin_id, "email": f"{admin_id}@example.com", "full_name": "Platform", "role": "admin",
                         "platform_role": "billing_admin", "barn_id": None, "password_hash": hash_pwd("securepass1"),
                         "email_verified": True})
    token = establish_privileged_session(db, admin_id)

    def listed():
        alerts = client.get("/api/admin/portal/alerts", headers={"Authorization": f"Bearer {token}"}).json()
        items = alerts.get("items", alerts) if isinstance(alerts, dict) else alerts
        return [a for a in items if a["key"] == "paid_checkout_not_confirmed"]
    now = datetime.now(timezone.utc)
    memory = {"session_id": "cs_stuck_1", "account_id": "acct_stuck", "user_id": "u_stuck", "complete_seen_at": None}
    db.users.insert_one({"id": "u_stuck", "email": "stuck@example.test", "role": "trainer", checkout_in_flight.FIELD: memory})
    assert listed() == []                                               # open, or not yet seen complete
    db.users.update_one({"id": "u_stuck"}, {"$set": {f"{checkout_in_flight.FIELD}.complete_seen_at": (now - timedelta(minutes=9)).isoformat()}})
    assert listed() == []                                               # paid nine minutes ago: the webhook may be on its way
    db.users.update_one({"id": "u_stuck"}, {"$set": {f"{checkout_in_flight.FIELD}.complete_seen_at": (now - timedelta(minutes=11)).isoformat()}})
    [alert] = listed()
    assert (alert["severity"], alert["facility_id"], alert["drill_in"]) == ("critical", "acct_stuck", {"kind": "user", "admin_ref": "u_stuck"})
    assert "cs_stuck_1" not in str(alert)
    db.users.update_one({"id": "u_stuck"}, {"$unset": {checkout_in_flight.FIELD: ""}})      # as the webhook's clear leaves it
    assert listed() == []


def test_a_caller_with_no_stored_user_row_is_remembered_on_the_account_alone(monkeypatch):
    """A signed-in person always has a user row. A caller that has none (some harnesses pass a user they never
    stored) is not refused for it: the account's memory stands alone, and still answers the next request."""
    async def check(w):
        ghost = {"id": "u_never_stored", "role": "trainer"}
        account = {"id": TRAINER["barn_id"]}
        await w.db.barns.insert_one({"id": account["id"]})
        wanted = checkout_in_flight.terms(price_id="price_x", trial_days=14, tax_at_checkout=False)
        made = w.stripe.v1.checkout.sessions.create(params={"metadata": {}})
        assert await checkout_in_flight.remember(w.db, user=ghost, account=account, session_id=made["id"],
                                                 plan_tier_code="trainer_no_lesson", billing_cycle="monthly", wanted=wanted)
        assert (await w.memory("barns", account["id"]))["session_id"] == made["id"]
        held = await checkout_in_flight.in_flight(w.db, w.stripe, user=ghost, account=account, wanted=wanted)
        assert held == {"url": made["url"], "id": made["id"]}
        # A person who HAS a row and already has one in flight is still the loser of the race.
        other = w.stripe.v1.checkout.sessions.create(params={"metadata": {}})
        await w.db.barns.insert_one({"id": PROVIDER["barn_id"]})           # their account remembers nothing; they do
        await w.db.users.update_one({"id": PROVIDER["id"]}, {"$set": {checkout_in_flight.FIELD: {"session_id": "cs_theirs"}}})
        assert not await checkout_in_flight.remember(w.db, user=PROVIDER, account={"id": PROVIDER["barn_id"]}, session_id=other["id"],
                                                     plan_tier_code="service_provider_premium", billing_cycle="monthly", wanted=wanted)
        assert await w.memory("barns", PROVIDER["barn_id"]) is None
    _scenario(check, monkeypatch)


def test_the_memory_is_not_shown_by_subscriptions_me(monkeypatch):
    async def check(w):
        await w.press(TRAINER)
        w.actor = TRAINER
        body = (await w.c.get("/api/subscriptions/me")).json()
        assert checkout_in_flight.FIELD not in str(body) and "cs_" not in str(body)
    _scenario(check, monkeypatch)


def test_the_plan_grid_and_the_pay_button_send_the_request_this_guard_answers():
    """One place covers both: the page has one function that posts a checkout, and both controls call it."""
    from pathlib import Path
    page = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "SubscriptionBilling.jsx").read_text()
    assert page.count('api.post("/subscriptions/checkout"') == 1

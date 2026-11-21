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

from core import billing_workspace, checkout_in_flight, lifespan
from routes import subscriptions as S
from routes import subscriptions_webhook_handlers as H

ORIGIN = {"origin_url": "http://localhost:3000"}
FACILITY = "barn_one_checkout"


class _NoSuchSession(Exception):
    """As Stripe answers for a session id it does not know (another key or mode, a restored database)."""
    code = "resource_missing"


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
                if session_id not in outer.sessions:
                    raise _NoSuchSession(session_id)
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


# What another manager is told while a checkout opened a moment ago stands on the account (lead, 14 Nov 2026).
_WINDOW_MINUTES = int(checkout_in_flight.OTHERS_OPEN_FOR.total_seconds() // 60)
_OPENED_JUST_NOW = {"code": "checkout_already_open", "retry_after_seconds": _WINDOW_MINUTES * 60,
                    "message": "A checkout is already open for this account. If it is not finished, a new one can be "
                               f"started here in about {_WINDOW_MINUTES} minutes."}


class _World:
    def __init__(self, client, db, stripe):
        self.c, self.db, self.stripe, self.actor = client, db, stripe, None

    async def press(self, person, tier="trainer_no_lesson", cycle="monthly", origin=None, told_trial=None):
        """POST /subscriptions/checkout as the page sends it. Returns the response. ``told_trial``: the trial the
        pay card stated, which its button sends."""
        self.actor = person
        return await self.c.post("/api/subscriptions/checkout", json={
            "plan_tier_code": tier, "billing_cycle": cycle, "origin_url": origin or ORIGIN["origin_url"],
            **({"expected_trial_days": told_trial} if told_trial is not None else {})})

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

    async def memory(self, holder, key):
        """What is remembered for an "account" or a "person"."""
        return checkout_in_flight._memory(await self.db[checkout_in_flight.COLLECTION].find_one({"_id": f"{holder}:{key}"}))


def _scenario(check, monkeypatch):
    stripe = _Stripe()
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_one_checkout")
    monkeypatch.setenv("APP_BASE_URL", "http://localhost:3000")
    monkeypatch.setattr(S, "stripe_client", lambda *_a, **_k: stripe)
    monkeypatch.setattr(H, "stripe_client", lambda *_a, **_k: stripe)      # the webhook expires other sessions through it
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
        # Remembered for the account and for the person.
        account, person = await w.memory("account", TRAINER["barn_id"]), await w.memory("person", TRAINER["id"])
        assert account == person and account["session_id"] == first.json()["session_id"]
        assert account["terms"] == {"price_id": "price_trainer_no_lesson", "trial_days": S.TRIAL_DAYS,
                                    "tax_at_checkout": False, "origin": ORIGIN["origin_url"]}
        # ... and nowhere on the person's row or the account's, which other routes return to the browser.
        for collection, key in ((w.db.users, TRAINER["id"]), (w.db.barns, TRAINER["barn_id"])):
            assert first.json()["session_id"] not in str(await collection.find_one({"id": key}))
    _scenario(check, monkeypatch)


@pytest.mark.parametrize("who, tier", [(TRAINER, "trainer_no_lesson"), (PROVIDER, "service_provider_premium")],
                         ids=["a trainer with a trial", "an invited provider, charged today"])
def test_after_paying_and_before_the_webhook_a_second_press_sells_nothing(monkeypatch, who, tier):
    """The fault. The account still reads as never subscribed, so the second Checkout carried a second trial; an
    invited provider, who has none, was charged twice the same day."""
    async def check(w):
        first = await w.press(who, tier)
        assert first.json()["trial_days"] == (S.TRIAL_DAYS if who is TRAINER else None)   # the invited provider pays today
        w.stripe.pay(first.json()["session_id"])
        again = await w.press(who, tier)
        assert again.status_code == 409 and again.json()["detail"] == checkout_in_flight.CONFIRMING
        assert len(w.stripe.made) == 1 and w.stripe.open_ones() == []
        assert await w.db.subscriptions.count_documents({}) == 0
        # The webhook lands: the memory is cleared where it was written, and the page's next read shows the plan.
        await w.webhook(first.json()["session_id"])
        assert await w.memory("account", who["barn_id"]) is None and await w.memory("person", who["id"]) is None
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
        await w.db[checkout_in_flight.COLLECTION].insert_one({"_id": f"person:{TRAINER['id']}", "holder": "person", **lost})
        assert await w.db.subscriptions.count_documents({"stripe_subscription_id": plan_id}) == 1
        # While that plan is in force no second one is started (14 Nov 2026; before, this press opened a second
        # Checkout beside it). The stale memory holds nobody meanwhile.
        refused = await w.press(TRAINER, cycle="annual")
        assert refused.status_code == 409 and refused.json()["detail"] == S.PLAN_IN_FORCE and len(w.stripe.made) == 1
        # Once the plan has ended, a press goes on as it did before this guard: the memory is cleared, a new
        # Checkout opens, and it carries no second trial.
        await w.db.subscriptions.update_one({"stripe_subscription_id": plan_id}, {"$set": {"status": "canceled"}})
        again = await w.press(TRAINER, cycle="annual")
        assert again.status_code == 200 and again.json()["session_id"] != first.json()["session_id"]
        assert again.json()["trial_days"] is None
        assert (await w.memory("person", TRAINER["id"]))["session_id"] == again.json()["session_id"]
    _scenario(check, monkeypatch)


@pytest.mark.parametrize("stored_as, said", [("trialing", "PLAN_IN_FORCE"), ("incomplete", "JUST_CONFIRMED")])
def test_a_plan_stored_while_the_request_was_reading_stripe_is_not_sold_a_second_trial(monkeypatch, stored_as, said):
    """Independent review, 14 Nov 2026. The route counts the account's plans (for the trial), then reads the session
    in flight from Stripe. The webhook of the payment just made can store the plan between the two: the guard then
    finds the session complete with its plan stored and lets the request go on, with a trial decided before the plan
    existed. The original fault, in a window one Stripe read wide: just when someone back from the success page
    presses again."""
    async def check(w):
        first = await w.press(TRAINER)
        session_id = first.json()["session_id"]
        assert first.json()["trial_days"] == S.TRIAL_DAYS
        w.stripe.pay(session_id)
        real = checkout_in_flight.in_flight

        async def the_webhook_lands_first(*args, **kwargs):
            plan_id = await w.webhook(session_id)      # after the route counted the account's plans, before Stripe is read
            await w.db.subscriptions.update_one({"stripe_subscription_id": plan_id}, {"$set": {"status": stored_as}})
            return await real(*args, **kwargs)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(checkout_in_flight, "in_flight", the_webhook_lands_first)
            again = await w.press(TRAINER)
        # In force: the words every later press gets. Stored but not in force yet: the plan has just been confirmed.
        expected = S.PLAN_IN_FORCE if said == "PLAN_IN_FORCE" else checkout_in_flight.JUST_CONFIRMED
        assert again.status_code == 409 and again.json()["detail"] == expected, again.text
        assert w.stripe.made == [session_id]                           # no second session, with or without a trial
        assert await w.memory("person", TRAINER["id"]) is None and await w.memory("account", TRAINER["barn_id"]) is None
        assert await w.db.subscriptions.count_documents({"barn_id": TRAINER["barn_id"]}) == 1
    _scenario(check, monkeypatch)


@pytest.mark.parametrize("window", ["while_stripe_was_read", "while_the_session_was_made"])
def test_a_plan_stored_and_moved_to_a_barn_meanwhile_is_not_sold_a_second_trial(monkeypatch, window):
    """CodeRabbit on #1533, 16 Nov 2026. The trial is decided from the plans on the account plus the plans that moved
    off it (a barn plan moves to the barn its buyer creates: core/barn_plan.py). The two re-checks compared only the
    plans still on it. A plan stored for the account and moved to a barn inside one request's wait on Stripe put that
    count back where it was, and the session carried a trial the account had already had."""
    async def check(w):
        moved = {"id": "sub_moved_to_the_barn", "stripe_subscription_id": "sub_moved_to_the_barn",
                 "barn_id": "barn_just_created", "moved_from_account_id": TRAINER["barn_id"],
                 "owner_user_id": TRAINER["id"], "plan_tier_code": "starter_barn", "status": "trialing",
                 "billing_provider": "stripe"}
        name = "in_flight" if window == "while_stripe_was_read" else "remember"
        real = getattr(checkout_in_flight, name)

        async def a_plan_lands_and_moves_away(*args, **kwargs):
            await w.db.subscriptions.insert_one(dict(moved))
            return await real(*args, **kwargs)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(checkout_in_flight, name, a_plan_lands_and_moves_away)
            pressed = await w.press(TRAINER)
        assert pressed.status_code == 409 and pressed.json()["detail"] == checkout_in_flight.JUST_CONFIRMED, pressed.text
        if window == "while_stripe_was_read":
            assert w.stripe.made == []                                         # nothing was made
        else:
            assert len(w.stripe.made) == 1 and w.stripe.open_ones() == []      # made, and withdrawn
        assert await w.memory("person", TRAINER["id"]) is None and await w.memory("account", TRAINER["barn_id"]) is None
        # The next press starts from the plan the account has had: a Checkout with no trial.
        again = await w.press(TRAINER)
        assert again.status_code == 200 and again.json()["trial_days"] is None, again.text
    _scenario(check, monkeypatch)


class _MovesAPlanAfterTheFirstRead:
    """The database, with one plan moving from the account to a barn the moment the first count has been answered:
    what core.barn_plan does when the account's owner creates their barn while a Checkout request is under way."""

    def __init__(self, db, account, plan_id):
        self._db, self._account, self._plan_id, self.reads = db, account, plan_id, 0

    def __getattr__(self, name):
        return getattr(self._db, name)

    @property
    def subscriptions(self):
        outer = self

        class _Plans:
            async def count_documents(self, query, *args, **kwargs):
                counted = await outer._db.subscriptions.count_documents(query, *args, **kwargs)
                outer.reads += 1
                if outer.reads == 1:
                    await outer._db.subscriptions.update_one(
                        {"id": outer._plan_id},
                        {"$set": {"barn_id": "barn_it_moved_to", "moved_from_account_id": outer._account}})
                return counted
        return _Plans()


def test_every_plan_an_account_has_had_is_counted_in_one_read(monkeypatch):
    """The lead's reviewer on #1539 (after 78). The count was two reads: the plans filed under the account, then the
    plans that moved off it. A plan moving between the two was counted twice, and Checkout's re-check then refused
    one honest request for nothing ("just confirmed"). One read counts each plan once, wherever it is."""
    async def check(w):
        account = "acct_counted_once"
        await w.db.subscriptions.insert_many([
            {"id": "plan_here", "barn_id": account},                                          # filed under the account
            {"id": "plan_moved", "barn_id": "barn_x", "moved_from_account_id": account},      # moved to its barn
            {"id": "plan_stamped_here", "barn_id": account, "moved_from_account_id": account},   # one plan, not two
            {"id": "plan_of_another", "barn_id": "elsewhere", "moved_from_account_id": "another_account"}])
        assert await S.plans_ever_had(w.db, account) == 3
        assert await S.plans_ever_had(w.db, "an_account_with_none") == 0
        moving = _MovesAPlanAfterTheFirstRead(w.db, account, "plan_here")
        assert await S.plans_ever_had(moving, account) == 3            # two reads would have said 4
        assert moving.reads == 1
    _scenario(check, monkeypatch)


def test_checkout_decides_the_trial_and_checks_it_again_by_the_same_count(monkeypatch):
    """The trial is decided from ``plans_ever_had`` and both re-checks ask it again: three reads of one function for
    one Checkout made, so the decision and the re-checks cannot count differently."""
    async def check(w):
        asked, real = [], S.plans_ever_had

        async def counted(db, account_id):
            asked.append(account_id)
            return await real(db, account_id)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(S, "plans_ever_had", counted)
            pressed = await w.press(TRAINER)
        assert pressed.status_code == 200 and pressed.json()["trial_days"] == 14, pressed.text
        assert asked == [TRAINER["barn_id"]] * 3
    _scenario(check, monkeypatch)


def test_startup_makes_the_indexes_the_count_is_answered_through(monkeypatch):
    """The lead's reviewer on #1539: each Checkout counted the moved plans by a walk of every subscription, three
    times. Startup makes an index for each side of the one count, in a step of its own (a failure costs speed, never
    a start), and MongoDB answers the count through them."""
    import inspect
    assert S.PLANS_EVER_HAD_INDEXES == [[("barn_id", 1)], [("moved_from_account_id", 1)]]
    source = inspect.getsource(lifespan)
    assert ('            try:\n                await _ensure_index_on_keys(db.subscriptions, [("barn_id", 1)])\n'
            '                await _ensure_index_on_keys(db.subscriptions, [("moved_from_account_id", 1)])\n'
            '            except Exception:\n                logger.exception("plan-history index creation failed') in source

    async def check(w):
        for _start in range(2):                                         # a second start is a no-op
            for keys in S.PLANS_EVER_HAD_INDEXES:
                await lifespan._ensure_index_on_keys(w.db.subscriptions, keys)
        made = [[tuple(key) for key in info["key"]] for info in (await w.db.subscriptions.index_information()).values()]
        assert all(made.count(keys) == 1 for keys in S.PLANS_EVER_HAD_INDEXES)
        await w.db.subscriptions.insert_many(
            [{"id": f"other_{n}", "barn_id": f"acct_{n}", "status": "active"} for n in range(60)]
            + [{"id": "mine_here", "barn_id": "acct_mine"},
               {"id": "mine_moved", "barn_id": "barn_mine", "moved_from_account_id": "acct_mine"}])
        plan = await w.db.command("explain", {"find": "subscriptions", "filter": S.plans_ever_had_query("acct_mine")},
                                  verbosity="executionStats")
        assert "COLLSCAN" not in str(plan["queryPlanner"]["winningPlan"]), plan["queryPlanner"]["winningPlan"]
        assert plan["executionStats"]["totalDocsExamined"] == 2 == await S.plans_ever_had(w.db, "acct_mine")
        # What the page is told before Checkout is decided by the same count.
        import inspect
        assert "await plans_ever_had(db, row[\"id\"]) == 0" in inspect.getsource(S._own_account_view)
    _scenario(check, monkeypatch)


def test_another_manager_is_not_told_the_checkout_being_confirmed_was_theirs(monkeypatch, caplog):
    """One manager paid; the webhook has not landed. The other manager is refused too, in words that are true for
    someone who paid nothing, at once and after ten minutes."""
    async def check(w):
        first = await w.press(MANAGER_A, "starter_barn")
        w.stripe.pay(first.json()["session_id"])
        payer, other = await w.press(MANAGER_A, "starter_barn"), await w.press(MANAGER_B, "starter_barn")
        assert payer.status_code == 409 and payer.json()["detail"] == checkout_in_flight.CONFIRMING
        assert other.status_code == 409 and other.json()["detail"] == checkout_in_flight.CONFIRMING_FOR_ACCOUNT
        long_ago = (datetime.now(timezone.utc) - checkout_in_flight.STUCK_AFTER - timedelta(minutes=1)).isoformat()
        await w.db[checkout_in_flight.COLLECTION].update_many({}, {"$set": {"complete_seen_at": long_ago}})
        payer, other = await w.press(MANAGER_A, "starter_barn"), await w.press(MANAGER_B, "starter_barn")
        assert payer.json()["detail"] == checkout_in_flight.NOT_CONFIRMED
        assert other.json()["detail"] == checkout_in_flight.NOT_CONFIRMED_FOR_ACCOUNT
        assert len(w.stripe.made) == 1
    _scenario(check, monkeypatch)


def test_the_loser_of_the_race_whose_own_session_cannot_be_expired_is_refused_and_the_session_is_named(monkeypatch, caplog):
    """The loser made a session at Stripe and could not take it back. It answers 503, never the winner's checkout,
    and the session it left open, which nothing remembers, is logged as an error by its id."""
    async def check(w):
        real, state = checkout_in_flight.remember, {}

        async def the_other_tab_gets_there_first(db, **kwargs):
            if not state:
                state["first"] = True
                state["winner"] = await w.press(TRAINER)
                w.stripe.fail_expire = True
            return await real(db, **kwargs)
        monkeypatch.setattr(checkout_in_flight, "remember", the_other_tab_gets_there_first)
        with caplog.at_level("ERROR", logger=checkout_in_flight.logger.name):
            loser = await w.press(TRAINER)
        winner = state["winner"].json()["session_id"]
        assert loser.status_code == 503 and loser.json()["detail"] == checkout_in_flight.UNREADABLE
        stray = [sid for sid in w.stripe.made if sid != winner]
        assert len(stray) == 1 and sorted(w.stripe.open_ones()) == sorted([winner, stray[0]])
        assert (await w.memory("person", TRAINER["id"]))["session_id"] == winner
        assert any(stray[0] in record.getMessage() and "NOT remembered" in record.getMessage() for record in caplog.records)
    _scenario(check, monkeypatch)


def test_a_webhook_whose_clear_fails_still_stores_the_plan_and_the_next_press_clears_it(monkeypatch, caplog):
    """The clear is never a reason to fail the event: the plan is stored, the failure is logged, and the checkout
    route clears the memory itself when it next finds the session complete with its plan stored."""
    async def check(w):
        first = await w.press(TRAINER)
        session_id = first.json()["session_id"]
        plan_id = w.stripe.pay(session_id)
        real = checkout_in_flight.forget

        async def cannot_clear(*_args, **_kwargs):
            raise ConnectionError("the store did not answer")
        with pytest.MonkeyPatch.context() as patch, caplog.at_level("ERROR"):
            patch.setattr(checkout_in_flight, "forget", cannot_clear)
            await w.webhook(session_id)                                   # asserts the event answered 200
        assert await w.db.subscriptions.count_documents({"stripe_subscription_id": plan_id}) == 1
        assert (await w.memory("person", TRAINER["id"]))["session_id"] == session_id
        assert any("could not be cleared" in record.getMessage() for record in caplog.records)
        assert checkout_in_flight.forget is real
        await w.db.subscriptions.update_one({"stripe_subscription_id": plan_id}, {"$set": {"status": "canceled"}})
        await w.press(TRAINER, cycle="annual")          # the plan has ended, so the press reaches the guard
        assert (await w.memory("person", TRAINER["id"]) or {}).get("session_id") != session_id
    _scenario(check, monkeypatch)


def test_an_expired_checkout_is_replaced(monkeypatch):
    async def check(w):
        first = await w.press(TRAINER)
        w.stripe.sessions[first.json()["session_id"]]["status"] = "expired"
        again = await w.press(TRAINER)
        assert again.status_code == 200 and again.json()["session_id"] != first.json()["session_id"]
        assert w.stripe.open_ones() == [again.json()["session_id"]]
        assert (await w.memory("account", TRAINER["barn_id"]))["session_id"] == again.json()["session_id"]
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
        # Tax is a term too. (A live key is the only way to turn tax on. Real Stripe would not know a test-mode
        # session under it, and the request would forget that session and make a new one: the same outcome.)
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
        assert (await w.memory("person", TRAINER["id"]))["session_id"] == first.json()["session_id"]     # still remembered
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
        assert (await w.memory("person", PROVIDER["id"]))["session_id"] == other.json()["session_id"]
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
        assert await w.memory("account", "barn_new") is None
        again = await w.press(OWNER, "starter_barn")
        assert again.status_code == 409 and again.json()["detail"] == checkout_in_flight.CONFIRMING
        assert len(w.stripe.made) == 1
        # Had they NOT paid, that open session was an offer to their old workspace, not to the new barn: it is not
        # handed back there. It is expired and a new one is made for the barn.
        w.stripe.sessions[first.json()["session_id"]].update(status="open", subscription=None)
        moved = await w.press(OWNER, "starter_barn")
        assert moved.status_code == 200 and moved.json()["session_id"] != first.json()["session_id"]
        assert w.stripe.open_ones() == [moved.json()["session_id"]]
        assert (await w.memory("account", "barn_new"))["session_id"] == moved.json()["session_id"]
    _scenario(check, monkeypatch)


def test_a_barn_plan_bought_before_the_barn_exists_is_not_sold_again_for_the_barn(monkeypatch):
    """With #1466 (merged 15 Nov 2026 as c7ccaa93). A barn owner buys a barn plan in their private workspace, the
    webhook stores it there, and then they create their barn. The plan was filed on their own workspace, the new
    barn's account had no subscription row, and this PR's rule, which is per account, sold the plan again with a
    second trial. #1466 moves the plan to the barn inside the creation's own transaction, so the barn's account has
    the row and a second plan is refused. The barn is created by the real function, over MongoDB."""
    from core import barn_joining

    async def check(w):
        await w.db.users.update_one({"id": OWNER["id"]}, {"$set": {"workspace": "private"}})
        first = await w.press(OWNER, "starter_barn")
        assert first.status_code == 200 and first.json()["trial_days"] == S.TRIAL_DAYS
        w.stripe.pay(first.json()["session_id"])
        await w.webhook(first.json()["session_id"])
        owner = await w.db.users.find_one({"id": OWNER["id"]}, {"_id": 0})
        barn_id = (await barn_joining.create_own_barn(w.db, owner, name="Oak Hill", facility_type="boarding",
                                                      timezone_name=None))["barn"]["id"]
        me = await _me(w, OWNER)                                      # now the new barn's manager
        assert me["barn_id"] == barn_id and me["subscription"]["plan_tier_code"] == "starter_barn"
        assert me["stripe_plan_in_force"] is True and "starter_barn" in me["plan_in_force_tiers"]
        again = await w.press(OWNER, "starter_barn")
        assert again.status_code == 409 and again.json()["detail"] == S.PLAN_IN_FORCE, again.text
        assert len(w.stripe.made) == 1 and await w.db.subscriptions.count_documents({}) == 1
    _scenario(check, monkeypatch)


def test_two_managers_of_one_barn_pressing_at_once_open_one_checkout(monkeypatch):
    """The memory is written only where nothing is remembered. Of two requests that both found nothing in flight,
    one loses: its session is expired, and it is told another checkout is open. It is not handed the winner's
    session, which names the other manager as its buyer, and it never expires it."""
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
        assert winner.status_code == 200
        # The other manager's session was opened a moment ago: the loser is told when one can be started here.
        assert loser.status_code == 409 and loser.json()["detail"] == _OPENED_JUST_NOW
        assert w.stripe.open_ones() == [winner.json()["session_id"]] and len(w.stripe.made) == 2
        assert (await w.memory("account", FACILITY))["session_id"] == winner.json()["session_id"]
        assert await w.memory("person", MANAGER_A["id"]) is None               # the loser remembers nothing of its own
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
        # The other manager's session was opened a moment ago: the loser is told when one can be started here.
        assert loser.status_code == 409 and loser.json()["detail"] == _OPENED_JUST_NOW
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
        seen = (await w.memory("person", TRAINER["id"]))["complete_seen_at"]
        assert seen and (await w.memory("account", TRAINER["barn_id"]))["complete_seen_at"] == seen
        assert (await w.memory("person", TRAINER["id"]))["subscription_id"] == f"sub_{first.json()['session_id']}"
        assert (await w.press(TRAINER)).json()["detail"] == checkout_in_flight.CONFIRMING      # still inside ten minutes
        assert (await w.memory("person", TRAINER["id"]))["complete_seen_at"] == seen                # stamped once
        long_ago = (datetime.now(timezone.utc) - checkout_in_flight.STUCK_AFTER - timedelta(seconds=1)).isoformat()
        await w.db[checkout_in_flight.COLLECTION].update_many({"session_id": first.json()["session_id"]},
                                                              {"$set": {"complete_seen_at": long_ago}})
        stuck = await w.press(TRAINER)
        assert stuck.status_code == 409 and stuck.json()["detail"] == checkout_in_flight.NOT_CONFIRMED
        assert "support@equine-sync.com" in stuck.json()["detail"]["message"] and len(w.stripe.made) == 1
    with caplog.at_level("ERROR", logger=checkout_in_flight.logger.name):
        _scenario(check, monkeypatch)
    assert any("was completed and has had no subscription stored" in r.getMessage() and TRAINER["barn_id"] in r.getMessage()
               for r in caplog.records)


def test_support_is_shown_a_checkout_that_is_not_confirmed_after_ten_minutes(client, isolated_app_database):
    """The alert, through the admin route: not before ten minutes, listed after, and gone when the webhook clears
    the memory or when the subscription turns out to be stored after all (only the clear was lost). It names the
    account and the person; no Stripe id is shown, as nowhere in the admin portal."""
    from core.auth import hash_pwd
    from privileged_session_support import establish_privileged_session

    db = isolated_app_database
    admin_id = "plat_checkout_alert"
    db.users.insert_one({"id": admin_id, "email": f"{admin_id}@example.com", "full_name": "Platform", "role": "admin",
                         "platform_role": "billing_admin", "barn_id": None, "password_hash": hash_pwd("securepass1"),
                         "email_verified": True})
    token = establish_privileged_session(db, admin_id)
    memories = db[checkout_in_flight.COLLECTION]

    def listed():
        alerts = client.get("/api/admin/portal/alerts", headers={"Authorization": f"Bearer {token}"}).json()
        items = alerts.get("items", alerts) if isinstance(alerts, dict) else alerts
        return [a for a in items if a["key"] == "paid_checkout_not_confirmed"]

    def seen(minutes_ago):
        memories.update_many({"session_id": "cs_stuck_1"}, {"$set": {
            "complete_seen_at": (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()}})
    memory = {"session_id": "cs_stuck_1", "account_id": "acct_stuck", "user_id": "u_stuck", "complete_seen_at": None,
              "subscription_id": "sub_stuck_1"}
    memories.insert_many([{"_id": "person:u_stuck", "holder": "person", **memory},
                          {"_id": "account:acct_stuck", "holder": "account", **memory}])
    assert listed() == []                                               # open, or not yet seen complete
    seen(9)
    assert listed() == []                                               # nine minutes: the webhook may be on its way
    seen(11)
    [alert] = listed()                                                  # one alert for the person, not one per document
    assert (alert["severity"], alert["facility_id"], alert["drill_in"]) == ("critical", "acct_stuck", {"kind": "user", "admin_ref": "u_stuck"})
    assert "cs_stuck_1" not in str(alert) and "sub_stuck_1" not in str(alert)
    db.subscriptions.insert_one({"id": "sub_stuck_1", "stripe_subscription_id": "sub_stuck_1", "barn_id": "acct_stuck"})
    assert listed() == []                                               # stored after all: nobody is stuck
    db.subscriptions.delete_one({"id": "sub_stuck_1"})
    assert len(listed()) == 1
    memories.delete_many({"session_id": "cs_stuck_1"})                   # as the webhook's clear leaves it
    assert listed() == []


def test_a_checkout_in_flight_is_never_on_a_row_the_browser_is_sent(monkeypatch):
    """Independent review, 13 Nov 2026. User rows are returned to the browser (/auth/me, sign-in) with a list of
    fields to leave out, so the memory is not kept on them: nothing is added to the person's row or the account's."""
    async def check(w):
        before = (await w.db.users.find_one({"id": TRAINER["id"]}), await w.db.barns.find_one({"id": TRAINER["barn_id"]}))
        first = await w.press(TRAINER)
        after_user = await w.db.users.find_one({"id": TRAINER["id"]})
        after_account = await w.db.barns.find_one({"id": TRAINER["barn_id"]})
        assert after_user == before[0]
        assert first.json()["session_id"] not in str(after_account) and "last_checkout" not in after_account
        w.actor = TRAINER
        assert first.json()["session_id"] not in str((await w.c.get("/api/subscriptions/me")).json())
    _scenario(check, monkeypatch)


def test_a_payment_being_confirmed_is_never_hidden_by_an_open_checkout_on_the_account(monkeypatch):
    """Independent review, 13 Nov 2026. Everything remembered is read before anything is answered, and a refusal
    comes first. A person paid for their own plan and is not yet confirmed; a barn they manage has an open checkout
    someone else started. Asking for the barn, they must be refused, not handed the barn's open session, and that
    other manager's session must be left alone."""
    async def check(w):
        own = await w.press(MANAGER_A, "trainer_no_lesson")              # their own plan, on their own workspace
        w.stripe.pay(own.json()["session_id"])
        theirs = await w.press(MANAGER_B, "starter_barn")                  # the other manager opens one for the barn
        refused = await w.press(MANAGER_A, "starter_barn")
        assert refused.status_code == 409 and refused.json()["detail"] == checkout_in_flight.CONFIRMING
        assert w.stripe.open_ones() == [theirs.json()["session_id"]] and len(w.stripe.made) == 2
    _scenario(check, monkeypatch)


def test_an_open_checkout_is_handed_back_only_to_the_person_who_opened_it(monkeypatch):
    """Independent review, 13 Nov 2026. A session names its buyer: the subscription it creates is recorded as
    theirs. Another manager of the same barn is not handed it. While it is recent they are told one is open (the
    first manager may be paying on it, so it is not expired); once it is old it is expired and replaced."""
    async def check(w):
        first = await w.press(MANAGER_B, "starter_barn")
        window = checkout_in_flight.OTHERS_OPEN_FOR             # the one place the 30 minutes are written
        whole = int(window.total_seconds() // 60)

        async def opened(ago):
            await w.db[checkout_in_flight.COLLECTION].update_many(
                {"session_id": first.json()["session_id"]},
                {"$set": {"created_at": (datetime.now(timezone.utc) - ago).isoformat()}})
        # Lead, 14 Nov 2026: the refusal says when they can start one, and names no other person.
        other = await w.press(MANAGER_A, "starter_barn")
        said = other.json()["detail"]
        assert other.status_code == 409 and said["code"] == "checkout_already_open"
        assert said["message"] == ("A checkout is already open for this account. If it is not finished, a new one can "
                                   f"be started here in about {whole} minutes.") and said["retry_after_seconds"] == whole * 60
        assert MANAGER_B["id"] not in str(said) and MANAGER_B["email"] not in str(said)
        # Just inside the window: still refused, and the time left is said.
        await opened(window - timedelta(seconds=30))
        nearly = await w.press(MANAGER_A, "starter_barn")
        assert nearly.status_code == 409 and nearly.json()["detail"]["message"].endswith("in about 1 minute.")
        assert w.stripe.open_ones() == [first.json()["session_id"]] and len(w.stripe.made) == 1
        # Just past it: the old session is expired at Stripe before the new one is made. If it cannot be expired,
        # nothing is made.
        await opened(window + timedelta(seconds=1))
        w.stripe.fail_expire = True
        refused = await w.press(MANAGER_A, "starter_barn")
        assert refused.status_code == 503 and len(w.stripe.made) == 1
        w.stripe.fail_expire = False
        later = await w.press(MANAGER_A, "starter_barn")
        assert w.stripe.sessions[first.json()["session_id"]]["status"] == "expired"
        assert later.status_code == 200 and later.json()["session_id"] != first.json()["session_id"]
        assert w.stripe.open_ones() == [later.json()["session_id"]]
        assert w.stripe.sessions[later.json()["session_id"]]["params"]["metadata"]["owner_user_id"] == MANAGER_A["id"]
    _scenario(check, monkeypatch)


def test_a_remembered_session_stripe_does_not_know_holds_nobody(monkeypatch):
    """Independent review, 13 Nov 2026. A session id written under another Stripe key or mode (a cutover, a database
    restored elsewhere) can never be read. Answering 503 for it would refuse that person, and that account, for good.
    It is forgotten, and the request goes on. A Stripe that cannot be reached is still a 503."""
    async def check(w):
        gone = {"session_id": "cs_from_another_key", "account_id": TRAINER["barn_id"], "user_id": TRAINER["id"]}
        await w.db[checkout_in_flight.COLLECTION].insert_many([
            {"_id": f"person:{TRAINER['id']}", "holder": "person", **gone},
            {"_id": f"account:{TRAINER['barn_id']}", "holder": "account", **gone}])
        pressed = await w.press(TRAINER)
        assert pressed.status_code == 200 and len(w.stripe.made) == 1
        assert (await w.memory("person", TRAINER["id"]))["session_id"] == pressed.json()["session_id"]
    _scenario(check, monkeypatch)


def test_a_memory_written_for_the_person_and_lost_for_the_account_is_completed_when_handed_back(monkeypatch):
    """Independent review, 13 Nov 2026. The two writes are not one. If the second is lost (the process dies), the
    person remembers an open session the account does not, and another manager would be sold a second one. Handing
    the session back writes the missing half."""
    async def check(w):
        first = await w.press(MANAGER_B, "starter_barn")
        await w.db[checkout_in_flight.COLLECTION].delete_one({"_id": f"account:{FACILITY}"})        # the lost write
        again = await w.press(MANAGER_B, "starter_barn")
        assert again.json() == first.json()
        assert (await w.memory("account", FACILITY))["session_id"] == first.json()["session_id"]
        other = await w.press(MANAGER_A, "starter_barn")
        assert other.status_code == 409 and len(w.stripe.made) == 1
    _scenario(check, monkeypatch)


def test_a_session_is_not_handed_back_beside_another_recorded_for_the_account_meanwhile(monkeypatch):
    """CodeRabbit, 15 Nov 2026. The person remembers their open session and the account's half was lost. Before the
    hand-back writes the missing half, another manager records THEIR session for the account. The write is refused
    by MongoDB, and the first session was handed back all the same: two payable sessions for one account. Now the
    account's stands, this one is expired and forgotten, and the person is told a checkout is open for the account."""
    async def check(w):
        first = await w.press(MANAGER_B, "starter_barn")
        session_id = first.json()["session_id"]
        await w.db[checkout_in_flight.COLLECTION].delete_one({"_id": f"account:{FACILITY}"})        # the lost write
        real = checkout_in_flight._write_where_empty

        async def another_manager_records_theirs_first(db, memory):
            # After this request read the account's empty slot, and before it writes the missing half.
            await db[checkout_in_flight.COLLECTION].insert_one(
                {"_id": f"account:{FACILITY}", "holder": "account", **memory, "session_id": "cs_the_other_managers",
                 "user_id": MANAGER_A["id"]})
            return await real(db, memory)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(checkout_in_flight, "_write_where_empty", another_manager_records_theirs_first)
            again = await w.press(MANAGER_B, "starter_barn")
        assert again.status_code == 409 and again.json()["detail"]["code"] == "checkout_already_open", again.text
        assert w.stripe.open_ones() == [] and w.stripe.made == [session_id]       # theirs is expired; none was made
        assert await w.memory("person", MANAGER_B["id"]) is None
        assert (await w.memory("account", FACILITY))["session_id"] == "cs_the_other_managers"
    _scenario(check, monkeypatch)


def test_a_plan_in_force_is_found_behind_a_long_history_of_ended_plans(monkeypatch):
    """CodeRabbit, 15 Nov 2026. The rule read the account's first fifty subscription rows. With sixty ended plans
    before it, the plan in force was never read, and a second plan was sold."""
    async def check(w):
        ended = {**_ROW, "status": "canceled"}
        await w.db.subscriptions.insert_many([{**ended, "id": f"sub_old_{n}", "stripe_subscription_id": f"sub_old_{n}"}
                                              for n in range(60)])
        await w.db.subscriptions.insert_one(dict(_ROW))
        assert (await _me(w, TRAINER))["stripe_plan_in_force"] is True
        pressed = await w.press(TRAINER, "trainer_lesson_15")
        assert pressed.status_code == 409 and pressed.json()["detail"] == S.PLAN_IN_FORCE and w.stripe.made == []
    _scenario(check, monkeypatch)


def test_a_plan_stored_while_stripe_was_making_the_session_withdraws_that_session(monkeypatch):
    """CodeRabbit, 15 Nov 2026. In force is asked before Stripe makes the session. A plan stored for the account while
    it was being made (another payment's webhook landing in that window) was not seen, and the new session was
    returned: a second payable Checkout beside a plan in force. It is asked once more after the session is
    remembered; the session is withdrawn and forgotten, and the request refused."""
    async def check(w):
        real = checkout_in_flight.remember

        async def a_plan_lands_while_the_session_is_made(db, **kwargs):
            await w.db.subscriptions.insert_one(dict(_ROW))
            return await real(db, **kwargs)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(checkout_in_flight, "remember", a_plan_lands_while_the_session_is_made)
            pressed = await w.press(TRAINER, "trainer_lesson_15")
        assert pressed.status_code == 409 and pressed.json()["detail"] == S.PLAN_IN_FORCE, pressed.text
        assert len(w.stripe.made) == 1 and w.stripe.open_ones() == []          # made, and withdrawn
        assert await w.memory("person", TRAINER["id"]) is None and await w.memory("account", TRAINER["barn_id"]) is None
    _scenario(check, monkeypatch)


@pytest.mark.parametrize("stored_as", ["incomplete", "free"])
def test_a_plan_counted_while_stripe_was_making_the_session_takes_that_session_back(monkeypatch, stored_as):
    """CodeRabbit on #1477, 15 Nov 2026 (follow-up). After the session was made the route asked again only whether a
    plan is IN FORCE. A row stored in that window that is not in force (a plan still incomplete, or a free plan
    finalized in another tab) changes the count the trial was decided from, and the session just made carries a
    trial the account no longer has. The count is compared again: the session is withdrawn and forgotten, and the
    request gets the words of plans that have just changed."""
    async def check(w):
        real = checkout_in_flight.remember
        row = ({**_ROW, "status": "incomplete"} if stored_as == "incomplete" else
               {"id": f"free_{TRAINER['barn_id']}", "barn_id": TRAINER["barn_id"], "owner_user_id": TRAINER["id"],
                "plan_tier_code": "free", "status": "active", "amount_cents": 0})

        async def a_row_lands_while_the_session_is_made(db, **kwargs):
            await w.db.subscriptions.insert_one(dict(row))
            return await real(db, **kwargs)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(checkout_in_flight, "remember", a_row_lands_while_the_session_is_made)
            pressed = await w.press(TRAINER, "trainer_lesson_15")
        assert pressed.status_code == 409 and pressed.json()["detail"] == checkout_in_flight.JUST_CONFIRMED, pressed.text
        assert len(w.stripe.made) == 1 and w.stripe.open_ones() == []          # made, and withdrawn
        assert await w.memory("person", TRAINER["id"]) is None and await w.memory("account", TRAINER["barn_id"]) is None
    _scenario(check, monkeypatch)


def _half_remembered(w, session_id):
    """The state the guard itself names (``in_flight``): a memory written for the person and lost before the
    account's, a failure between the two writes. Nothing asked about the account then sees that session."""
    return w.db[checkout_in_flight.COLLECTION].delete_one({"_id": f"account:{FACILITY}", "session_id": session_id})


def test_a_plan_landing_on_the_account_expires_any_other_checkout_remembered_for_it(monkeypatch):
    """The lead's review of #1477, 15 Nov 2026. A refusal leaves an open Checkout payable: with a plan in force on
    the account, a session opened earlier for that account (another manager's, half-remembered; or one opened on a
    barn a plan then moved to) could still be paid, and start a second plan. When the webhook stores a plan it
    expires and forgets every OTHER session remembered for the account the plan landed on."""
    async def check(w):
        other = (await w.press(MANAGER_B, "starter_barn")).json()["session_id"]
        assert (await _half_remembered(w, other)).deleted_count == 1
        mine = await w.press(MANAGER_A, "starter_barn")
        assert mine.status_code == 200, mine.text
        mine = mine.json()["session_id"]
        assert sorted(w.stripe.open_ones()) == sorted([other, mine])      # two payable sessions for one account
        w.stripe.pay(mine)
        await w.webhook(mine)
        assert w.stripe.sessions[other]["status"] == "expired" and w.stripe.open_ones() == []
        assert await w.memory("person", MANAGER_B["id"]) is None and await w.memory("account", FACILITY) is None
    _scenario(check, monkeypatch)


def test_a_completed_event_that_names_no_session_expires_nothing(monkeypatch):
    """Which session completed is what tells the others from it. An event that does not say (none Stripe sends; a
    hand-made one) expires nothing, rather than every session remembered for the account, the completed one
    included."""
    async def check(w):
        other = (await w.press(MANAGER_B, "starter_barn")).json()["session_id"]
        assert (await _half_remembered(w, other)).deleted_count == 1
        mine = (await w.press(MANAGER_A, "starter_barn")).json()["session_id"]
        w.stripe.pay(mine)
        session = w.stripe.sessions[mine]
        status, _ = await H.process_event(w.db, {
            "id": "evt_names_no_session", "type": "checkout.session.completed",
            "data": {"object": {"mode": "subscription", "subscription": session["subscription"],
                                "customer": session["params"]["customer"], "metadata": session["params"]["metadata"]}}})
        assert status == 200 and w.stripe.sessions[other]["status"] == "open"
        assert (await w.memory("person", MANAGER_B["id"]))["session_id"] == other
    _scenario(check, monkeypatch)


def test_expiring_the_others_never_touches_the_session_that_completed(monkeypatch):
    """The webhook forgets the completed session before it expires the others. If that forget was lost, its memory
    is still there: it is the one named to keep, and is neither expired nor forgotten here."""
    async def check(w):
        other = (await w.press(MANAGER_B, "starter_barn")).json()["session_id"]
        assert (await _half_remembered(w, other)).deleted_count == 1
        mine = (await w.press(MANAGER_A, "starter_barn")).json()["session_id"]
        expired = await checkout_in_flight.expire_others(w.db, lambda: w.stripe, account_ids=[FACILITY, None], keep=mine)
        assert expired == [other] and w.stripe.open_ones() == [mine]
        assert (await w.memory("account", FACILITY))["session_id"] == mine
        # With nothing to expire no Stripe client is made: an ordinary event reads one collection and nothing else.
        made = []
        assert await checkout_in_flight.expire_others(w.db, lambda: made.append(1) or w.stripe, account_ids=[FACILITY], keep=mine) == []
        assert await checkout_in_flight.expire_others(w.db, lambda: made.append(1) or w.stripe, account_ids=[None, ""], keep=None) == []
        assert made == []
    _scenario(check, monkeypatch)


def test_a_checkout_whose_plan_is_not_in_force_where_it_was_stored_expires_nothing(monkeypatch):
    """Independent review, 15 Nov 2026. The other sessions go because a plan now stands on their account. Where the
    completed session's plan is not in force as stored (its owner's account was deleted and the plan cancelled at
    once, say), nothing stands there, and the others stay."""
    async def check(w):
        other = (await w.press(MANAGER_B, "starter_barn")).json()["session_id"]
        assert (await _half_remembered(w, other)).deleted_count == 1
        mine = (await w.press(MANAGER_A, "starter_barn")).json()["session_id"]
        plan_id = w.stripe.pay(mine)
        real = H._retrieve_stripe_subscription
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(H, "_retrieve_stripe_subscription", lambda sid: {**real(sid), "status": "canceled"})
            await w.webhook(mine)
        assert (await w.db.subscriptions.find_one({"stripe_subscription_id": plan_id}))["status"] == "canceled"
        assert w.stripe.sessions[other]["status"] == "open"
    _scenario(check, monkeypatch)


def test_a_checkout_beside_a_comped_row_that_carries_a_stripe_id_is_not_expired(monkeypatch):
    """CodeRabbit, 15 Nov 2026. The other sessions go because a PAID Stripe plan stands on their account, by the
    question checkout itself asks. An active row that is comped yet carries a Stripe id is not one (checkout is
    allowed beside it, ``test_which_plans_count_as_in_force``): judged by its status alone, its completion expired a
    Checkout the person was entitled to open."""
    async def check(w):
        from core import barn_plan
        other = (await w.press(MANAGER_B, "starter_barn")).json()["session_id"]
        assert (await _half_remembered(w, other)).deleted_count == 1
        mine = (await w.press(MANAGER_A, "starter_barn")).json()["session_id"]
        plan_id = w.stripe.pay(mine)
        real = barn_plan.settle_for_subscription

        async def the_stored_row_is_a_comp(db, **kwargs):          # after the handler stored it, before the others are looked at
            await w.db.subscriptions.update_one({"stripe_subscription_id": plan_id}, {"$set": {"billing_provider": "comped"}})
            return await real(db, **kwargs)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(barn_plan, "settle_for_subscription", the_stored_row_is_a_comp)
            await w.webhook(mine)
        row = await w.db.subscriptions.find_one({"stripe_subscription_id": plan_id})
        assert (row["billing_provider"], row["barn_id"]) == ("comped", FACILITY) and row["status"] in ("active", "trialing")
        assert w.stripe.sessions[other]["status"] == "open"
        assert (await w.memory("person", MANAGER_B["id"]))["session_id"] == other
    _scenario(check, monkeypatch)


def test_every_session_remembered_for_the_account_is_expired_however_many(monkeypatch):
    """CodeRabbit, 15 Nov 2026. The memories were read fifty at a time and only the first fifty: a session beyond
    them stayed payable."""
    async def check(w):
        sessions = [w.stripe.v1.checkout.sessions.create(params={})["id"] for _ in range(60)]
        await w.db[checkout_in_flight.COLLECTION].insert_many([
            {"_id": f"person:u_many_{n}", "holder": "person", "session_id": session_id, "account_id": FACILITY,
             "user_id": f"u_many_{n}"} for n, session_id in enumerate(sessions)])
        # Another account's session, remembered the same way: it is nobody's business here (CodeRabbit, 15 Nov 2026:
        # with every memory on one account, the test passed even if the account filter were lost).
        elsewhere = w.stripe.v1.checkout.sessions.create(params={})["id"]
        await w.db[checkout_in_flight.COLLECTION].insert_one(
            {"_id": "person:u_elsewhere", "holder": "person", "session_id": elsewhere, "account_id": "barn_elsewhere",
             "user_id": "u_elsewhere"})
        expired = await checkout_in_flight.expire_others(w.db, lambda: w.stripe, account_ids=[FACILITY], keep=None)
        assert sorted(expired) == sorted(sessions) and w.stripe.open_ones() == [elsewhere]
        assert await w.db[checkout_in_flight.COLLECTION].count_documents({"account_id": FACILITY}) == 0
        assert await w.db[checkout_in_flight.COLLECTION].count_documents({"session_id": elsewhere}) == 1
    _scenario(check, monkeypatch)


def test_a_session_that_cannot_be_expired_when_a_plan_lands_never_fails_the_event(monkeypatch):
    """Best effort: Stripe unreachable for the expire leaves the event handled and the other session's memory in
    place, so it is still accounted for (the next press about it reads it from Stripe)."""
    async def check(w):
        other = (await w.press(MANAGER_B, "starter_barn")).json()["session_id"]
        assert (await _half_remembered(w, other)).deleted_count == 1
        mine = (await w.press(MANAGER_A, "starter_barn")).json()["session_id"]
        w.stripe.pay(mine)
        w.stripe.fail_expire = True
        await w.webhook(mine)                                             # asserts the event answered 200
        assert w.stripe.sessions[other]["status"] == "open"
        assert (await w.memory("person", MANAGER_B["id"]))["session_id"] == other
        assert await w.db.subscriptions.count_documents({"barn_id": FACILITY}) == 1
    _scenario(check, monkeypatch)


def test_a_checkout_opened_from_another_origin_is_not_handed_back(monkeypatch):
    """A session returns the person to the origin it was opened from. Asked for from another allowed origin, it is
    replaced, or paying would land them where they may not be signed in."""
    monkeypatch.setenv("ALLOWED_BILLING_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000")

    async def check(w):
        first = await w.press(TRAINER)
        other = await w.press(TRAINER, origin="http://127.0.0.1:3000")
        assert other.status_code == 200, other.text
        assert other.json()["session_id"] != first.json()["session_id"]
        assert w.stripe.open_ones() == [other.json()["session_id"]]
        assert w.stripe.sessions[other.json()["session_id"]]["params"]["success_url"].startswith("http://127.0.0.1:3000/")
    _scenario(check, monkeypatch)


def test_the_same_person_pressing_in_two_tabs_at_once_opens_one_checkout(monkeypatch):
    """The other way to lose the race: the person's own memory is taken first. The loser's session is expired and it
    answers with the winner's."""
    async def check(w):
        real, state = checkout_in_flight.remember, {}

        async def the_other_tab_gets_there_first(db, **kwargs):
            if not state:
                state["first"] = True
                state["winner"] = await w.press(TRAINER)
            return await real(db, **kwargs)
        monkeypatch.setattr(checkout_in_flight, "remember", the_other_tab_gets_there_first)
        loser = await w.press(TRAINER)
        assert loser.status_code == 200 and loser.json() == state["winner"].json()
        assert w.stripe.open_ones() == [state["winner"].json()["session_id"]] and len(w.stripe.made) == 2
        for holder, key in (("person", TRAINER["id"]), ("account", TRAINER["barn_id"])):
            assert (await w.memory(holder, key))["session_id"] == state["winner"].json()["session_id"]
    _scenario(check, monkeypatch)


def test_the_loser_of_two_tabs_never_expires_the_winners_checkout_when_it_chose_another_cycle(monkeypatch):
    """The request that lost the race only looks. The winner's session is this same person's, and a request that
    could replace it would expire it; the loser must not, because the other tab may be paying on it."""
    async def check(w):
        real, state = checkout_in_flight.remember, {}

        async def the_other_tab_gets_there_first(db, **kwargs):
            if not state:
                state["first"] = True
                state["winner"] = await w.press(TRAINER, cycle="annual")
            return await real(db, **kwargs)
        monkeypatch.setattr(checkout_in_flight, "remember", the_other_tab_gets_there_first)
        loser = await w.press(TRAINER, cycle="monthly")
        assert loser.status_code == 409 and loser.json()["detail"] == checkout_in_flight.ANOTHER_OPEN
        assert w.stripe.open_ones() == [state["winner"].json()["session_id"]]
    _scenario(check, monkeypatch)



# ---------------------------------------------------------------------------------------------------------------------
# No second Stripe plan while one is in force (lead, 14 Nov 2026)
# ---------------------------------------------------------------------------------------------------------------------
async def _a_plan(w, person=TRAINER, tier="trainer_no_lesson", **changes):
    """A plan bought through the real route and stored by the real webhook, then put in the state under test."""
    first = await w.press(person, tier)
    plan_id = w.stripe.pay(first.json()["session_id"])
    await w.webhook(first.json()["session_id"])
    if changes:
        await w.db.subscriptions.update_one({"stripe_subscription_id": plan_id}, {"$set": changes})
    return plan_id


def test_with_a_plan_in_force_choosing_another_plan_starts_no_second_subscription(monkeypatch):
    """The fault, on main: "Change plan" opened a new Checkout beside the plan in force. Its webhook pointed the
    account at the new subscription, and nothing ended the first: the customer was billed for both, and the app
    stopped showing the first. Until the founder decides how a change of plan works, none is started here."""
    async def check(w):
        plan_id = await _a_plan(w, status="active")
        made = len(w.stripe.made)
        for tier, cycle in (("trainer_lesson_15", "monthly"), ("trainer_no_lesson", "annual")):   # another plan; this plan's other cycle
            refused = await w.press(TRAINER, tier, cycle)
            assert refused.status_code == 409 and refused.json()["detail"] == S.PLAN_IN_FORCE, refused.text
        assert len(w.stripe.made) == made and w.stripe.open_ones() == []
        rows = await w.db.subscriptions.find({"barn_id": TRAINER["barn_id"]}, {"_id": 0}).to_list(length=5)
        assert [row["stripe_subscription_id"] for row in rows] == [plan_id]
        # The words promise only what is true today: no second plan here, cancelling in Stripe, a change by support.
        said = S.PLAN_IN_FORCE["message"]
        assert "cannot be started here" in said and "Manage in Stripe" in said and "support@equine-sync.com" in said
        assert "upgrade" not in said.lower() and "switch" not in said.lower()
    _scenario(check, monkeypatch)


def test_the_page_and_the_server_say_the_one_sentence_about_a_plan_in_force():
    """Lead, 14 Nov 2026: the sentence changes in one place once the Stripe portal's plan switching is confirmed. It
    is said by the server (the 409) and by the Billing page (where the plan grid was); this holds the two equal."""
    import re
    from pathlib import Path
    source = (Path(__file__).resolve().parents[2] / "frontend/src/lib/subscriptionBilling.js").read_text(encoding="utf-8")
    said = re.search(r'export const PLAN_IN_FORCE_NOTE = "([^"]+)";', source)
    assert said, "the page's sentence is no longer a plain string constant"
    assert said.group(1) == S.PLAN_IN_FORCE["message"]
    page = (Path(__file__).resolve().parents[2] / "frontend/src/pages/SubscriptionBilling.jsx").read_text(encoding="utf-8")
    # No second copy on the page: it renders the constant, split once around the support address to make it a link.
    assert page.count("PLAN_IN_FORCE_NOTE.split(SUPPORT_EMAIL)") == 1 and "second one cannot be started" not in page
    address = re.search(r'export const SUPPORT_EMAIL = "([^"]+)";', source)
    assert address and said.group(1).count(address.group(1)) == 1          # or the split leaves no link, or two


def test_the_refusal_comes_before_anything_in_flight_is_touched(monkeypatch):
    """A plan is in force and an open Checkout for other terms is remembered. The guard would expire that session to
    replace it; the refusal comes first, so nothing at Stripe is expired or made for a request that is refused."""
    async def check(w):
        opened = await w.press(TRAINER)
        session_id = opened.json()["session_id"]
        await w.db.subscriptions.insert_one({"id": "sub_in_force", "stripe_subscription_id": "sub_in_force", "barn_id": TRAINER["barn_id"],
                                             "owner_user_id": TRAINER["id"], "plan_tier_code": "trainer_no_lesson",
                                             "stripe_customer_id": "cus_x", "status": "active"})
        refused = await w.press(TRAINER, cycle="annual")                 # other terms: the guard would replace the session
        assert refused.status_code == 409 and refused.json()["detail"] == S.PLAN_IN_FORCE
        assert w.stripe.sessions[session_id]["status"] == "open" and w.stripe.made == [session_id]
        assert (await w.memory("person", TRAINER["id"]))["session_id"] == session_id
    _scenario(check, monkeypatch)


def test_a_plan_stored_while_stripe_was_read_is_not_handed_an_open_checkout_with_a_trial_either(monkeypatch):
    """Independent review, 14 Nov 2026. The count after the guard came after the hand-back: an open session carrying
    a trial was returned to its opener although a plan had been stored for the account meanwhile."""
    async def check(w):
        opened = await w.press(TRAINER)
        assert opened.json()["trial_days"] == S.TRIAL_DAYS
        real = checkout_in_flight.in_flight

        async def a_plan_is_stored_meanwhile(*args, **kwargs):
            held = await real(*args, **kwargs)
            await w.db.subscriptions.insert_one({"id": "sub_meanwhile", "stripe_subscription_id": "sub_meanwhile",
                                                 "barn_id": TRAINER["barn_id"], "owner_user_id": TRAINER["id"],
                                                 "plan_tier_code": "trainer_no_lesson", "stripe_customer_id": "cus_x",
                                                 "status": "trialing"})
            return held
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(checkout_in_flight, "in_flight", a_plan_is_stored_meanwhile)
            again = await w.press(TRAINER)                               # the same terms: it would be handed back
        assert again.status_code == 409 and again.json()["detail"] == S.PLAN_IN_FORCE, again.text
    _scenario(check, monkeypatch)


@pytest.mark.parametrize("state, in_force", [
    ({"status": "active"}, True), ({"status": "trialing"}, True), ({"status": "past_due"}, True),
    ({"status": "active", "cancel_at_period_end": True}, True),          # set to end at the period's end: in force until then
    ({"status": "canceled"}, False), ({"status": "unpaid"}, False), ({"status": "incomplete_expired"}, False),
    ({"status": "incomplete"}, False), ({"status": "paused"}, False),
    ({"status": "active", "billing_provider": "comped", "stripe_subscription_id": None}, False),   # nobody is billed for it
    ({"status": "active", "billing_provider": "comped"}, False),         # nor for a comp whose row carries a Stripe id
    ({"status": "active", "plan_tier_code": "free"}, False),
], ids=lambda value: " ".join(f"{k}={v}" for k, v in value.items()) if isinstance(value, dict) else None)
def test_which_plans_count_as_in_force(monkeypatch, state, in_force):
    async def check(w):
        await w.db.subscriptions.insert_one({"id": "sub_state", "stripe_subscription_id": "sub_state", "barn_id": TRAINER["barn_id"],
                                             "owner_user_id": TRAINER["id"], "plan_tier_code": "trainer_no_lesson",
                                             "stripe_customer_id": "cus_state", **state})
        pressed = await w.press(TRAINER, "trainer_lesson_15")
        if in_force:
            assert pressed.status_code == 409 and pressed.json()["detail"] == S.PLAN_IN_FORCE and w.stripe.made == []
        else:
            assert pressed.status_code == 200 and len(w.stripe.made) == 1, pressed.text
    _scenario(check, monkeypatch)


def test_a_plan_in_force_the_account_no_longer_points_at_is_still_not_sold_beside(monkeypatch):
    """The rule reads the account's subscription rows, not only its pointer: an account that has lost the pointer to
    a plan in force (a plan that went unpaid and recovered did, before that was put right) is still paying for it."""
    async def check(w):
        await _a_plan(w, status="active")
        await w.db.barns.update_one({"id": TRAINER["barn_id"]}, {"$set": {"subscription_id": None}})
        refused = await w.press(TRAINER, "trainer_lesson_15")
        assert refused.status_code == 409 and refused.json()["detail"] == S.PLAN_IN_FORCE
    _scenario(check, monkeypatch)


def test_a_plan_already_counted_that_turns_active_while_stripe_is_read_is_not_sold_beside(monkeypatch):
    """Independent review, 15 Nov 2026. The look after Stripe is read compared a COUNT of the account's plans. A plan
    stored earlier as incomplete is already in that count; when it turns active in the window no row is added, the
    count is the same, and a second session was made. In force is asked again, whatever the count."""
    async def check(w):
        await w.db.subscriptions.insert_one({"id": "sub_inc", "stripe_subscription_id": "sub_inc", "barn_id": TRAINER["barn_id"],
                                             "owner_user_id": TRAINER["id"], "plan_tier_code": "trainer_no_lesson",
                                             "stripe_customer_id": "cus_inc", "status": "incomplete"})
        real = checkout_in_flight.in_flight

        async def it_turns_active_meanwhile(*args, **kwargs):
            await w.db.subscriptions.update_one({"id": "sub_inc"}, {"$set": {"status": "active"}})
            return await real(*args, **kwargs)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(checkout_in_flight, "in_flight", it_turns_active_meanwhile)
            pressed = await w.press(TRAINER, "trainer_lesson_15")
        assert pressed.status_code == 409 and pressed.json()["detail"] == S.PLAN_IN_FORCE, pressed.text
        assert w.stripe.made == [] and await w.db.subscriptions.count_documents({"barn_id": TRAINER["barn_id"]}) == 1
    _scenario(check, monkeypatch)


_ROW = {"id": "sub_state", "stripe_subscription_id": "sub_state", "barn_id": TRAINER["barn_id"], "owner_user_id": TRAINER["id"],
        "plan_tier_code": "trainer_no_lesson", "stripe_customer_id": "cus_state", "status": "active"}


@pytest.mark.parametrize("rows, points_at", [
    ([], None),                                                                   # no plan at all
    ([_ROW], "sub_state"),                                                        # a plan in force, pointed at
    ([_ROW], None),                                                               # in force, the account lost its pointer
    ([{**_ROW, "id": "sub_old", "stripe_subscription_id": "sub_old", "status": "canceled"}, _ROW], "sub_old"),  # points at an ended row
    ([{**_ROW, "status": "unpaid"}], "sub_state"),                                # not in force
    ([{**_ROW, "stripe_subscription_id": None}], "sub_state"),                    # reads active, but Stripe bills nothing for it
    ([{**_ROW, "status": None}], "sub_state"),                                    # a row with no status counts as active
], ids=["no plan", "in force and pointed at", "in force, pointer lost", "points at an ended row beside one in force",
        "unpaid", "active with no Stripe subscription", "no status"])
def test_the_page_is_told_a_plan_is_in_force_exactly_when_checkout_would_refuse_one(monkeypatch, rows, points_at):
    """Independent review, 15 Nov 2026: ONE definition. The Billing page offers no Checkout button from
    ``stripe_plan_in_force`` on GET /subscriptions/me; checkout refuses with PLAN_IN_FORCE. If the two ever differ a
    button shows that is refused every time, or a plan that could be bought is hidden. Each state is read both ways."""
    async def check(w):
        for row in rows:
            await w.db.subscriptions.insert_one(dict(row))
        await w.db.barns.update_one({"id": TRAINER["barn_id"]}, {"$set": {"subscription_id": points_at}}, upsert=True)
        me = await _me(w, TRAINER)
        told = me["stripe_plan_in_force"]
        pressed = await w.press(TRAINER, "trainer_lesson_15")
        refused = pressed.status_code == 409 and pressed.json()["detail"] == S.PLAN_IN_FORCE
        assert told is refused, (told, pressed.status_code, pressed.text)
        assert ("trainer_lesson_15" in me["plan_in_force_tiers"]) is refused, me["plan_in_force_tiers"]
        assert refused or pressed.status_code == 200, pressed.text             # nothing else stands in the way here
    _scenario(check, monkeypatch)


@pytest.mark.parametrize("plan_on, refused_tier, sold_tier", [
    ("their own account", "trainer_no_lesson", "starter_barn"), ("the barn", "starter_barn", "trainer_no_lesson")])
def test_a_manager_is_told_which_tiers_are_refused_on_each_of_the_two_accounts_their_page_sells_for(
        monkeypatch, plan_on, refused_tier, sold_tier):
    """Independent review of the fix, 15 Nov 2026. A manager's plan grid sells barn tiers, billed to the barn, and
    personal tiers, billed to the manager's own workspace. The page was told about one account (the barn), so with a
    plan in force on the other it offered a card every press of which was refused, or hid plans the server would
    sell. The server lists the refused tiers, by the resolver checkout uses; each side is pressed."""
    async def check(w):
        own = billing_workspace.personal_workspace_id(MANAGER_A)
        await w.db.subscriptions.insert_one({**_ROW, "barn_id": own if plan_on == "their own account" else FACILITY,
                                             "owner_user_id": MANAGER_A["id"], "plan_tier_code": refused_tier})
        me = await _me(w, MANAGER_A)
        assert me["barn_id"] == FACILITY and me["stripe_plan_in_force"] is (plan_on == "the barn")
        assert refused_tier in me["plan_in_force_tiers"] and sold_tier not in me["plan_in_force_tiers"], me
        refused = await w.press(MANAGER_A, refused_tier)
        assert refused.status_code == 409 and refused.json()["detail"] == S.PLAN_IN_FORCE, refused.text
        sold = await w.press(MANAGER_A, sold_tier)
        assert sold.status_code == 200 and len(w.stripe.made) == 1, sold.text
    _scenario(check, monkeypatch)


def test_someone_outside_barn_management_is_told_nothing_of_the_facilitys_plan(monkeypatch):
    """Third review, 15 Nov 2026. The new answers are computed from accounts: for anyone outside barn management every
    tier bills their own workspace, so the facility's rows are never read for them and its plan in force shows in
    neither answer. Over real MongoDB, with the facility's plan in force."""
    async def check(w):
        groom = {"id": "u_one_groom", "role": "groom", "barn_id": FACILITY, "minor_status": "adult", "email": "g@example.test"}
        await w.db.users.insert_one(dict(groom))
        await w.db.subscriptions.insert_one({**_ROW, "barn_id": FACILITY, "owner_user_id": MANAGER_A["id"],
                                             "plan_tier_code": "starter_barn"})
        await w.db.barns.update_one({"id": FACILITY}, {"$set": {"subscription_id": "sub_state"}})
        assert (await _me(w, MANAGER_A))["stripe_plan_in_force"] is True          # it is in force, and a manager is told
        me = await _me(w, groom)
        assert me["barn_id"] == billing_workspace.personal_workspace_id(groom) != FACILITY
        assert me["subscription"] is None and me["stripe_plan_in_force"] is False and me["plan_in_force_tiers"] == []
    _scenario(check, monkeypatch)


def test_the_words_for_a_plan_stored_meanwhile_claim_only_that_the_plans_changed():
    """Any new row on the account gets this answer, not only a plan just confirmed (independent review, 15 Nov 2026)."""
    assert checkout_in_flight.JUST_CONFIRMED == {
        "code": "checkout_plan_just_confirmed",
        "message": "The plans on this account have just changed. Refresh this page to see them."}


# ---------------------------------------------------------------------------------------------------------------------
# The button sends the trial it was told (lead, 14 Nov 2026)
# ---------------------------------------------------------------------------------------------------------------------
def test_a_button_that_was_told_a_trial_is_refused_once_the_trial_no_longer_applies(monkeypatch):
    """Billing is open in two tabs, both saying "14-day free trial ... You are not charged today". A trial Checkout
    is completed in one and then ends. The other tab's button still says the same, and its Checkout would charge
    today. It sends the trial it was told; checkout refuses, and creates nothing."""
    chose_at_signup = _solo("u_two_tabs", "trainer", subscription_plan_code="trainer_no_lesson",
                            subscription_status="pending_payment")

    async def check(w):
        await w.db.users.insert_one(dict(chose_at_signup))
        told = (await _me(w, chose_at_signup))["account"]
        assert (told["plan_awaiting_payment"], told["awaiting_trial_days"]) == ("trainer_no_lesson", S.TRIAL_DAYS)
        await _a_plan(w, chose_at_signup, status="canceled")              # the other tab's trial, since ended
        made = len(w.stripe.made)
        stale = await w.press(chose_at_signup, told_trial=told["awaiting_trial_days"])   # as the stale tab's button sends it
        assert stale.status_code == 409 and stale.json()["detail"] == S.TERMS_CHANGED, stale.text
        assert len(w.stripe.made) == made and w.stripe.open_ones() == []
        # The same press with no stated trial is the plan grid's, which promised nothing: it opens a Checkout, and
        # that Checkout carries no second trial.
        grid = await w.press(chose_at_signup)
        assert grid.status_code == 200 and grid.json()["trial_days"] is None
    _scenario(check, monkeypatch)


@pytest.mark.parametrize("who, tier, told", [(TRAINER, "trainer_no_lesson", "the trial"), (PROVIDER, "service_provider_premium", 0),
                                             (TRAINER, "trainer_no_lesson", None)],
                         ids=["a trial that still applies", "no trial, as told", "a caller that was told nothing"])
def test_a_button_whose_words_are_still_true_opens_checkout(monkeypatch, who, tier, told):
    async def check(w):
        pressed = await w.press(who, tier, told_trial=S.TRIAL_DAYS if told == "the trial" else told)
        assert pressed.status_code == 200 and len(w.stripe.made) == 1, pressed.text
    _scenario(check, monkeypatch)


async def _me(w, person):
    w.actor = person
    return (await w.c.get("/api/subscriptions/me")).json()

"""A second paid plan on one account: the two cases #1514 left, and the alert that tells support.

The lead's money review of #1514 (15 Nov 2026). When a plan lands on an account, any other Checkout remembered for
it is expired. Two cases still stored a second plan:

1. Two sessions of one account, both paid within seconds. The first plan's event cannot expire the other session:
   it is already complete. Its own event then stores a second plan in force, and the account points at it. Both
   bill, and nothing told anyone. Now the admin alerts list every account with two Stripe-billed paid plans in
   force. Neither plan is cancelled automatically: support decides (founder's 21g).
2. A session a barn's creator opened on their own workspace for a barn plan, before the barn existed. It is
   remembered for that workspace, not for the barn, so a plan landing on the barn left it payable. It is expired
   with the barn's other sessions; a session there for a plan of the creator's own is left alone.

And the case #1514 fixed with no test of the move itself: a plan bought before the barn existed lands, moves to the
barn, and the session another manager opened on the barn meanwhile is expired.

Real routers and MongoDB (a replica set: the move is a transaction). Only the Stripe client is a stand-in; its
Checkout sessions have a status, as Stripe's do (tests/test_checkout_one_in_flight.py's).
"""
from __future__ import annotations

import asyncio
import os
import uuid

import httpx
import motor.motor_asyncio
from fastapi import FastAPI

from core import barn_plan, billing_workspace, checkout_in_flight, lifespan
from routes import barn_joining as B
from routes import subscriptions as S
from routes import subscriptions_webhook_handlers as H
from test_barn_plan_follows_new_barn import _signed_up
from test_checkout_one_in_flight import FACILITY, MANAGER_A, MANAGER_B, _half_remembered, _scenario, _Stripe, _World

CREATOR = _signed_up(uid="u_second_creator")
WORKSPACE = billing_workspace.personal_workspace_id(CREATOR)


def _two(found):
    return [(item["account_id"], item["count"]) for item in found]


# ---------------------------------------------------------------------------------------------------------------------
# Case 1: both paid
# ---------------------------------------------------------------------------------------------------------------------
def test_two_sessions_of_one_account_both_paid_store_two_plans_and_support_is_told(monkeypatch):
    async def check(w):
        other = (await w.press(MANAGER_B, "starter_barn")).json()["session_id"]
        assert (await _half_remembered(w, other)).deleted_count == 1
        mine = (await w.press(MANAGER_A, "starter_barn")).json()["session_id"]
        assert sorted(w.stripe.open_ones()) == sorted([other, mine])
        w.stripe.pay(other)
        w.stripe.pay(mine)                                   # both paid, seconds apart
        w.stripe.complete_on_expire = True                   # as Stripe answers an expire of a session already paid
        await w.webhook(mine)
        assert await S.accounts_with_two_plans_in_force(w.db) == []          # one plan stored so far
        await w.webhook(other)
        rows = await w.db.subscriptions.find({"barn_id": FACILITY}, {"_id": 0}).to_list(length=None)
        assert sorted(row["stripe_subscription_id"] for row in rows) == sorted([f"sub_{mine}", f"sub_{other}"])
        assert {row["status"] for row in rows} == {"trialing"}               # neither was cancelled
        found = await S.accounts_with_two_plans_in_force(w.db)
        assert _two(found) == [(FACILITY, 2)]
        assert found[0]["since"] == max(row["created_at"] for row in rows) == found[0]["latest"]
    _scenario(check, monkeypatch)


def test_the_read_is_of_the_stripe_plans_in_force_through_its_index(monkeypatch):
    """Lead and independent review, 15 Nov 2026: an indexed read, not a walk of every subscription on each load of
    the alerts. Startup makes the index the query is written for, and MongoDB answers the query through it."""
    import inspect
    assert S.TWO_PLANS_INDEX == [("status", 1), ("stripe_subscription_id", 1), ("barn_id", 1)]
    source = inspect.getsource(lifespan)
    # In a step of its own: a failure to make it costs speed, never a start (independent re-review, 15 Nov 2026).
    assert ('            try:\n                await _ensure_index_on_keys(\n'
            '                    db.subscriptions, [("status", 1), ("stripe_subscription_id", 1), ("barn_id", 1)])\n'
            '            except Exception:\n                logger.exception("two-plans alert index creation failed') in source

    async def check(w):
        await lifespan._ensure_index_on_keys(w.db.subscriptions, S.TWO_PLANS_INDEX)
        await lifespan._ensure_index_on_keys(w.db.subscriptions, S.TWO_PLANS_INDEX)      # a second start: a no-op
        names = [name for name, info in (await w.db.subscriptions.index_information()).items()
                 if [tuple(key) for key in info["key"]] == S.TWO_PLANS_INDEX]
        assert len(names) == 1
        await w.db.subscriptions.insert_many(
            [{"id": f"free_{n}", "barn_id": f"acct_{n}", "status": "active", "plan_tier_code": "free"} for n in range(40)]
            + [{"id": f"ended_{n}", "barn_id": f"acct_{n}", "status": "canceled", "plan_tier_code": "starter_barn",
                "stripe_subscription_id": f"sub_ended_{n}"} for n in range(40)]
            + [{"id": "sub_live", "barn_id": "acct_live", "status": "trialing", "plan_tier_code": "starter_barn",
                "stripe_subscription_id": "sub_live"}])
        plan = await w.db.subscriptions.find(S.TWO_PLANS_QUERY).explain()
        assert "IXSCAN" in str(plan["queryPlanner"]["winningPlan"]) and "COLLSCAN" not in str(plan["queryPlanner"]["winningPlan"])
        stats = (await w.db.command("explain", {"find": "subscriptions", "filter": S.TWO_PLANS_QUERY},
                                    verbosity="executionStats"))["executionStats"]
        assert (stats["nReturned"], stats["totalDocsExamined"]) == (1, 1)      # the free and the ended rows are not read
        assert await S.accounts_with_two_plans_in_force(w.db) == []
    _scenario(check, monkeypatch)


def test_a_failed_creator_lookup_never_costs_the_barns_own_sessions_their_expiry(monkeypatch):
    """Independent review, 15 Nov 2026: the lookup of the barn's creator was read inside the call that expires the
    barn's other sessions, so its failure left them payable."""
    async def broken(db, barn_id):
        raise ConnectionError("barns unreadable")
    monkeypatch.setattr(H, "_creators_own_account", broken)

    async def check(w):
        other = (await w.press(MANAGER_B, "starter_barn")).json()["session_id"]
        assert (await _half_remembered(w, other)).deleted_count == 1
        mine = (await w.press(MANAGER_A, "starter_barn")).json()["session_id"]
        w.stripe.pay(mine)
        await w.webhook(mine)
        assert w.stripe.sessions[other]["status"] == "expired" and w.stripe.open_ones() == []
    _scenario(check, monkeypatch)


def test_one_plan_and_an_ended_one_are_not_two_plans(monkeypatch):
    async def check(w):
        first = (await w.press(MANAGER_A, "starter_barn")).json()["session_id"]
        w.stripe.pay(first)
        await w.webhook(first)
        assert await S.accounts_with_two_plans_in_force(w.db) == []
        status, _ = await H.process_event(w.db, {
            "id": "evt_first_ended", "type": "customer.subscription.deleted",
            "data": {"object": {"id": f"sub_{first}", "status": "canceled", "items": {"data": [{}]},
                                "customer": w.stripe.sessions[first]["params"]["customer"],
                                "metadata": w.stripe.sessions[first]["params"]["metadata"]}}})
        assert status == 200
        again = (await w.press(MANAGER_A, "starter_barn")).json()["session_id"]
        w.stripe.pay(again)
        await w.webhook(again)
        assert await w.db.subscriptions.count_documents({"barn_id": FACILITY}) == 2
        assert await S.accounts_with_two_plans_in_force(w.db) == []
    _scenario(check, monkeypatch)


def test_support_is_shown_an_account_with_two_paid_plans_in_force(client, isolated_app_database):
    """The alert, through the admin route. Rows as the webhook writer stores them. A billing admin sees it; no Stripe
    id is shown, as nowhere in the admin portal; it ends by itself when one plan ends."""
    from core.auth import hash_pwd
    from privileged_session_support import establish_privileged_session

    db = isolated_app_database
    admin_id = "plat_two_plans_alert"
    db.users.insert_one({"id": admin_id, "email": f"{admin_id}@example.com", "full_name": "Platform", "role": "admin",
                         "platform_role": "billing_admin", "barn_id": None, "password_hash": hash_pwd("securepass1"),
                         "email_verified": True})
    token = establish_privileged_session(db, admin_id)

    def listed():
        alerts = client.get("/api/admin/portal/alerts", headers={"Authorization": f"Bearer {token}"}).json()
        items = alerts.get("items", alerts) if isinstance(alerts, dict) else alerts
        return [a for a in items if a["key"] == "two_paid_plans_in_force"]

    def plan(name, account, hour, **over):
        db.subscriptions.insert_one({
            "id": name, "stripe_subscription_id": name, "stripe_customer_id": f"cus_{account}", "barn_id": account,
            "status": "active", "plan_tier_code": "starter_barn", "created_at": f"2026-11-15T{hour:02d}:00:00+00:00",
            **over})

    assert listed() == []
    plan("sub_two_a", "barn_two", 1)
    plan("sub_alone", "barn_alone", 2)
    assert listed() == []                                              # one plan each
    plan("sub_two_b", "barn_two", 3, status="trialing")
    alerts = listed()
    assert len(alerts) == 1
    alert = alerts[0]
    assert (alert["severity"], alert["facility_id"], alert["count"]) == ("critical", "barn_two", 2)
    assert (alert["oldest_at"], alert["newest_at"]) == ("2026-11-15T03:00:00+00:00",) * 2    # since the second
    assert alert["drill_in"]["kind"] == "subscription"
    assert "sub_two_" not in str(alert) and "cus_" not in str(alert)
    first_ref = alert["alert_ref"]
    # What is not a second paid Stripe plan in force, each beside one that is: nothing more is listed.
    plan("sub_free", "barn_alone", 4, plan_tier_code="free")
    plan("sub_comped", "barn_alone", 5, billing_provider="comped")              # comped, though it carries a Stripe id
    plan("sub_ended", "barn_alone", 6, status="canceled")
    plan("sub_incomplete", "barn_alone", 7, status="incomplete")
    db.subscriptions.insert_one({"id": "store_row", "barn_id": "barn_alone", "status": "active",
                                 "plan_tier_code": "starter_barn", "billing_provider": "apple",
                                 "created_at": "2026-11-15T08:00:00+00:00"})
    # One odd row must not take the alerts away, or be counted.
    for n, odd in enumerate(({"barn_id": 7}, {"plan_tier_code": 7}, {"status": 7}, {"barn_id": ""})):
        plan(f"sub_odd_{n}", "barn_alone", 9, **odd)
    assert [(a["facility_id"], a["count"]) for a in listed()] == [("barn_two", 2)]
    # A third plan is counted; past due is still in force; the newest is when the last was stored.
    plan("sub_two_c", "barn_two", 10, status="past_due")
    alert = listed()[0]
    assert (alert["count"], alert["oldest_at"], alert["newest_at"]) == (
        3, "2026-11-15T03:00:00+00:00", "2026-11-15T10:00:00+00:00")
    assert alert["alert_ref"] != first_ref                  # other plans: another alert, as its reference says
    # A plan stored with no status, or an empty one, is in force, as checkout reads it.
    plan("sub_two_d", "barn_two", 11)
    db.subscriptions.update_one({"id": "sub_two_d"}, {"$unset": {"status": ""}})
    assert listed()[0]["count"] == 4
    db.subscriptions.update_one({"id": "sub_two_d"}, {"$set": {"status": ""}})
    assert listed()[0]["count"] == 4
    db.subscriptions.delete_one({"id": "sub_two_d"})
    # It ends by itself: down to one plan in force, nothing is listed.
    db.subscriptions.update_many({"id": {"$in": ["sub_two_a", "sub_two_c"]}}, {"$set": {"status": "canceled"}})
    assert listed() == []


# ---------------------------------------------------------------------------------------------------------------------
# Case 2, and the moved plan: a barn its creator made by sign-up
# ---------------------------------------------------------------------------------------------------------------------
def _barn_scenario(check, monkeypatch):
    """The checkout and barn-access routers over one database, with the stand-in Stripe that keeps its sessions."""
    stripe = _Stripe()
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_second_plan")
    monkeypatch.setenv("APP_BASE_URL", "http://localhost:3000")
    monkeypatch.setattr(S, "stripe_client", lambda *_a, **_k: stripe)
    monkeypatch.setattr(H, "stripe_client", lambda *_a, **_k: stripe)
    monkeypatch.setattr(H, "_retrieve_stripe_subscription", lambda sid: {
        "id": sid, "status": "trialing", "items": {"data": [{}]},
        "metadata": stripe.sessions[sid[len("sub_"):]]["params"]["metadata"]})

    async def run():
        mongo = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = mongo[f"{os.environ.get('DB_NAME', 'equinesync_test')}_secondplan_{uuid.uuid4().hex[:8]}"]
        await db.users.insert_one(dict(CREATOR))
        await db.plans.insert_many([{**tier, "active": True, "stripe_price_id_monthly": f"price_{tier['tier_code']}",
                                     "stripe_price_id_annual": f"price_{tier['tier_code']}_annual"}
                                    for tier in S.PLAN_CATALOG if tier["tier_code"] in S.SUBSCRIBABLE_TIERS])
        world = _World(None, db, stripe)
        world.actor = CREATOR

        async def current():
            return await db.users.find_one({"id": world.actor["id"]}, {"_id": 0})
        app = FastAPI()
        app.include_router(S.build_router(db=db, get_current_user=current), prefix="/api")
        app.include_router(B.build_router(db=db, get_current_user=current), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                world.c = client
                await check(world)
        finally:
            await mongo.drop_database(db.name)
            mongo.close()
    asyncio.run(run())


async def _create_barn(w):
    w.actor = CREATOR
    created = await w.c.post("/api/barn-access/create", json={"name": "Oak Hill", "facility_type": "boarding"})
    assert created.status_code == 201, created.text
    return created.json()["barn"]["id"]


async def _manager_of(w, barn_id):
    """Another manager of the barn, as an accepted invite leaves them."""
    manager = {"id": "u_second_manager", "role": "barn_manager", "barn_id": barn_id, "workspace": "barn",
               "minor_status": "adult", "email": "second.manager@example.test"}
    await w.db.users.insert_one(dict(manager))
    return manager


async def _opened(w, person, tier):
    pressed = await w.press(person, tier)
    assert pressed.status_code == 200, pressed.text
    return pressed.json()["session_id"]


def test_the_creators_own_barn_plan_session_is_expired_when_a_plan_lands_on_the_barn(monkeypatch):
    async def check(w):
        old = await _opened(w, CREATOR, "starter_barn")                 # on their own workspace, before the barn exists
        assert (await w.memory("account", WORKSPACE))["session_id"] == old
        barn_id = await _create_barn(w)
        manager = await _manager_of(w, barn_id)
        bought = await _opened(w, manager, "advanced_barn")             # the barn has no plan: a session is opened
        assert sorted(w.stripe.open_ones()) == sorted([old, bought])
        w.stripe.pay(bought)
        await w.webhook(bought)
        assert (await w.db.subscriptions.find_one({"stripe_subscription_id": f"sub_{bought}"}))["barn_id"] == barn_id
        # The creator's old session can no longer be paid into a plan their own workspace is billed for.
        assert w.stripe.sessions[old]["status"] == "expired" and w.stripe.open_ones() == []
        assert await w.memory("account", WORKSPACE) is None and await w.memory("person", CREATOR["id"]) is None
    _barn_scenario(check, monkeypatch)


def test_a_session_for_a_plan_of_the_creators_own_is_left_alone(monkeypatch):
    """A trainer plan of their own is not a second barn plan: it bills their own workspace for what it is."""
    async def check(w):
        barn_id = await _create_barn(w)
        own = await _opened(w, {**CREATOR, "barn_id": barn_id}, "trainer_no_lesson")
        assert (await w.memory("account", WORKSPACE))["session_id"] == own
        manager = await _manager_of(w, barn_id)
        bought = await _opened(w, manager, "starter_barn")
        w.stripe.pay(bought)
        await w.webhook(bought)
        assert w.stripe.sessions[own]["status"] == "open" and w.stripe.open_ones() == [own]
        assert (await w.memory("account", WORKSPACE))["session_id"] == own
    _barn_scenario(check, monkeypatch)


def test_a_barn_made_another_way_names_no_creator(monkeypatch):
    """Only a barn its creator made by sign-up has an own workspace to look in: the facility of the other tests, made
    by hand, expires its own sessions and no one else's."""
    async def check(w):
        assert await H._creators_own_account(w.db, FACILITY) is None
        assert await H._creators_own_account(w.db, WORKSPACE) is None
        assert await H._creators_own_account(w.db, None) is None
        barn_id = await _create_barn(w)
        assert await H._creators_own_account(w.db, barn_id) == WORKSPACE
        # A barn whose record names a creator but was not made by sign-up: nobody's workspace is touched.
        await w.db.barns.update_one({"id": barn_id}, {"$set": {"source": "admin_made"}})
        assert await H._creators_own_account(w.db, barn_id) is None
    _barn_scenario(check, monkeypatch)


def test_a_plan_bought_before_the_barn_existed_expires_the_session_opened_on_the_barn_meanwhile(monkeypatch):
    """#1514's own case, with the move: the creator pays for a barn plan on their own workspace, creates the barn,
    and another manager opens a Checkout on the barn before the first plan's event arrives. The plan is stored on
    the workspace, moves to the barn, and the manager's session is expired: it would have been a second plan."""
    async def check(w):
        first = await _opened(w, CREATOR, "starter_barn")
        barn_id = await _create_barn(w)
        manager = await _manager_of(w, barn_id)
        meanwhile = await _opened(w, manager, "starter_barn")
        assert sorted(w.stripe.open_ones()) == sorted([first, meanwhile])
        w.stripe.pay(first)
        await w.webhook(first)
        stored = await w.db.subscriptions.find_one({"stripe_subscription_id": f"sub_{first}"}, {"_id": 0})
        assert (stored["barn_id"], stored["moved_from_account_id"]) == (barn_id, WORKSPACE)     # it moved
        assert w.stripe.sessions[meanwhile]["status"] == "expired" and w.stripe.open_ones() == []
        assert await w.memory("account", barn_id) is None and await w.memory("person", manager["id"]) is None
        assert await S.accounts_with_two_plans_in_force(w.db) == []
    _barn_scenario(check, monkeypatch)


# ---------------------------------------------------------------------------------------------------------------------
# The plan-left-behind alert lists a plan that bills
# ---------------------------------------------------------------------------------------------------------------------
def test_a_plan_left_behind_is_listed_only_while_it_is_in_force():
    """Its words say the buyer may be paying. A plan still incomplete, unpaid or paused bills nothing; it is listed
    from the moment it comes into force, the row being judged as it is read."""
    def row(status):
        return {"plan_tier_code": "starter_barn", "status": status,
                barn_plan.LEFT_FIELD: {"reason": "barn_already_has_a_plan", "barn_id": "barn_x", "at": "2026-11-15"}}
    assert [status for status in ("trialing", "active", "past_due", None, " Active ") if barn_plan.left_now(row(status))] == [
        "trialing", "active", "past_due", None, " Active "]
    assert not any(barn_plan.left_now(row(status)) for status in ("incomplete", "unpaid", "paused", "canceled"))
    assert barn_plan.LEFT_LISTED < barn_plan.MOVES          # the mark is still written for all a move would move

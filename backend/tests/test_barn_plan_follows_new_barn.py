"""A barn plan bought before the barn exists belongs to the barn once it is created (core/barn_plan.py).

Lead, 13 Nov 2026. A public sign-up starts in a private workspace. A barn owner who pays for a barn plan there and
then creates their barn (POST /barn-access/create) got a new barn id, while the subscription, its Stripe customer and
the entitlements stayed on the private workspace: the barn they had paid for read as unpaid. The same happened when
the barn was created first and Stripe's checkout.session.completed arrived after it.

Real routers and MongoDB (a replica set: the move is a transaction). Every plan is bought through the real checkout
route and delivered to the real webhook writer; the barn is created through the real barn-access route; only the
Stripe client is a stand-in. The acting person is read from the database on every request, as get_current_user does,
because creating a barn rewrites their row.
"""
from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timedelta

import httpx
import motor.motor_asyncio
import pytest
from fastapi import FastAPI
from pymongo.errors import CollectionInvalid, OperationFailure, PyMongoError

from core import barn_joining as bj
from core import barn_plan, billing_workspace, comped_plans, paywall_gate
from core import transition_editor_commands as te
from core import store_subscription_events as store_events
from core import store_subscriptions as stores
from core.subscription_payment_ledger import COLLECTION as LEDGER
from routes import barn_joining as B
from routes import store_subscriptions_webhook as SW
from routes import subscriptions as S
from routes import subscriptions_webhook_handlers as H

ORIGIN = {"origin_url": "http://localhost:3000"}
OWNER = "u_barnowner"


class _Stripe:
    def __init__(self):
        self.sessions = []
        outer = self

        class _Customers:
            def create(self, params=None, **_):
                return {"id": f"cus_{uuid.uuid4().hex[:10]}"}

        class _CheckoutSessions:
            def create(self, params=None, **_):
                outer.sessions.append(params)
                return {"id": f"cs_{uuid.uuid4().hex[:8]}", "url": "https://stripe.test/checkout"}

        class _NS:
            pass
        self.v1 = _NS()
        self.v1.customers = _Customers()
        self.v1.checkout = _NS()
        self.v1.checkout.sessions = _CheckoutSessions()


def _signed_up(uid=OWNER, role="barn_owner", plan="starter_barn"):
    """The row POST /auth/signup stores for a public sign-up who chose a paid plan (routes/auth.py)."""
    person = {"id": uid, "role": role, "role_status": "active", "email": f"{uid}@example.test",
              "full_name": "Barn Owner", "minor_status": "adult", "signup_source": "marketplace",
              "workspace": "private", "membership_tier": plan, "subscription_plan_code": plan,
              "subscription_status": "pending_payment"}
    person["barn_id"] = billing_workspace.personal_workspace_id(person)
    return person


class _World:
    def __init__(self, client, db, stripe, held, person):
        self.c, self.db, self.stripe, self.held, self.person = client, db, stripe, held, person
        self.workspace = billing_workspace.personal_workspace_id(person)

    async def user(self):
        return await self.db.users.find_one({"id": self.person["id"]}, {"_id": 0})

    async def start_checkout(self, tier="starter_barn"):
        """The real checkout route: returns what Stripe was asked for, and the subscription id Stripe would make."""
        bought = await self.c.post("/api/subscriptions/checkout",
                                   json={"plan_tier_code": tier, "billing_cycle": "monthly", **ORIGIN})
        assert bought.status_code == 200, bought.text
        return self.stripe.sessions[-1], f"sub_{uuid.uuid4().hex[:10]}"

    async def event(self, kind, obj, event_id=None):
        return await H.process_event(self.db, {"id": event_id or f"evt_{uuid.uuid4().hex[:10]}", "type": kind,
                                               "data": {"object": obj}})

    async def checkout_completed(self, params, sub_id, status="trialing"):
        self.held[sub_id] = {"status": status, "metadata": params["metadata"]}
        code, _ = await self.event("checkout.session.completed", {
            "mode": "subscription", "subscription": sub_id, "customer": params["customer"],
            "metadata": params["metadata"]})
        assert code == 200
        return sub_id

    async def subscription_event(self, kind, params, sub_id, status):
        """Stripe's own view of the subscription: its metadata still names the account the session was opened on."""
        self.held[sub_id] = {"status": status, "metadata": params["metadata"]}
        code, _ = await self.event(kind, {"id": sub_id, "status": status, "customer": params["customer"],
                                          "metadata": params["metadata"], "items": {"data": [{}]}})
        assert code == 200

    async def invoice_paid(self, params, sub_id, invoice_id, amount=6999):
        code, _ = await self.event("invoice.paid", {
            "id": invoice_id, "subscription": sub_id, "customer": params["customer"], "amount_paid": amount,
            "amount_due": amount, "currency": "usd", "status": "paid", "payment_intent": f"pi_{invoice_id}",
            "status_transitions": {"paid_at": 1763000000}})
        assert code == 200

    async def buy(self, tier="starter_barn", status="trialing"):
        params, sub_id = await self.start_checkout(tier)
        await self.checkout_completed(params, sub_id, status)
        return params, sub_id

    async def create_barn(self, name="Oak Hill"):
        created = await self.c.post("/api/barn-access/create", json={"name": name, "facility_type": "boarding"})
        assert created.status_code == 201, created.text
        return created.json()["barn"]["id"]

    async def me(self, **params):
        return (await self.c.get("/api/subscriptions/me", params=params)).json()

    async def facts(self, sub_id, barn_id):
        """Where the plan is, as each reader sees it."""
        mine, barn = await self.me(), await self.db.barns.find_one({"id": barn_id}, {"_id": 0}) or {}
        own = await self.db.barns.find_one({"id": self.workspace}, {"_id": 0}) or {}
        stored = await self.db.subscriptions.find_one({"stripe_subscription_id": sub_id}, {"_id": 0}) or {}
        return {"plan's account": stored.get("barn_id"), "page shows": (mine.get("subscription") or {}).get("plan_tier_code"),
                "page's account": mine.get("barn_id"), "barn points at": barn.get("subscription_id"),
                "barn's customer": barn.get("stripe_customer_id"), "barn's plan code": barn.get("subscription_tier_code"),
                "barn has entitlements": bool(barn.get("subscription_entitlements")),
                "own account points at": own.get("subscription_id"), "own account's customer": own.get("stripe_customer_id")}

    def on_the_barn(self, sub_id, barn_id, customer, tier="starter_barn"):
        return {"plan's account": barn_id, "page shows": tier, "page's account": barn_id, "barn points at": sub_id,
                "barn's customer": customer, "barn's plan code": tier, "barn has entitlements": True,
                "own account points at": None, "own account's customer": None}


def _scenario(check, monkeypatch, person=None):
    stripe, held = _Stripe(), {}
    person = person or _signed_up()
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_barn_plan")
    monkeypatch.setenv("APP_BASE_URL", "http://localhost:3000")
    monkeypatch.setattr(S, "stripe_client", lambda *_a, **_k: stripe)
    monkeypatch.setattr(H, "_retrieve_stripe_subscription", lambda sid: {
        "id": sid, "status": held[sid]["status"], "items": {"data": [{}]}, "metadata": held[sid]["metadata"]})

    async def run():
        mongo = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = mongo[f"{os.environ.get('DB_NAME', 'equinesync_test')}_barnplan_{uuid.uuid4().hex[:8]}"]
        await db.users.insert_one(dict(person))
        await db.plans.insert_many([{**tier, "active": True, "stripe_price_id_monthly": f"price_{tier['tier_code']}"}
                                    for tier in S.PLAN_CATALOG if tier["tier_code"] in S.SUBSCRIBABLE_TIERS])

        async def current():
            return await db.users.find_one({"id": person["id"]}, {"_id": 0})
        app = FastAPI()
        app.include_router(S.build_router(db=db, get_current_user=current), prefix="/api")
        app.include_router(B.build_router(db=db, get_current_user=current), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                await check(_World(client, db, stripe, held, person))
        finally:
            await mongo.drop_database(db.name)
            mongo.close()
    asyncio.run(run())


# ---------------------------------------------------------------------------------------------------------------------
# Both orders
# ---------------------------------------------------------------------------------------------------------------------
def test_a_barn_plan_bought_before_the_barn_exists_is_the_new_barns_plan(monkeypatch):
    async def check(w):
        params, sub_id = await w.buy()
        # Before the barn exists the plan is on the person's own workspace, which is the barn they manage.
        before = await w.me()
        assert before["barn_id"] == w.workspace and before["subscription"]["plan_tier_code"] == "starter_barn"
        barn_id = await w.create_barn()
        person = await w.user()
        assert (person["barn_id"], person["role"], person["workspace"]) == (barn_id, "barn_manager", "barn")
        assert await w.facts(sub_id, barn_id) == w.on_the_barn(sub_id, barn_id, params["customer"])
        # One plan, in one place: the workspace they left no longer shows it as a plan of their own.
        assert (await w.me(scope="own"))["subscription"] is None
    _scenario(check, monkeypatch)


def test_a_barn_created_before_the_checkout_webhook_arrives_still_gets_its_plan(monkeypatch):
    """Stripe returns the person to the app before checkout.session.completed reaches us. The session names their own
    workspace, which they may still bill, so the webhook files the plan there; the same rule then moves it."""
    async def check(w):
        params, sub_id = await w.start_checkout()
        barn_id = await w.create_barn()
        assert (await w.me())["subscription"] is None          # nothing has arrived yet
        await w.checkout_completed(params, sub_id)
        assert await w.facts(sub_id, barn_id) == w.on_the_barn(sub_id, barn_id, params["customer"])
    _scenario(check, monkeypatch)


def test_customer_subscription_created_arriving_first_and_after_the_barn_is_settled_too(monkeypatch):
    async def check(w):
        params, sub_id = await w.start_checkout()
        barn_id = await w.create_barn()
        await w.subscription_event("customer.subscription.created", params, sub_id, "trialing")
        assert (await w.facts(sub_id, barn_id))["plan's account"] == barn_id
        await w.checkout_completed(params, sub_id)              # the late session event is a replay now
        assert await w.facts(sub_id, barn_id) == w.on_the_barn(sub_id, barn_id, params["customer"])
    _scenario(check, monkeypatch)


def test_a_second_call_changes_nothing(monkeypatch):
    async def check(w):
        params, sub_id = await w.buy()
        await w.create_barn()
        first = await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}, {"_id": 0})
        again = await barn_plan.settle(w.db, OWNER)
        assert again["moved"] == [] and again["refiled"] == [] and again["left"] == []
        assert await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}, {"_id": 0}) == first
        assert await w.db.audit_log.count_documents({"action": barn_plan.AUDIT_ACTION}) == 1
    _scenario(check, monkeypatch)


def test_two_calls_at_once_move_it_once(monkeypatch):
    """The webhook's call and barn creation's can overlap. Whichever commits first moves it; the other finds nothing."""
    async def check(w):
        params, sub_id = await w.start_checkout()
        barn_id = await w.create_barn()
        # The plan lands on the workspace with no settle after it, as if the webhook's own call had not run yet.
        w.held[sub_id] = {"status": "trialing", "metadata": params["metadata"]}
        await H._h_checkout_session_completed(w.db, {"data": {"object": {
            "mode": "subscription", "subscription": sub_id, "customer": params["customer"], "metadata": params["metadata"]}}})
        assert (await w.facts(sub_id, barn_id))["plan's account"] == w.workspace
        outcomes = await asyncio.gather(*[barn_plan.settle(w.db, OWNER) for _ in range(4)])
        assert sum(len(outcome["moved"]) for outcome in outcomes) == 1
        assert await w.facts(sub_id, barn_id) == w.on_the_barn(sub_id, barn_id, params["customer"])
        assert await w.db.audit_log.count_documents({"action": barn_plan.AUDIT_ACTION}) == 1
    _scenario(check, monkeypatch)


def test_two_calls_that_both_find_the_move_unaudited_write_one_audit_row(monkeypatch):
    """A webhook and barn creation can both reach the audit step for one move, each having read it as unaudited.
    The row is claimed in one write before the audit row is written, so one of them audits it. The calls are held
    at that point by a gate, not by timing: the first to reach the audit writer waits until the other has finished
    or has reached it too."""
    async def check(w):
        from core import audit
        _params, sub_id = await w.buy()
        await w.create_barn()
        row = {"stripe_subscription_id": sub_id}
        await w.db.audit_log.delete_many({"action": barn_plan.AUDIT_ACTION})
        await w.db.subscriptions.update_one(row, {"$set": {"plan_move_audited_at": None},
                                                  "$unset": {"plan_move_audit_claimed_at": ""}})
        real, reached, go = audit.record_required, [], asyncio.Event()

        async def gated(**kwargs):
            reached.append(1)
            if len(reached) == 1:
                await asyncio.wait_for(go.wait(), 10)
            else:
                go.set()
            return await real(**kwargs)

        async def call():
            try:
                await barn_plan.after_commit(w.db, {"owner_user_id": OWNER, "moved": []})
            finally:
                go.set()
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(audit, "record_required", gated)
            await asyncio.gather(call(), call())
        assert len(reached) == 1
        assert await w.db.audit_log.count_documents({"action": barn_plan.AUDIT_ACTION}) == 1
        assert (await w.db.subscriptions.find_one(row))["plan_move_audited_at"]
    _scenario(check, monkeypatch)


# ---------------------------------------------------------------------------------------------------------------------
# Which statuses, which plans, which barn
# ---------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("status", sorted(barn_plan.MOVES))
def test_a_plan_that_is_or_can_still_be_in_force_moves(monkeypatch, status):
    async def check(w):
        params, sub_id = await w.buy(status=status)
        barn_id = await w.create_barn()
        assert (await w.facts(sub_id, barn_id))["plan's account"] == barn_id
    _scenario(check, monkeypatch)


@pytest.mark.parametrize("status", sorted(barn_plan.STAYS))
def test_an_ended_plan_stays_on_the_account_it_ended_on(monkeypatch, status):
    async def check(w):
        params, sub_id = await w.buy(status=status)
        barn_id = await w.create_barn()
        facts = await w.facts(sub_id, barn_id)
        assert facts["plan's account"] == w.workspace and facts["barn points at"] is None
        assert facts["own account's customer"] == params["customer"]
    _scenario(check, monkeypatch)


def test_every_stripe_status_is_judged():
    """A status this rule has never heard of must not be moved or left by accident: name it in one set or the other."""
    stripe_statuses = {"incomplete", "incomplete_expired", "trialing", "active", "past_due", "canceled", "unpaid", "paused"}
    assert barn_plan.MOVES | barn_plan.STAYS == stripe_statuses and not barn_plan.MOVES & barn_plan.STAYS


def test_a_plan_incomplete_when_the_barn_is_created_and_active_minutes_later_is_the_barns(monkeypatch):
    """Lead, 13 Nov 2026: the handlers keep a row on its stored account, so one left behind while incomplete would be
    stranded when it turned active."""
    async def check(w):
        params, sub_id = await w.start_checkout()
        await w.subscription_event("customer.subscription.created", params, sub_id, "incomplete")
        assert (await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}))["barn_id"] == w.workspace
        barn_id = await w.create_barn()
        await w.subscription_event("customer.subscription.updated", params, sub_id, "active")
        facts = await w.facts(sub_id, barn_id)
        assert facts == w.on_the_barn(sub_id, barn_id, facts["barn's customer"])
        assert (await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}))["status"] == "active"
    _scenario(check, monkeypatch)


@pytest.mark.parametrize("role, tier", [("trainer", "trainer_no_lesson"), ("trainer", "trainer_lesson_15"),
                                        ("horse_owner", "individual_owner")])
def test_a_persons_own_plan_never_moves_to_a_barn_they_create(monkeypatch, role, tier):
    """A trainer or owner plan is the person's, not the barn's. Whether such a barn needs a barn plan is the founder's."""
    async def check(w):
        params, sub_id = await w.buy(tier)
        barn_id = await w.create_barn()
        facts = await w.facts(sub_id, barn_id)
        assert facts["plan's account"] == w.workspace and facts["barn points at"] is None
        assert (await w.me(scope="own"))["subscription"]["plan_tier_code"] == tier
        assert await w.db.audit_log.count_documents({"action": barn_plan.AUDIT_ACTION}) == 0
    _scenario(check, monkeypatch, _signed_up(role=role, plan=tier))


def test_someone_who_joins_another_persons_barn_keeps_their_plan_and_that_barn_is_untouched(monkeypatch):
    """The barn they joined is not theirs: nothing moves, as a member or as a manager of it."""
    async def check(w):
        params, sub_id = await w.buy()
        await w.db.barns.insert_one({"id": "barn_theirs", "name": "Someone Else's", "status": "active",
                                     "created_by": "u_other", "source": "self_serve_signup"})
        for role in ("trainer", "barn_manager"):
            await w.db.users.update_one({"id": OWNER}, {"$set": {"barn_id": "barn_theirs", "role": role, "workspace": "barn"}})
            outcome = await barn_plan.settle(w.db, OWNER)
            assert outcome["moved"] == [] and outcome["left"] == [], role
            assert (await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}))["barn_id"] == w.workspace
            theirs = await w.db.barns.find_one({"id": "barn_theirs"}, {"_id": 0})
            assert "subscription_id" not in theirs and "stripe_customer_id" not in theirs
        assert (await w.me(scope="own"))["subscription"]["plan_tier_code"] == "starter_barn"   # still theirs to cancel
    _scenario(check, monkeypatch)


def test_the_barn_is_the_one_they_created_and_manage_now(monkeypatch):
    async def check(w):
        barn_id = await w.create_barn()
        person = await w.user()
        assert await barn_plan.created_barn_id(w.db, person) == barn_id
        # Created it, but no longer manages it; or manages it, but it is not on record as theirs.
        assert await barn_plan.created_barn_id(w.db, {**person, "role": "trainer"}) is None
        assert await barn_plan.created_barn_id(w.db, {**person, "workspace": "private"}) is None
        assert await barn_plan.created_barn_id(w.db, {**person, "barn_id": w.workspace}) is None
        await w.db.barns.update_one({"id": barn_id}, {"$set": {"created_by": "u_other"}})
        assert await barn_plan.created_barn_id(w.db, person) is None
    _scenario(check, monkeypatch)


def test_a_person_back_in_a_private_workspace_after_their_barn_cannot_create_a_second(monkeypatch):
    """So "the barn they created" is one barn. Creating makes them its manager (core/barn_joining.py), a manager is
    not among the roles that may create one, and nothing gives the old role back."""
    async def check(w):
        barn_id = await w.create_barn()
        await w.db.users.update_one({"id": OWNER}, {"$set": {"barn_id": w.workspace, "workspace": "private",
                                                             "previous_workspace_id": barn_id}})   # as ending staff does
        again = await w.c.post("/api/barn-access/create", json={"name": "Second"})
        assert again.status_code == 403, again.text
    _scenario(check, monkeypatch)


def test_only_the_plan_this_person_bought_and_their_workspace_points_at_moves(monkeypatch):
    """Two rows that look like a barn plan on their workspace and are not theirs to move: one bought by someone
    else, and one of their own that the workspace does not point at."""
    async def check(w):
        params, sub_id = await w.buy()
        await w.db.subscriptions.insert_many([
            {"id": "sub_someone_elses", "stripe_subscription_id": "sub_someone_elses", "barn_id": w.workspace,
             "owner_user_id": "u_other", "status": "active", "plan_tier_code": "starter_barn"},
            {"id": "sub_not_pointed_at", "stripe_subscription_id": "sub_not_pointed_at", "barn_id": w.workspace,
             "owner_user_id": OWNER, "status": "active", "plan_tier_code": "advanced_barn"}])
        barn_id = await w.create_barn()
        where = {row["id"]: row["barn_id"] async for row in w.db.subscriptions.find({}, {"_id": 0, "id": 1, "barn_id": 1})}
        assert where == {sub_id: barn_id, "sub_someone_elses": w.workspace, "sub_not_pointed_at": w.workspace}
        assert (await w.db.barns.find_one({"id": barn_id}))["subscription_id"] == sub_id
        left = (await barn_plan.settle(w.db, OWNER))["left"]
        assert left == [{"subscription_id": "sub_not_pointed_at", "reason": "workspace_points_elsewhere"}]
    _scenario(check, monkeypatch)


def test_a_plan_the_creations_transaction_did_not_see_is_moved_by_the_call_after_its_commit(monkeypatch):
    """The overlap, made deterministic: the webhook stored the plan while the creation was committing, so the
    creation's snapshot had no row to move and the webhook's own call saw no barn yet. The call barn creation makes
    after its commit is what settles it."""
    async def check(w):
        params, sub_id = await w.buy()
        real, calls = barn_plan._settle_in, []

        async def blind_inside_the_creation(db, owner_user_id, session):
            calls.append(owner_user_id)
            if len(calls) == 1:
                return {"owner_user_id": owner_user_id, "moved": [], "left": []}   # its snapshot predates the row
            return await real(db, owner_user_id, session)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(barn_plan, "_settle_in", blind_inside_the_creation)
            barn_id = await w.create_barn()
        # The creation's blind pass, the call after its commit that moves the plan, and that call's own second look.
        assert len(calls) == 3
        assert await w.facts(sub_id, barn_id) == w.on_the_barn(sub_id, barn_id, params["customer"])
    _scenario(check, monkeypatch)


def test_a_barn_that_already_points_at_another_plan_is_left_as_it_is(monkeypatch):
    async def check(w):
        params, sub_id = await w.start_checkout()
        barn_id = await w.create_barn()
        await w.db.barns.update_one({"id": barn_id}, {"$set": {"subscription_id": "sub_already_here"}})
        await w.checkout_completed(params, sub_id)
        facts = await w.facts(sub_id, barn_id)
        assert facts["plan's account"] == w.workspace and facts["barn points at"] == "sub_already_here"
        assert (await barn_plan.settle(w.db, OWNER))["left"] == [{"subscription_id": sub_id, "reason": "barn_already_has_a_plan"}]
    _scenario(check, monkeypatch)


async def _left_behind(w):
    """A plan in force on the person's own account that the move leaves there: the barn points at another plan."""
    params, sub_id = await w.start_checkout()
    barn_id = await w.create_barn()
    await w.db.barns.update_one({"id": barn_id}, {"$set": {"subscription_id": "sub_already_here"}})
    await w.checkout_completed(params, sub_id)
    return sub_id, barn_id


def test_a_plan_in_force_that_a_move_leaves_behind_is_marked_and_the_mark_goes_when_it_moves(monkeypatch):
    """The lead's review of #1466, 15 Nov 2026. What a move left behind was returned to its caller and stored
    nowhere: someone paying for a barn plan their barn does not have (it has another) reached no one. The plan's row
    says why it was left and since when; the admin alert reads that. Said once: a repeat keeps the first time."""
    async def check(w):
        sub_id, barn_id = await _left_behind(w)
        left = (await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}))[barn_plan.LEFT_FIELD]
        assert (left["reason"], left["barn_id"]) == ("barn_already_has_a_plan", barn_id) and left["at"]
        await barn_plan.settle(w.db, OWNER)
        assert (await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}))[barn_plan.LEFT_FIELD] == left
        # The barn lets its other plan go: this one moves, and nothing is left to tell support.
        await w.db.barns.update_one({"id": barn_id}, {"$set": {"subscription_id": None}})
        assert [m["to_account_id"] for m in (await barn_plan.settle(w.db, OWNER))["moved"]] == [barn_id]
        row = await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id})
        assert row["barn_id"] == barn_id and barn_plan.LEFT_FIELD not in row
    _scenario(check, monkeypatch)


def test_a_plan_left_behind_that_then_ends_is_no_longer_marked(monkeypatch):
    """An ended plan stays on the account it ended on, and bills nobody: nothing for support to do. The end arrives
    as Stripe sends it, and that event runs no move for an account nothing ever moved off (independent review,
    15 Nov 2026: the mark stayed, and the alert with it)."""
    async def check(w):
        sub_id, barn_id = await _left_behind(w)
        params = {"customer": (await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}))["stripe_customer_id"],
                  "metadata": {"barn_id": w.workspace, "owner_user_id": OWNER, "plan_tier_code": "starter_barn"}}
        await w.subscription_event("customer.subscription.deleted", params, sub_id, "canceled")
        row = await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id})
        assert (row["barn_id"], row["status"]) == (w.workspace, "canceled") and barn_plan.LEFT_FIELD not in row
    _scenario(check, monkeypatch)


def test_a_plan_left_behind_that_an_update_ends_is_no_longer_marked(monkeypatch):
    """The other way a plan ends: an update that says so. That event does run the move, which finds the plan ended
    and clears the mark as it leaves the plan where it ended."""
    async def check(w):
        sub_id, barn_id = await _left_behind(w)
        params = {"customer": (await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}))["stripe_customer_id"],
                  "metadata": {"barn_id": w.workspace, "owner_user_id": OWNER, "plan_tier_code": "starter_barn"}}
        await w.subscription_event("customer.subscription.updated", params, sub_id, "incomplete_expired")
        row = await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id})
        assert (row["barn_id"], row["status"]) == (w.workspace, "incomplete_expired") and barn_plan.LEFT_FIELD not in row
    _scenario(check, monkeypatch)


def test_a_plan_left_behind_that_is_changed_to_a_plan_of_the_persons_own_is_no_longer_marked(monkeypatch):
    """A change of plan to one that is not a barn's leaves nothing to move. The next call says so."""
    async def check(w):
        sub_id, barn_id = await _left_behind(w)
        await w.db.subscriptions.update_one({"stripe_subscription_id": sub_id}, {"$set": {"plan_tier_code": "individual_owner"}})
        await barn_plan.settle(w.db, OWNER)
        assert barn_plan.LEFT_FIELD not in await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id})
    _scenario(check, monkeypatch)


def test_support_is_shown_each_plan_a_move_left_behind_and_why(client, isolated_app_database):
    """The alert, through the admin route: one for each plan left, of the kind that says why, naming the barn it
    was not moved to. A billing admin sees them. No Stripe id is shown, as nowhere in the admin portal."""
    from core.auth import hash_pwd
    from privileged_session_support import establish_privileged_session

    db = isolated_app_database
    admin_id = "plat_plan_left_alert"
    db.users.insert_one({"id": admin_id, "email": f"{admin_id}@example.com", "full_name": "Platform", "role": "admin",
                         "platform_role": "billing_admin", "barn_id": None, "password_hash": hash_pwd("securepass1"),
                         "email_verified": True})
    token = establish_privileged_session(db, admin_id)

    def listed():
        alerts = client.get("/api/admin/portal/alerts", headers={"Authorization": f"Bearer {token}"}).json()
        items = alerts.get("items", alerts) if isinstance(alerts, dict) else alerts
        return sorted((a for a in items if a["key"] in barn_plan.LEFT_ALERT_KEYS.values()), key=lambda a: a["key"])

    assert listed() == []
    for n, reason in enumerate(sorted(barn_plan.LEFT_ALERT_KEYS)):
        db.subscriptions.insert_one({
            "id": f"sub_left_{n}", "stripe_subscription_id": f"sub_left_{n}", "barn_id": f"acct_left_{n}",
            "status": "active", "plan_tier_code": "starter_barn",
            barn_plan.LEFT_FIELD: {"reason": reason, "barn_id": f"barn_left_{n}", "at": f"2026-11-15T0{n}:00:00+00:00"}})
    db.subscriptions.insert_one({"id": "sub_not_left", "stripe_subscription_id": "sub_not_left", "barn_id": "acct_fine",
                                 "status": "active", "plan_tier_code": "starter_barn"})
    alerts = listed()
    assert sorted(a["key"] for a in alerts) == sorted(barn_plan.LEFT_ALERT_KEYS.values()) and len(alerts) == 4
    for alert in alerts:
        reason = next(r for r, key in barn_plan.LEFT_ALERT_KEYS.items() if key == alert["key"])
        n = sorted(barn_plan.LEFT_ALERT_KEYS).index(reason)
        assert (alert["severity"], alert["facility_id"], alert["count"]) == ("warning", f"barn_left_{n}", 1)
        assert alert["oldest_at"] == alert["newest_at"] == f"2026-11-15T0{n}:00:00+00:00"
        assert alert["drill_in"]["kind"] == "subscription" and f"sub_left_{n}" not in str(alert)
    # A mark is only as good as the row is now: an ended plan, or one that is no longer a barn's, is not listed even
    # if nothing has come to clear its mark (independent review, 15 Nov 2026).
    db.subscriptions.update_one({"id": "sub_left_0"}, {"$set": {"status": "canceled"}})
    db.subscriptions.update_one({"id": "sub_left_1"}, {"$set": {"plan_tier_code": "individual_owner"}})
    assert sorted(a["facility_id"] for a in listed()) == ["barn_left_2", "barn_left_3"]
    # Read as the move reads a row: one with no status recorded is in force there, and a tier is a tier whatever
    # its capitals. Both are still listed.
    db.subscriptions.update_one({"id": "sub_left_2"}, {"$unset": {"status": ""}})
    db.subscriptions.update_one({"id": "sub_left_3"}, {"$set": {"plan_tier_code": " Starter_Barn "}})
    assert sorted(a["facility_id"] for a in listed()) == ["barn_left_2", "barn_left_3"]
    # One odd row must not take every alert away: fields of another type (an import, a hand edit) are simply not
    # listed, and the rest still are (independent review, 15 Nov 2026).
    for n, odd in enumerate(({"plan_tier_code": 7}, {"status": 7}, {barn_plan.LEFT_FIELD: [{"reason": "barn_already_has_a_plan"}]})):
        db.subscriptions.insert_one({"id": f"sub_odd_{n}", "stripe_subscription_id": f"sub_odd_{n}", "barn_id": f"acct_odd_{n}",
                                     "status": "active", "plan_tier_code": "starter_barn",
                                     barn_plan.LEFT_FIELD: {"reason": "barn_already_has_a_plan", "barn_id": f"barn_odd_{n}",
                                                            "at": "2026-11-14T00:00:00+00:00"}, **odd})
    assert sorted(a["facility_id"] for a in listed()) == ["barn_left_2", "barn_left_3"]
    assert not any(barn_plan.left_now(row) for row in ({}, {barn_plan.LEFT_FIELD: "x"}, {barn_plan.LEFT_FIELD: {"reason": ""}}))
    # The same for a mark whose own fields are of another type (fourth independent review, 15 Nov 2026). A reason
    # that is a list matches the query (MongoDB looks inside arrays) and would be used as a key: not listed. A barn
    # that is not text is listed without one, so the alert is still shown.
    reason = sorted(barn_plan.LEFT_ALERT_KEYS)[0]
    db.subscriptions.insert_one({"id": "sub_odd_reason", "stripe_subscription_id": "sub_odd_reason", "barn_id": "acct_odd_r",
                                 "status": "active", "plan_tier_code": "starter_barn",
                                 barn_plan.LEFT_FIELD: {"reason": [reason], "barn_id": "barn_odd_r", "at": "2026-11-14T00:00:00+00:00"}})
    db.subscriptions.insert_one({"id": "sub_odd_barn", "stripe_subscription_id": "sub_odd_barn", "barn_id": "acct_odd_b",
                                 "status": "active", "plan_tier_code": "starter_barn",
                                 barn_plan.LEFT_FIELD: {"reason": reason, "barn_id": {"not": "text"}, "at": "2026-11-14T00:00:00+00:00"}})
    shown = listed()
    assert sorted(str(a["facility_id"]) for a in shown) == ["None", "barn_left_2", "barn_left_3"]
    assert [a["key"] for a in shown if a["facility_id"] is None] == [barn_plan.LEFT_ALERT_KEYS[reason]]
    db.subscriptions.delete_many({"id": {"$in": ["sub_odd_reason", "sub_odd_barn"]}})
    # Eligibility before the cap (CodeRabbit, 15 Nov 2026). 501 older marks on plans changed to a tier that is not a
    # barn's filled the page of 500 before any was judged, and the live ones behind them were never shown.
    db.subscriptions.insert_many([{
        "id": f"sub_stale_{n}", "stripe_subscription_id": f"sub_stale_{n}", "barn_id": f"acct_stale_{n}", "status": "active",
        "plan_tier_code": "individual_owner",
        barn_plan.LEFT_FIELD: {"reason": reason, "barn_id": f"barn_stale_{n}", "at": "2026-11-01T00:00:00+00:00"}} for n in range(501)])
    assert sorted(a["facility_id"] for a in listed()) == ["barn_left_2", "barn_left_3"]
    db.subscriptions.delete_many({"id": {"$regex": "^sub_stale_"}})
    # An end the query does not know by its spelling is still an end: the row is read as the move reads it.
    db.subscriptions.update_one({"id": "sub_left_2"}, {"$set": {"status": " Canceled "}})
    assert sorted(a["facility_id"] for a in listed()) == ["barn_left_3"]
    db.subscriptions.update_many({}, {"$unset": {barn_plan.LEFT_FIELD: ""}})
    assert listed() == []


# ---------------------------------------------------------------------------------------------------------------------
# Money rows keep where they came from
# ---------------------------------------------------------------------------------------------------------------------
def test_payments_invoices_and_ledger_facts_follow_the_plan_and_say_where_they_came_from(monkeypatch):
    async def check(w):
        params, sub_id = await w.buy(status="active")
        await w.invoice_paid(params, sub_id, "in_first")
        assert await paywall_gate._ever_paid(w.db, w.workspace) is True
        barn_id = await w.create_barn()
        came_from = {"moved_from_account_id": w.workspace}
        for collection, key in ((w.db.subscription_invoices, "barn_id"), (w.db.payments, "barn_id"), (w.db[LEDGER], "account_id")):
            rows = await collection.find({}, {"_id": 0}).to_list(length=20)
            assert rows and all(row[key] == barn_id for row in rows), (collection.name, rows)
            assert all(row["moved_from_account_id"] == w.workspace and row["moved_at"] for row in rows), collection.name
        stored = await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}, {"_id": 0})
        assert {k: stored[k] for k in came_from} == came_from and stored["moved_at"] and stored["plan_move_audited_at"]
        # "Has this account ever paid" follows the money.
        assert await paywall_gate._ever_paid(w.db, barn_id) is True
        assert await paywall_gate._ever_paid(w.db, w.workspace) is False
        # One audit row: the subscription, both accounts and the counts.
        audits = await w.db.audit_log.find({"action": barn_plan.AUDIT_ACTION}, {"_id": 0}).to_list(length=5)
        assert len(audits) == 1 and audits[0]["resource_id"] == sub_id and audits[0]["barn_id"] == barn_id
        assert audits[0]["metadata"]["from_account_id"] == w.workspace and audits[0]["metadata"]["to_account_id"] == barn_id
        assert audits[0]["metadata"]["rows_moved"] == {"invoices": 1, "payments": 1, "ledger_facts": 1}
    _scenario(check, monkeypatch)


def test_replayed_and_later_stripe_events_after_the_move_record_nothing_twice_and_move_nothing_back(monkeypatch):
    """Stripe's own metadata still names the old account. Every handler takes the stored row's account over it."""
    async def check(w):
        params, sub_id = await w.buy(status="active")
        await w.invoice_paid(params, sub_id, "in_first")
        barn_id = await w.create_barn()
        settled = w.on_the_barn(sub_id, barn_id, params["customer"])
        facts_before = await w.db[LEDGER].count_documents({})
        assert params["metadata"]["barn_id"] == w.workspace       # what Stripe will keep sending
        # Replays of what already arrived.
        await w.checkout_completed(params, sub_id, "active")
        await w.invoice_paid(params, sub_id, "in_first")
        assert await w.facts(sub_id, barn_id) == settled
        assert await w.db[LEDGER].count_documents({}) == facts_before
        assert await w.db[LEDGER].count_documents({"account_id": w.workspace}) == 0
        # Later events, one per handler that resolves an account.
        await w.subscription_event("customer.subscription.created", params, sub_id, "active")
        await w.subscription_event("customer.subscription.updated", params, sub_id, "past_due")
        await w.subscription_event("customer.subscription.trial_will_end", params, sub_id, "past_due")
        await w.invoice_paid(params, sub_id, "in_second")
        assert await w.facts(sub_id, barn_id) == settled
        second = await w.db.subscription_invoices.find_one({"stripe_invoice_id": "in_second"}, {"_id": 0})
        payment = await w.db.payments.find_one({"stripe_invoice_id": "in_second"}, {"_id": 0})
        assert second["barn_id"] == barn_id and payment["barn_id"] == barn_id
        assert "moved_from_account_id" not in second             # recorded on the barn; it was never anywhere else
        assert await w.db.subscription_invoices.count_documents({"barn_id": w.workspace}) == 0
        assert await w.db.audit_log.count_documents({"action": barn_plan.AUDIT_ACTION}) == 1
        # And the plan ending is the barn's plan ending.
        await w.subscription_event("customer.subscription.deleted", params, sub_id, "canceled")
        ended = await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}, {"_id": 0})
        assert ended["barn_id"] == barn_id and ended["status"] == "canceled"
        assert (await w.db.barns.find_one({"id": barn_id}))["subscription_id"] is None
    _scenario(check, monkeypatch)


def test_a_move_whose_audit_row_was_never_written_is_audited_by_the_next_call(monkeypatch):
    async def check(w):
        from core import audit
        params, sub_id = await w.buy()

        async def down(**_kwargs):
            raise audit.AuditUnavailable(barn_plan.AUDIT_ACTION)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(audit, "record_required", down)
            barn_id = await w.create_barn()                      # the creation itself does not fail
        assert (await w.facts(sub_id, barn_id))["plan's account"] == barn_id
        assert await w.db.audit_log.count_documents({"action": barn_plan.AUDIT_ACTION}) == 0
        await w.subscription_event("customer.subscription.updated", params, sub_id, "active")
        audits = await w.db.audit_log.find({"action": barn_plan.AUDIT_ACTION}, {"_id": 0}).to_list(length=5)
        assert len(audits) == 1 and audits[0]["metadata"]["to_account_id"] == barn_id
    _scenario(check, monkeypatch)


# ---------------------------------------------------------------------------------------------------------------------
# A writer working from a read made before the move (independent review, 13 Nov 2026)
# ---------------------------------------------------------------------------------------------------------------------
def test_an_update_handled_from_a_row_read_before_the_move_does_not_strand_the_plan(monkeypatch):
    """customer.subscription.updated reads the row, the barn's creation commits the move, and the handler then
    writes the account it read back onto the row. The barn points at a plan whose row says the old account, and
    every later event would follow the row. The handler's own settle puts it back."""
    async def check(w):
        params, sub_id = await w.buy()
        before_the_move = await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}, {"_id": 0})
        barn_id = await w.create_barn()
        settled = w.on_the_barn(sub_id, barn_id, params["customer"])
        assert await w.facts(sub_id, barn_id) == settled

        async def stale(_db, _subscription_id):
            return dict(before_the_move)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(H, "_resolve_subscription_local", stale)
            await w.subscription_event("customer.subscription.updated", params, sub_id, "active")
        assert await w.facts(sub_id, barn_id) == settled
        assert (await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}))["status"] == "active"
    _scenario(check, monkeypatch)


def test_an_account_pointer_set_again_from_an_older_read_is_cleared(monkeypatch):
    """A replayed checkout.session.completed that read the row before the move repairs "its" account's pointer:
    the plan is then pointed at by two accounts, and shows as the barn's plan and as a plan of their own."""
    async def check(w):
        params, sub_id = await w.buy()
        barn_id = await w.create_barn()
        await w.db.barns.update_one({"id": w.workspace}, {"$set": {"subscription_id": sub_id,
                                                                  "stripe_customer_id": params["customer"]}})
        assert (await w.me(scope="own"))["subscription"] is None      # the resolver's own check already holds
        outcome = await barn_plan.settle(w.db, OWNER)
        assert outcome["moved"] == [] and [r["account_fields_cleared"] for r in outcome["refiled"]] == [
            ["stripe_customer_id", "subscription_entitlements", "subscription_id", "subscription_tier_code"]]
        assert (await barn_plan.settle(w.db, OWNER))["refiled"] == []      # put right once
        assert await w.facts(sub_id, barn_id) == w.on_the_barn(sub_id, barn_id, params["customer"])
    _scenario(check, monkeypatch)


def test_an_invoice_filed_on_the_old_account_just_after_the_move_goes_with_the_plan(monkeypatch):
    """invoice.paid resolves its account from the subscription row. Resolved before the move and written after it,
    the invoice, its payment and its paid fact land on the account the plan has left. Nothing else re-files them,
    so the event that filed them does."""
    async def check(w):
        params, sub_id = await w.buy(status="active")
        barn_id = await w.create_barn()

        async def read_before_the_move(_db, _invoice):
            return w.workspace
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(H, "_resolve_invoice_barn", read_before_the_move)
            await w.invoice_paid(params, sub_id, "in_late")
        for collection, key in ((w.db.subscription_invoices, "barn_id"), (w.db.payments, "barn_id"), (w.db[LEDGER], "account_id")):
            rows = await collection.find({}, {"_id": 0}).to_list(length=10)
            assert rows and all(row[key] == barn_id and row["moved_from_account_id"] == w.workspace for row in rows), collection.name
        assert await paywall_gate._ever_paid(w.db, barn_id) is True
    _scenario(check, monkeypatch)


def test_a_plan_that_went_unpaid_before_the_barn_existed_moves_as_the_plan_the_account_let_go(monkeypatch):
    """An unpaid plan has its account's pointer cleared and is remembered as the last one it let go (the webhook's
    own rule). It is still that account's barn plan: left behind, it would be stranded when the card is fixed."""
    async def check(w):
        params, sub_id = await w.buy(status="active")
        await w.subscription_event("customer.subscription.updated", params, sub_id, "unpaid")
        own = await w.db.barns.find_one({"id": w.workspace}, {"_id": 0})
        assert own["subscription_id"] is None and own["last_inactive_subscription_id"] == sub_id
        barn_id = await w.create_barn()
        row = await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}, {"_id": 0})
        barn = await w.db.barns.find_one({"id": barn_id}, {"_id": 0})
        assert (row["barn_id"], row["status"]) == (barn_id, "unpaid")
        assert barn.get("subscription_id") is None and barn["last_inactive_subscription_id"] == sub_id
        assert barn["stripe_customer_id"] == params["customer"]
        own = await w.db.barns.find_one({"id": w.workspace}, {"_id": 0})
        assert "last_inactive_subscription_id" not in own and "stripe_customer_id" not in own
        # Paid again: the event is the barn's.
        await w.subscription_event("customer.subscription.updated", params, sub_id, "active")
        assert (await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}))["barn_id"] == barn_id
    _scenario(check, monkeypatch)


def test_a_dispute_recorded_before_the_barn_existed_follows_the_plan(monkeypatch):
    """A dispute fact names no subscription or invoice, only the payment. Left on the old account, the barn would
    read as a membership paid without disruption."""
    async def check(w):
        params, sub_id = await w.buy(status="active")
        await w.invoice_paid(params, sub_id, "in_first")
        code, _ = await w.event("charge.dispute.created", {
            "id": "dp_1", "object": "dispute", "payment_intent": "pi_in_first", "amount": 6999,
            "status": "needs_response", "reason": "fraudulent"})
        assert code == 200
        disputed = await w.db[LEDGER].find_one({"refs.stripe_dispute_id": "dp_1"}, {"_id": 0})
        assert disputed["account_id"] == w.workspace and disputed["refs"]["stripe_payment_intent_id"] == "pi_in_first"
        barn_id = await w.create_barn()
        facts = await w.db[LEDGER].find({}, {"_id": 0}).to_list(length=10)
        assert len(facts) >= 2 and all(f["account_id"] == barn_id for f in facts), facts
    _scenario(check, monkeypatch)


def test_a_settle_that_fails_in_the_webhook_is_retried_by_stripes_replay(monkeypatch):
    async def check(w):
        from fastapi import HTTPException
        params, sub_id = await w.start_checkout()
        barn_id = await w.create_barn()
        w.held[sub_id] = {"status": "trialing", "metadata": params["metadata"]}
        event = {"mode": "subscription", "subscription": sub_id, "customer": params["customer"], "metadata": params["metadata"]}
        real, failed = barn_plan.settle, []

        async def fails_once(db, owner_user_id, **kwargs):
            if not failed:
                failed.append(True)
                raise ConnectionError("the store did not answer")
            return await real(db, owner_user_id, **kwargs)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(barn_plan, "settle", fails_once)
            with pytest.raises(HTTPException) as refused:
                await w.event("checkout.session.completed", event, event_id="evt_same")
            assert refused.value.status_code == 502
            assert (await w.facts(sub_id, barn_id))["plan's account"] == w.workspace     # stored, not yet moved
            code, _ = await w.event("checkout.session.completed", event, event_id="evt_same")
        assert code == 200
        assert await w.facts(sub_id, barn_id) == w.on_the_barn(sub_id, barn_id, params["customer"])
    _scenario(check, monkeypatch)


def test_a_failed_payment_redelivered_after_its_re_file_failed_is_counted_once(monkeypatch):
    """CodeRabbit on #1466, 14 Nov 2026. After a handler files what it read, the webhook puts it with the plan if the
    plan has moved; a failure there answers 502 and Stripe sends the event again. The handler had already counted
    the failed payment, and counted it again on the redelivery: one failed attempt read as two on the invoice
    (admins read that count). An attempt is counted once, by its event; the next failed attempt is another event."""
    async def check(w):
        from fastapi import HTTPException
        params, sub_id = await w.buy(status="active")
        failed_payment = {"id": "in_failed", "subscription": sub_id, "customer": params["customer"], "amount_due": 6999,
                          "currency": "usd", "status": "open"}
        real, failed = barn_plan.settle_for_account, []

        async def fails_once(db, account_id):
            if not failed:
                failed.append(True)
                raise ConnectionError("the store did not answer")
            return await real(db, account_id)

        async def counted():
            return (await w.db.subscription_invoices.find_one({"stripe_invoice_id": "in_failed"}))["payment_failure_count"]
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(barn_plan, "settle_for_account", fails_once)
            with pytest.raises(HTTPException) as refused:
                await w.event("invoice.payment_failed", failed_payment, event_id="evt_failed_1")
            assert refused.value.status_code == 502 and await counted() == 1
            code, _ = await w.event("invoice.payment_failed", failed_payment, event_id="evt_failed_1")
        assert code == 200 and await counted() == 1
        code, _ = await w.event("invoice.payment_failed", failed_payment, event_id="evt_failed_2")
        assert code == 200 and await counted() == 2
    _scenario(check, monkeypatch)


def test_a_commit_mongodb_could_not_confirm_is_judged_by_where_the_person_is(monkeypatch):
    async def check(w):
        from pymongo.errors import PyMongoError
        params, sub_id = await w.buy()
        real = barn_plan._in_transaction

        async def committed_but_unconfirmed(db, work):
            await real(db, work)
            raise PyMongoError("no answer to the commit", error_labels=["UnknownTransactionCommitResult"])
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(barn_plan, "_in_transaction", committed_but_unconfirmed)
            created = await w.c.post("/api/barn-access/create", json={"name": "Oak Hill"})
        assert created.status_code == 201, created.text
        barn_id = created.json()["barn"]["id"]
        assert await w.facts(sub_id, barn_id) == w.on_the_barn(sub_id, barn_id, params["customer"])
        assert await w.db.audit_log.count_documents({"action": barn_plan.AUDIT_ACTION}) == 1
        assert await w.db.account_memberships.count_documents({"user_id": OWNER, "barn_id": barn_id}) == 1
    _scenario(check, monkeypatch)


def _commits_then_raises(error):
    """A stand-in for the transaction wrapper: the transaction really commits, and then this error is raised."""
    real = barn_plan._in_transaction

    async def committed(db, work):
        await real(db, work)
        raise error
    return committed


async def _cannot_be_read(_db, _owner_user_id):
    raise ConnectionError("the store did not answer")


def test_an_unconfirmed_commit_whose_check_fails_too_is_still_unknown_never_nothing_was_saved(monkeypatch):
    """Independent review, 14 Nov 2026. MongoDB cannot confirm the commit, so the person's row is read to judge it,
    and that read fails in the same outage. Raised as the read's own failure it carried no "unknown" label, and
    the route answered 503 "nothing was saved" to a person who was in the barn with the plan moved."""
    async def check(w):
        _params, sub_id = await w.buy()
        unknown = PyMongoError("no answer to the commit", error_labels=["UnknownTransactionCommitResult"])
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(barn_plan, "_in_transaction", _commits_then_raises(unknown))
            patch.setattr(barn_plan, "where_the_person_is", _cannot_be_read)
            with pytest.raises(PyMongoError) as raised:
                await w.c.post("/api/barn-access/create", json={"name": "Oak Hill"})
        assert raised.value is unknown
        person = await w.user()
        assert person["workspace"] == "barn"                      # it had committed
        assert (await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}))["barn_id"] == person["barn_id"]
    _scenario(check, monkeypatch)


@pytest.mark.parametrize("readable", [True, False], ids=["the row shows them in the barn", "the row cannot be read"])
def test_a_commit_that_landed_behind_an_unlabelled_error_is_never_called_nothing_was_saved(monkeypatch, readable):
    """Not every failed commit says of itself that it is unknown (a write-concern error with a code the driver does
    not label, for one). The plain route has no marker to judge by, so it reads the person's row: in the barn, or
    unreadable, the original failure is raised. Only a row that shows them still in their private workspace is
    "nothing was saved"."""
    async def check(w):
        await w.buy()
        unlabelled = OperationFailure("waiting for replication timed out", code=100)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(barn_plan, "_in_transaction", _commits_then_raises(unlabelled))
            if not readable:
                patch.setattr(barn_plan, "where_the_person_is", _cannot_be_read)
            with pytest.raises(OperationFailure) as raised:
                await w.c.post("/api/barn-access/create", json={"name": "Oak Hill"})
        assert raised.value is unlabelled
        assert (await w.user())["workspace"] == "barn"
    _scenario(check, monkeypatch)


def test_a_failed_creation_whose_check_cannot_be_read_is_not_called_nothing_was_saved(monkeypatch):
    """The other side of the same rule: the transaction did fail, but the read that would show it cannot be made.
    The original failure is raised; 503 is said only on what the row shows."""
    async def check(w):
        await w.buy()

        async def fails(*_args, **_kwargs):
            raise RuntimeError("the store failed before the commit")
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(barn_plan, "_settle_in", fails)
            patch.setattr(barn_plan, "where_the_person_is", _cannot_be_read)
            with pytest.raises(RuntimeError):
                await w.c.post("/api/barn-access/create", json={"name": "Oak Hill"})
        assert (await w.user())["workspace"] == "private"
    _scenario(check, monkeypatch)


def test_the_old_accounts_mirrors_are_removed_even_when_the_first_attempt_failed(monkeypatch):
    """The mirrors and the audit row hang on one mark, so a failure between them is finished by the next call."""
    async def check(w):
        from core import subscription_records
        params, sub_id = await w.buy()
        assert await w.db.account_subscriptions.count_documents({"account_id": w.workspace}) == 1
        real, down = subscription_records.sync_account_subscription_by_id, [True]

        async def fails_while_down(db, **kwargs):
            if down:
                raise ConnectionError("the store did not answer")
            return await real(db, **kwargs)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(subscription_records, "sync_account_subscription_by_id", fails_while_down)
            patch.setattr(barn_plan, "FINISH_WAITS", (0.01, 0.01))
            barn_id = await w.create_barn()                       # the creation does not fail, whatever its tries did
            assert await w.db.audit_log.count_documents({"action": barn_plan.AUDIT_ACTION}) == 0
            down.clear()
            await w.subscription_event("customer.subscription.updated", params, sub_id, "active")
        assert await w.db.account_subscriptions.count_documents({"account_id": w.workspace}) == 0
        assert await w.db.account_subscriptions.count_documents({"account_id": barn_id}) == 1
        assert await w.db.audit_log.count_documents({"action": barn_plan.AUDIT_ACTION}) == 1
    _scenario(check, monkeypatch)


def test_a_follow_up_that_fails_once_is_tried_again_at_once_with_no_plan_event(monkeypatch):
    """CodeRabbit on #1466, 14 Nov 2026. The follow-up of a barn creation (the mirrors, the audit) that failed was
    left to "the next plan event". A comped plan has none: one failed read left the barn's mirrors and the audit of
    its move undone for good. It is tried again where it failed."""
    async def check(w):
        from core import subscription_records
        old_id = comped_plans.comp_id(w.workspace)
        await w.db.subscriptions.insert_one({"id": old_id, "stripe_subscription_id": None, "barn_id": w.workspace,
                                             "owner_user_id": OWNER, "status": "active", "plan_tier_code": "starter_barn",
                                             "billing_provider": "comped", "entitlements_snapshot": {"horse_limit": 20}})
        await w.db.barns.insert_one({"id": w.workspace, "subscription_id": old_id, "owner_user_id": OWNER})
        real, failed = subscription_records.sync_account_subscription_by_id, []

        async def fails_once(db, **kwargs):
            if not failed:
                failed.append(True)
                raise ConnectionError("the store did not answer")
            return await real(db, **kwargs)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(subscription_records, "sync_account_subscription_by_id", fails_once)
            patch.setattr(barn_plan, "FINISH_WAITS", (0.01, 0.01), raising=False)
            barn_id = await w.create_barn()
        assert failed                                                    # it did fail once
        assert await w.db.account_subscriptions.count_documents({"account_id": barn_id}) == 1
        assert await w.db.audit_log.count_documents({"action": barn_plan.AUDIT_ACTION}) == 1
        assert not (await w.db.subscriptions.find_one({"id": comped_plans.comp_id(barn_id)})).get("plan_mirrors_stale")
    _scenario(check, monkeypatch)


# ---------------------------------------------------------------------------------------------------------------------
# Second independent review, 13 Nov 2026
# ---------------------------------------------------------------------------------------------------------------------
async def _own_money_rows(w, invoice="in_own", intent="pi_own", subscription=None):
    """Money rows on the person's own account that are NOT the barn plan's: their own plan's, or none in particular."""
    await w.db.subscription_invoices.insert_one({"stripe_invoice_id": invoice, "barn_id": w.workspace, "subscription_id": subscription})
    await w.db.payments.insert_one({"id": intent, "stripe_payment_intent_id": intent, "barn_id": w.workspace,
                                    "subscription_id": subscription, "stripe_invoice_id": invoice, "status": "succeeded"})
    await w.db[LEDGER].insert_one({"_id": f"stripe:paid:{invoice}", "account_id": w.workspace, "source": "stripe",
                                   "kind": "paid", "refs": {"stripe_invoice_id": invoice}})


async def _still_on_their_own_account(w):
    return (await w.db.subscription_invoices.count_documents({"barn_id": w.workspace}),
            await w.db.payments.count_documents({"barn_id": w.workspace}),
            await w.db[LEDGER].count_documents({"account_id": w.workspace}))


async def _a_comped_barn_plan(w):
    """A comped barn plan on the person's own account, its id made from that account as the grant route makes it."""
    row = comped_plans.comp_row(barn_id=w.workspace, owner_user_id=OWNER, tier="starter_barn",
                                snapshot={"horse_limit": 20}, admin={"id": "sa-1", "platform_role": "super_admin"},
                                reason="pilot", now="2026-11-01T00:00:00+00:00")
    await w.db.subscriptions.insert_one(dict(row))
    await w.db.barns.insert_one({"id": w.workspace, "subscription_id": row["id"], "owner_user_id": OWNER})
    return row["id"]


def test_a_comp_granted_to_the_person_after_their_comped_plan_moved_does_not_take_the_barns_plan(monkeypatch):
    """The lead's review, 15 Nov 2026. A comp row's id is made from its account. The move kept it, so the row on the
    barn still carried the id made from the person's own account. The next comp granted to that account looks its
    row up by that id, found the barn's, and wrote it back: one row, pointed at by the barn and by the person's own
    account, and the barn's plan gone. Moved, the row takes the id made from the barn."""
    async def check(w):
        old_id = await _a_comped_barn_plan(w)
        barn_id = await w.create_barn()
        # A personal plan is comped to the same person afterwards, as POST /admin/billing/comps does it.
        workspace = await w.db.barns.find_one({"id": w.workspace})
        row = comped_plans.comp_row(barn_id=w.workspace, owner_user_id=OWNER, tier="individual_owner",
                                    snapshot={"horse_limit": 3}, admin={"id": "sa-1", "platform_role": "super_admin"},
                                    reason="a plan of their own", now="2026-11-15T00:00:00+00:00")
        assert row["id"] == old_id                                   # the id the moved row used to carry
        assert await comped_plans.apply_grant(w.db, target={"barn": workspace, "barn_id": w.workspace, "person": None}, row=row)
        barn = await w.db.barns.find_one({"id": barn_id}, {"_id": 0})
        own = await w.db.barns.find_one({"id": w.workspace}, {"_id": 0})
        assert barn["subscription_id"] == comped_plans.comp_id(barn_id) != own["subscription_id"] == old_id
        rows = {r["id"]: r for r in await w.db.subscriptions.find({}, {"_id": 0}).to_list(length=5)}
        assert set(rows) == {barn["subscription_id"], own["subscription_id"]}
        assert (rows[barn["subscription_id"]]["barn_id"], rows[barn["subscription_id"]]["plan_tier_code"]) == (barn_id, "starter_barn")
        assert (rows[old_id]["barn_id"], rows[old_id]["plan_tier_code"]) == (w.workspace, "individual_owner")
        assert barn["subscription_entitlements"] == {"horse_limit": 20}       # the barn kept its comp's limits
    _scenario(check, monkeypatch)


def test_a_comped_plan_is_left_where_it_is_when_the_barn_has_a_comp_record_of_its_own(monkeypatch):
    """The id made from the barn is taken: the barn has a comp record of its own. Nothing is merged or overwritten;
    the row on the person's account stays, and the reason is recorded."""
    async def check(w):
        await _a_comped_barn_plan(w)
        barn_id = await w.create_barn()
        barns = await w.db.subscriptions.find_one({"id": comped_plans.comp_id(barn_id)}, {"_id": 0})
        # A second comped barn plan appears on the person's own account, under that account's id.
        again = comped_plans.comp_row(barn_id=w.workspace, owner_user_id=OWNER, tier="advanced_barn",
                                      snapshot={"horse_limit": 60}, admin={"id": "sa-1", "platform_role": "super_admin"},
                                      reason="again", now="2026-11-15T00:00:00+00:00")
        await w.db.subscriptions.insert_one(dict(again))
        await w.db.barns.update_one({"id": w.workspace}, {"$set": {"subscription_id": again["id"]}})
        outcome = await barn_plan.settle(w.db, OWNER)
        assert outcome["moved"] == [] and {"subscription_id": again["id"], "reason": "barn_has_its_own_comped_plan"} in outcome["left"]
        assert await w.db.subscriptions.find_one({"id": comped_plans.comp_id(barn_id)}, {"_id": 0}) == barns
        stays = await w.db.subscriptions.find_one({"id": again["id"]}, {"_id": 0})
        assert (stays["barn_id"], stays["plan_tier_code"]) == (w.workspace, "advanced_barn")
    _scenario(check, monkeypatch)


def test_a_comped_barn_plan_moves_and_takes_none_of_the_accounts_other_money_rows(monkeypatch):
    """A comped plan has no Stripe subscription id. Matching "no subscription id" would take every invoice, payment
    and paid fact on the account that names none, at the move and again on every later call."""
    async def check(w):
        old_id = comped_plans.comp_id(w.workspace)          # as the grant route makes it: from the account
        await w.db.subscriptions.insert_one({"id": old_id, "stripe_subscription_id": None, "barn_id": w.workspace,
                                             "owner_user_id": OWNER, "status": "active", "plan_tier_code": "starter_barn",
                                             "billing_provider": "comped", "entitlements_snapshot": {"horse_limit": 20}})
        # The account has a Stripe customer of its own, as any account that once opened a paid checkout does. It is
        # not the comped plan's: nobody is billed for that (lead's review, 14 Nov 2026).
        await w.db.barns.insert_one({"id": w.workspace, "subscription_id": old_id, "owner_user_id": OWNER,
                                     "stripe_customer_id": "cus_an_abandoned_checkout"})
        await _own_money_rows(w)
        barn_id = await w.create_barn()
        new_id = comped_plans.comp_id(barn_id)                # moved, the row takes the id made from the barn
        assert (await w.db.subscriptions.find_one({"id": new_id}))["barn_id"] == barn_id
        assert await w.db.subscriptions.find_one({"id": old_id}) is None
        barn = await w.db.barns.find_one({"id": barn_id}, {"_id": 0})
        assert barn["subscription_id"] == new_id and not barn.get("stripe_customer_id")
        assert (await w.db.barns.find_one({"id": w.workspace}))["stripe_customer_id"] == "cus_an_abandoned_checkout"
        assert await _still_on_their_own_account(w) == (1, 1, 1)
        await barn_plan.settle(w.db, OWNER)
        assert await _still_on_their_own_account(w) == (1, 1, 1)
    _scenario(check, monkeypatch)


def test_a_plan_change_landing_while_the_plan_moved_does_not_leave_the_old_limits_on_the_barn(monkeypatch):
    """CodeRabbit on #1466, 15 Nov 2026. A change of plan writes the new limits twice: on the plan's row, then on
    the account that holds it. The move can commit between the two. It gave the barn the limits it found on the old
    account, the OLD ones, and the second write then went to an account that no longer held the plan. The barn kept
    the old plan's limits for good. A barn that points at a plan has that plan's limits: the put-right pass writes
    them again from the row."""
    new_limits = {"horse_limit": 99, "staff_limit": 12}

    async def check(w):
        params, sub_id = await w.buy(status="active")
        old_limits = (await w.db.barns.find_one({"id": w.workspace}))["subscription_entitlements"]
        assert old_limits and old_limits != new_limits
        # The first of the two writes has landed; the second has not.
        await w.db.subscriptions.update_one({"stripe_subscription_id": sub_id}, {"$set": {"entitlements_snapshot": new_limits}})
        barn_id = await w.create_barn()
        barn = await w.db.barns.find_one({"id": barn_id}, {"_id": 0})
        assert barn["subscription_id"] == sub_id and barn["subscription_entitlements"] == new_limits
        # Done once: a later call finds nothing to put right.
        again = await barn_plan.settle(w.db, OWNER)
        assert again["moved"] == [] and again["refiled"] == []
    _scenario(check, monkeypatch)


def test_a_plan_with_no_limits_recorded_on_its_row_leaves_the_barns_limits_alone(monkeypatch):
    """An older row may carry no snapshot of its limits. The barn's limits are then all there is, and stay."""
    async def check(w):
        params, sub_id = await w.buy(status="active")
        old_limits = (await w.db.barns.find_one({"id": w.workspace}))["subscription_entitlements"]
        await w.db.subscriptions.update_one({"stripe_subscription_id": sub_id}, {"$unset": {"entitlements_snapshot": ""}})
        barn_id = await w.create_barn()
        assert (await w.db.barns.find_one({"id": barn_id}))["subscription_entitlements"] == old_limits
    _scenario(check, monkeypatch)


async def _the_one_move_audit(w):
    rows = await w.db.audit_log.find({"action": barn_plan.AUDIT_ACTION}, {"_id": 0}).to_list(length=5)
    assert len(rows) == 1, rows
    return rows[0]


def test_the_audit_of_a_comped_plans_move_says_what_moved_and_what_the_record_was_called(monkeypatch):
    """The lead's review of #1466, 15 Nov 2026. A comped plan's row takes a new id when it moves. The audit looked
    the move's counts up under the OLD name, so it recorded none, and it named only the new id: nothing said which
    record on the person's own account this had been."""
    async def check(w):
        old_id = comped_plans.comp_id(w.workspace)
        await w.db.subscriptions.insert_one({"id": old_id, "stripe_subscription_id": None, "barn_id": w.workspace,
                                             "owner_user_id": OWNER, "status": "active", "plan_tier_code": "starter_barn",
                                             "billing_provider": "comped", "entitlements_snapshot": {"horse_limit": 20}})
        await w.db.barns.insert_one({"id": w.workspace, "subscription_id": old_id, "owner_user_id": OWNER})
        barn_id = await w.create_barn()
        new_id = comped_plans.comp_id(barn_id)
        assert (await w.db.subscriptions.find_one({"id": new_id}))["moved_from_row_id"] == old_id
        audited = await _the_one_move_audit(w)
        assert audited["resource_id"] == new_id and audited["metadata"]["from_row_id"] == old_id
        assert audited["metadata"]["rows_moved"] == {"invoices": 0, "payments": 0, "ledger_facts": 0}
    _scenario(check, monkeypatch)


def test_the_audit_of_a_store_plans_move_says_what_moved_and_what_the_record_was_called(monkeypatch):
    """The same for a store-bought plan, whose row id is made from its account too. Its purchase fact moves with it,
    and the audit says so."""
    monkeypatch.setenv("APP_ENV", "test")

    async def check(w):
        code, body = await SW.process_store_event(w.db, _store_event("INITIAL_PURCHASE", 1763000000000))
        assert code == 200 and body["handled"], body
        old_id = stores.store_subscription_row_id(w.workspace)
        barn_id = await w.create_barn()
        new_id = stores.store_subscription_row_id(barn_id)
        assert (await w.db.subscriptions.find_one({"id": new_id}))["moved_from_row_id"] == old_id
        audited = await _the_one_move_audit(w)
        assert audited["resource_id"] == new_id and audited["metadata"]["from_row_id"] == old_id
        moved = audited["metadata"]["rows_moved"]
        assert moved and moved["ledger_facts"] == await w.db[LEDGER].count_documents({"account_id": barn_id}) >= 1
    _scenario(check, monkeypatch)


def test_the_audit_of_a_stripe_plans_move_names_no_earlier_record(monkeypatch):
    """A Stripe plan's row keeps its id when it moves: the audit names no earlier record, and the row carries none."""
    async def check(w):
        params, sub_id = await w.buy(status="active")
        barn_id = await w.create_barn()
        assert "moved_from_row_id" not in await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id})
        audited = await _the_one_move_audit(w)
        assert audited["resource_id"] == sub_id and audited["metadata"]["from_row_id"] is None
        assert audited["metadata"]["rows_moved"] is not None
    _scenario(check, monkeypatch)


def test_a_stripe_billed_plan_whose_row_names_no_customer_takes_the_accounts(monkeypatch):
    """The other side of the comped rule: a row Stripe bills is paid for by the account's customer when the row
    itself names none, and that customer goes to the barn with the plan."""
    async def check(w):
        params, sub_id = await w.buy(status="active")
        await w.db.subscriptions.update_one({"stripe_subscription_id": sub_id}, {"$unset": {"stripe_customer_id": ""}})
        assert (await w.db.barns.find_one({"id": w.workspace}))["stripe_customer_id"] == params["customer"]
        barn_id = await w.create_barn()
        assert (await w.db.barns.find_one({"id": barn_id}))["stripe_customer_id"] == params["customer"]
        assert "stripe_customer_id" not in await w.db.barns.find_one({"id": w.workspace})
    _scenario(check, monkeypatch)


def test_a_plan_of_their_own_bought_after_the_move_keeps_its_money_rows(monkeypatch):
    """The put-right pass runs for the life of a moved plan. It takes only what names that plan: the rows of a
    personal Stripe plan the person holds on their own account later are theirs."""
    async def check(w):
        params, sub_id = await w.buy(status="active")
        await w.create_barn()
        await _own_money_rows(w, subscription="sub_their_own_plan")
        outcome = await barn_plan.settle(w.db, OWNER)
        assert outcome["moved"] == [] and outcome["refiled"] == []
        assert await _still_on_their_own_account(w) == (1, 1, 1)
    _scenario(check, monkeypatch)


def test_a_store_plan_of_their_own_bought_after_the_move_keeps_its_facts(monkeypatch):
    """A store fact names no subscription, so each one records the plan it is for. Only the barn plan's follow."""
    monkeypatch.setenv("APP_ENV", "test")

    async def check(w):
        await SW.process_store_event(w.db, _store_event("INITIAL_PURCHASE", 1763000000000))
        barn_id = await w.create_barn()
        own = stores.store_product_id("individual_owner", "monthly")
        code, body = await SW.process_store_event(w.db, _store_event("INITIAL_PURCHASE", 1764000000000, product_id=own,
                                                                     transaction_id="GPA.own", entitlement_ids=["individual_owner"]))
        assert code == 200 and body["handled"], body
        code, _ = await SW.process_store_event(w.db, _store_event("RENEWAL", 1765600000000, transaction_id="GPA.2"))
        assert code == 200
        await barn_plan.settle(w.db, OWNER)
        on_own = await w.db[LEDGER].find({"account_id": w.workspace}, {"_id": 0}).to_list(length=10)
        on_barn = await w.db[LEDGER].find({"account_id": barn_id}, {"_id": 0}).to_list(length=10)
        assert [f["refs"]["plan_tier_code"] for f in on_own] == ["individual_owner"]
        assert sorted(f["refs"]["plan_tier_code"] for f in on_barn) == ["starter_barn", "starter_barn"]
        rows = {row["id"]: row["plan_tier_code"] async for row in w.db.subscriptions.find({}, {"_id": 0})}
        assert rows == {stores.store_subscription_row_id(barn_id): "starter_barn",
                        stores.store_subscription_row_id(w.workspace): "individual_owner"}
    _scenario(check, monkeypatch)


@pytest.mark.parametrize("status", ["unpaid", "canceled"])
def test_a_plan_let_go_by_an_update_read_before_the_move_is_the_barns_plan_let_go(monkeypatch, status):
    """The update read the row before the move and wrote after it: the row went back to the old account with its new
    status, the old account "let it go", and its mirrors were written there. The barn kept a pointer, paid
    entitlements and an active mirror for a plan that had gone unpaid or ended. An ended status must not stop the
    put-right: the barn held this plan."""
    async def check(w):
        params, sub_id = await w.buy(status="active")
        before_the_move = await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}, {"_id": 0})
        barn_id = await w.create_barn()
        assert (await w.db.account_subscriptions.find_one({"account_id": barn_id}))["subscription_status"] == "active"

        async def stale(_db, _subscription_id):
            return dict(before_the_move)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(H, "_resolve_subscription_local", stale)
            await w.subscription_event("customer.subscription.updated", params, sub_id, status)
        row = await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}, {"_id": 0})
        barn = await w.db.barns.find_one({"id": barn_id}, {"_id": 0})
        assert (row["barn_id"], row["status"]) == (barn_id, status)
        assert barn["subscription_id"] is None and barn["last_inactive_subscription_id"] == sub_id
        assert (await w.db.account_subscriptions.find_one({"account_id": barn_id}))["subscription_status"] == status
        assert await w.db.account_subscriptions.count_documents({"account_id": w.workspace}) == 0
        assert await w.db.account_usage_limits.count_documents({"account_id": w.workspace}) == 0
        own = await w.db.barns.find_one({"id": w.workspace}, {"_id": 0})
        assert not own.get("subscription_id") and "last_inactive_subscription_id" not in own
        assert await w.db.audit_log.count_documents({"action": barn_plan.AUDIT_ACTION}) == 1   # put right, not moved anew
        # The end of the plan, when it comes, is the barn's.
        await w.subscription_event("customer.subscription.deleted", params, sub_id, "canceled")
        assert (await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}))["barn_id"] == barn_id
    _scenario(check, monkeypatch)


def test_an_end_handled_from_a_row_read_before_the_move_ends_the_barns_plan(monkeypatch):
    """The lead's review of #1466, 15 Nov 2026. ``customer.subscription.deleted`` read the row before the move and
    wrote after it. It marked the row cancelled where it now is (on the barn), then let the plan go on the account
    it had READ, the person's own, which no longer held it. The barn kept its pointer, its paid limits and an active
    mirror for a plan that had ended, and nothing later came to end it: Stripe sends no event after this one."""
    async def check(w):
        params, sub_id = await w.buy(status="active")
        before_the_move = await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}, {"_id": 0})
        barn_id = await w.create_barn()
        assert (await w.db.barns.find_one({"id": barn_id}))["subscription_id"] == sub_id

        async def stale(_db, _subscription_id):
            return dict(before_the_move)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(H, "_resolve_subscription_local", stale)
            await w.subscription_event("customer.subscription.deleted", params, sub_id, "canceled")
        row = await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}, {"_id": 0})
        barn = await w.db.barns.find_one({"id": barn_id}, {"_id": 0})
        assert (row["barn_id"], row["status"]) == (barn_id, "canceled")
        assert barn["subscription_id"] is None and barn["last_inactive_subscription_id"] == sub_id
        assert barn["subscription_entitlements"] == await barn_plan._free_limits(w.db)
        assert (await w.db.account_subscriptions.find_one({"account_id": barn_id}))["subscription_status"] == "canceled"
        assert await w.db.account_subscriptions.count_documents({"account_id": w.workspace}) == 0
        own = await w.db.barns.find_one({"id": w.workspace}, {"_id": 0})
        assert not own.get("subscription_id") and "last_inactive_subscription_id" not in own
        assert await w.db[LEDGER].count_documents({"account_id": w.workspace}) == 0     # the end is the barn's fact too
    _scenario(check, monkeypatch)


@pytest.mark.parametrize("ending", ["EXPIRATION", "SUBSCRIPTION_PAUSED"])
def test_a_store_plans_end_filed_on_the_old_account_ends_the_barns_plan(monkeypatch, ending):
    """Third independent review, 13 Nov 2026. The end was filed on a stray row of the old account. Merged into the
    barn's row, the barn must be left as the store webhook would have left it: no pointer, the plan remembered under
    the id its row has NOW (a store row's id is made from its account, and the mirrors are written only for the id
    the barn remembers), the free limits, and mirrors that no longer say active. A paused store plan is let go like
    an expired one: the store's rule is "not in force", not Stripe's list of statuses."""
    monkeypatch.setenv("APP_ENV", "test")

    async def check(w):
        await SW.process_store_event(w.db, _store_event("INITIAL_PURCHASE", 1763000000000))
        barn_id = await w.create_barn()
        new_id = stores.store_subscription_row_id(barn_id)
        paid = (await w.db.barns.find_one({"id": barn_id}))["subscription_entitlements"]
        assert (await w.db.account_subscriptions.find_one({"account_id": barn_id}))["subscription_status"] == "active"

        async def read_before_the_move(db, event, plan_code):
            return w.workspace, OWNER
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(SW, "_resolve_account", read_before_the_move)
            code, body = await SW.process_store_event(w.db, _store_event(ending, 1765600000000, expiration_ms=1765600000000))
        assert code == 200, body
        rows = await w.db.subscriptions.find({}, {"_id": 0}).to_list(length=5)
        assert [(row["id"], row["barn_id"]) for row in rows] == [(new_id, barn_id)]
        assert rows[0]["status"] not in ("active", "trialing") and not rows[0]["plan_mirrors_stale"]
        barn = await w.db.barns.find_one({"id": barn_id}, {"_id": 0})
        assert barn["subscription_id"] is None and barn["last_inactive_subscription_id"] == new_id
        free = await _free_limits(w)
        assert barn["subscription_entitlements"] == free != paid
        mirror = await w.db.account_subscriptions.find_one({"account_id": barn_id})
        assert mirror["subscription_status"] == rows[0]["status"]
    _scenario(check, monkeypatch)


def test_a_payment_recorded_while_the_webhooks_own_move_was_in_flight_goes_with_the_plan(monkeypatch):
    """The barn exists; checkout.session.completed moves the plan. invoice.paid, handled at the same moment, files
    on the old account after the move's snapshot and checks for a moved plan before its commit. The webhook's move
    looks once more after it commits."""
    async def check(w):
        params, sub_id = await w.start_checkout()
        barn_id = await w.create_barn()
        real, calls = barn_plan._settle_in, []

        async def a_payment_lands_meanwhile(db, owner_user_id, session):
            outcome = await real(db, owner_user_id, session)
            calls.append(len(outcome["moved"]))
            if calls == [1]:
                await _own_money_rows(w, invoice="in_meanwhile", intent="pi_meanwhile", subscription=sub_id)
            return outcome
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(barn_plan, "_settle_in", a_payment_lands_meanwhile)
            await w.checkout_completed(params, sub_id, "active")
        assert calls[:2] == [1, 0]
        assert await _still_on_their_own_account(w) == (0, 0, 0)
        fact = await w.db[LEDGER].find_one({"_id": "stripe:paid:in_meanwhile"})
        assert fact["account_id"] == barn_id and fact["moved_from_account_id"] == w.workspace
    _scenario(check, monkeypatch)


# ---------------------------------------------------------------------------------------------------------------------
# One transaction with the barn's creation
# ---------------------------------------------------------------------------------------------------------------------
def test_a_failure_while_the_plan_moves_leaves_the_person_and_the_plan_where_they_were(monkeypatch):
    """The person's move into the barn and the plan's move commit together or not at all."""
    async def check(w):
        params, sub_id = await w.buy(status="active")
        await w.invoice_paid(params, sub_id, "in_first")
        before = await w.facts(sub_id, "none")
        real = barn_plan._settle_in

        async def fails_at_the_end(db, owner_user_id, session):
            await real(db, owner_user_id, session)               # every plan row is written inside the transaction
            raise RuntimeError("the store failed before the commit")
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(barn_plan, "_settle_in", fails_at_the_end)
            refused = await w.c.post("/api/barn-access/create", json={"name": "Oak Hill"})
        # Known not to have happened (lead, 14 Nov 2026): it is said, with a wait, and the request may be sent again.
        assert (refused.status_code, refused.json()["detail"]) == (503, bj.NOT_CREATED), refused.text
        assert refused.headers["retry-after"] == "2"
        # The barn's own record is in the same transaction: no barn is left for anyone to find or ask to join.
        assert await w.db.barns.count_documents({"created_by": OWNER}) == 0
        person = await w.user()
        assert (person["barn_id"], person["role"], person["workspace"]) == (w.workspace, "barn_owner", "private")
        assert await w.facts(sub_id, "none") == before
        assert await w.db.payments.count_documents({"barn_id": w.workspace}) == 1
        assert await w.db.subscriptions.count_documents({"moved_from_account_id": {"$exists": True}}) == 0
        # Nothing is half done, so trying again works.
        barn_id = await w.create_barn()
        assert await w.facts(sub_id, barn_id) == w.on_the_barn(sub_id, barn_id, params["customer"])
    _scenario(check, monkeypatch)


def test_two_overlapping_creations_make_one_barn_and_the_second_is_refused(monkeypatch):
    """Lead's review, 14 Nov 2026. Both requests read the person in their private workspace. The second matched the
    person by id alone, moved them on to a second barn and answered 201: the plan stayed on the first barn, which
    nobody was in. Now the second finds the person already moved, inside its transaction, and stops there."""
    async def check(w):
        params, sub_id = await w.buy(status="active")
        real, arrived, both = barn_plan.move_into_barn, [], asyncio.Event()

        async def together(*args, **kwargs):
            arrived.append(1)
            if len(arrived) == 2:
                both.set()
            await asyncio.wait_for(both.wait(), 10)   # neither starts its transaction until both have read the person
            return await real(*args, **kwargs)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(barn_plan, "move_into_barn", together)
            answers = await asyncio.gather(*[w.c.post("/api/barn-access/create", json={"name": name})
                                             for name in ("Oak Hill", "Elm Hill")])
        assert sorted(answer.status_code for answer in answers) == [201, 409], [answer.text for answer in answers]
        made = next(answer for answer in answers if answer.status_code == 201).json()["barn"]["id"]
        person = await w.user()
        assert (person["barn_id"], person["workspace"], person["role"]) == (made, "barn", "barn_manager")
        # One barn: the refused request wrote none, and took no membership in one.
        assert [barn["id"] async for barn in w.db.barns.find({"created_by": OWNER})] == [made]
        assert await w.db.account_memberships.distinct("barn_id", {"user_id": OWNER, "role": "barn_manager"}) == [made]
        assert await w.facts(sub_id, made) == w.on_the_barn(sub_id, made, params["customer"])
        assert await w.db.audit_log.count_documents({"action": barn_plan.AUDIT_ACTION}) == 1
    _scenario(check, monkeypatch)


def test_a_conflicted_move_is_tried_again_for_seconds_and_an_unknown_commit_is_never_tried_again(monkeypatch):
    """Lead, 14 Nov 2026: a person creating their barn at the moment their payment's webhook lands waits a little;
    0.3 s in all refused them on a slow machine. A commit MongoDB could not confirm is not repeated: it may have
    happened."""
    waits = len(barn_plan.TRANSIENT_WAITS)
    assert sum(barn_plan.TRANSIENT_WAITS) >= 4 and waits >= 5

    def work_that_fails(times, *labels):
        calls = []

        async def work(_session):
            calls.append(1)
            if len(calls) <= times:
                raise PyMongoError("stand-in", error_labels=list(labels))
            return "done"
        return work, calls

    async def check(w):
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(barn_plan, "TRANSIENT_WAITS", (0.001,) * waits)
            work, calls = work_that_fails(waits, "TransientTransactionError")
            assert await barn_plan._in_transaction(w.db, work) == "done" and len(calls) == waits + 1
            work, calls = work_that_fails(waits + 1, "TransientTransactionError")
            with pytest.raises(PyMongoError):
                await barn_plan._in_transaction(w.db, work)
            assert len(calls) == waits + 1
            # Not repeated whatever else the error says of itself.
            for labels in (["UnknownTransactionCommitResult"], ["UnknownTransactionCommitResult", "TransientTransactionError"]):
                work, calls = work_that_fails(1, *labels)
                with pytest.raises(PyMongoError):
                    await barn_plan._in_transaction(w.db, work)
                assert len(calls) == 1, labels
    _scenario(check, monkeypatch)


def test_nothing_happened_is_said_only_when_the_commands_marker_is_shown_to_be_cleared(monkeypatch):
    """A registered command leaves its marker on the person's row before the commit point. "Your barn was not
    created" is said once that marker is cleared; if the row no longer carries it (another command's is there, or
    the person has moved), the original failure is raised and the outcome stays held."""
    async def check(w):
        person, failure = await w.user(), RuntimeError("the store failed before the commit")
        token = te.CURRENT.set("this-command")
        try:
            await w.db.users.update_one({"id": OWNER}, {"$set": {"pending_barn_create_id": "another-command"}})
            with pytest.raises(RuntimeError):
                await bj._not_created(w.db, person, failure, "barn_x")
            assert (await w.user())["pending_barn_create_id"] == "another-command"
            await w.db.users.update_one({"id": OWNER}, {"$set": {"pending_barn_create_id": "this-command",
                                                                 "barn_creation_intent": {"barn_id": "barn_x"}}})
            with pytest.raises(bj.BarnNotCreated):
                await bj._not_created(w.db, person, failure, "barn_x")
            cleared = await w.user()
            assert "pending_barn_create_id" not in cleared and "barn_creation_intent" not in cleared
        finally:
            te.CURRENT.reset(token)
    _scenario(check, monkeypatch)


def test_the_collections_the_move_touches_exist_before_its_transaction_starts(monkeypatch):
    async def check(w):
        barn_plan._ensured.clear()
        assert LEDGER not in await w.db.list_collection_names()
        await barn_plan.ensure_collections(w.db)
        assert set(barn_plan.COLLECTIONS) <= set(await w.db.list_collection_names())
        await barn_plan.ensure_collections(w.db)                 # and again, remembered as done
        barn_plan._ensured.clear()
        await barn_plan.ensure_collections(w.db)                 # and asked of MongoDB again, with them all there
    _scenario(check, monkeypatch)


class _CollectionsOnly:
    """A database that answers ``create_collection`` and nothing else: ``ensure_collections`` may not list first."""
    name = "stand_in"

    def __init__(self, error=None):
        self.client, self.error, self.asked = object(), error, []

    async def create_collection(self, name, **kwargs):
        self.asked.append((name, kwargs))
        if self.error:
            raise self.error


@pytest.mark.parametrize("already", [None, OperationFailure("NamespaceExists", code=48), CollectionInvalid("exists")],
                         ids=["made", "namespace exists", "collection invalid"])
def test_each_collection_is_asked_for_outright_and_one_that_exists_is_passed_over(monkeypatch, already):
    """Lead's review, 14 Nov 2026. Listing first needs listCollections, and a failure there failed every barn
    creation. The repo's pattern: ask for each outright (core/arena_admission.py)."""
    monkeypatch.setattr(barn_plan, "_ensured", set())
    db = _CollectionsOnly(already)
    asyncio.run(barn_plan.ensure_collections(db))
    assert db.asked == [(name, {"check_exists": False}) for name in barn_plan.COLLECTIONS]


def test_a_collection_that_cannot_be_made_for_another_reason_is_a_failure_and_is_asked_for_again(monkeypatch):
    monkeypatch.setattr(barn_plan, "_ensured", set())
    db = _CollectionsOnly(OperationFailure("not authorized on this database", code=13))
    for _ in range(2):                                           # not remembered as done
        with pytest.raises(OperationFailure):
            asyncio.run(barn_plan.ensure_collections(db))
    assert len(db.asked) == 2


# ---------------------------------------------------------------------------------------------------------------------
# A plan bought in the App Store or Google Play
# ---------------------------------------------------------------------------------------------------------------------
def _store_event(kind, at, **extra):
    body = {"id": f"rc_{uuid.uuid4().hex[:10]}", "type": kind, "app_user_id": OWNER, "aliases": [OWNER],
            "store": "PLAY_STORE", "environment": "SANDBOX",
            "product_id": stores.store_product_id("starter_barn", "monthly"), "period_type": "NORMAL",
            "event_timestamp_ms": at, "purchased_at_ms": at, "expiration_ms": at + 30 * 86_400_000,
            "transaction_id": "GPA.1", "original_transaction_id": "GPA.0", "price": 69.99, "currency": "USD",
            "entitlement_ids": ["starter_barn"], **extra}
    return store_events.parse_revenuecat_webhook({"api_version": "1.0", "event": body})


def test_a_store_bought_barn_plan_moves_and_its_renewals_keep_one_row(monkeypatch):
    """A store row's id is made from its account, and the store webhook picks the account from the buyer's row at
    each event. Left alone, the next renewal made a second row on the new barn and the first never ended."""
    monkeypatch.setenv("APP_ENV", "test")

    async def check(w):
        code, body = await SW.process_store_event(w.db, _store_event("INITIAL_PURCHASE", 1763000000000))
        assert code == 200 and body["handled"], body
        old_id = stores.store_subscription_row_id(w.workspace)
        assert (await w.db.subscriptions.find_one({"id": old_id}))["barn_id"] == w.workspace
        barn_id = await w.create_barn()
        new_id = stores.store_subscription_row_id(barn_id)
        rows = await w.db.subscriptions.find({}, {"_id": 0}).to_list(length=5)
        assert [(row["id"], row["barn_id"], row["moved_from_account_id"]) for row in rows] == [(new_id, barn_id, w.workspace)]
        assert (await w.db.barns.find_one({"id": barn_id}))["subscription_id"] == new_id
        assert "subscription_id" not in await w.db.barns.find_one({"id": w.workspace})
        assert (await w.me())["subscription"]["plan_tier_code"] == "starter_barn"
        facts = await w.db[LEDGER].find({}, {"_id": 0}).to_list(length=5)
        assert facts and all(f["account_id"] == barn_id and f["moved_from_account_id"] == w.workspace for f in facts)
        # The next renewal lands on the same row, and a replay of the first purchase changes nothing.
        code, _ = await SW.process_store_event(w.db, _store_event("RENEWAL", 1765600000000, transaction_id="GPA.2"))
        assert code == 200
        assert [row["id"] for row in await w.db.subscriptions.find({}, {"_id": 0}).to_list(length=5)] == [new_id]
        assert await w.db[LEDGER].count_documents({"account_id": w.workspace}) == 0
        assert await w.db.audit_log.count_documents({"action": barn_plan.AUDIT_ACTION}) == 1
    _scenario(check, monkeypatch)


def test_a_store_event_filed_on_the_workspace_a_moment_before_the_barn_existed_is_settled_by_the_webhook(monkeypatch):
    """The store webhook picks the account from the buyer's row. If it read that row just before the barn was
    created, the event is filed on the workspace after the barn exists; the webhook's own call then moves it."""
    monkeypatch.setenv("APP_ENV", "test")

    async def check(w):
        barn_id = await w.create_barn()

        async def read_before_the_barn(db, event, plan_code):
            return w.workspace, OWNER
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(SW, "_resolve_account", read_before_the_barn)
            code, body = await SW.process_store_event(w.db, _store_event("INITIAL_PURCHASE", 1763000000000))
        assert code == 200 and body["handled"], body
        rows = await w.db.subscriptions.find({}, {"_id": 0}).to_list(length=5)
        assert [(row["id"], row["barn_id"]) for row in rows] == [(stores.store_subscription_row_id(barn_id), barn_id)]
        assert (await w.me())["subscription"]["plan_tier_code"] == "starter_barn"
    _scenario(check, monkeypatch)


def test_a_store_renewal_filed_on_the_old_account_after_the_move_leaves_one_row_with_the_newer_state(monkeypatch):
    """Independent review, 13 Nov 2026. The renewal resolved the old account before the move and was applied after
    it: a second active store row on the old account, the renewal's period on it, and the barn's row left behind.
    One plan, one row: the barn's row takes the newer state and the stray row goes."""
    monkeypatch.setenv("APP_ENV", "test")

    async def check(w):
        await SW.process_store_event(w.db, _store_event("INITIAL_PURCHASE", 1763000000000))
        barn_id = await w.create_barn()
        new_id = stores.store_subscription_row_id(barn_id)
        first_period = (await w.db.subscriptions.find_one({"id": new_id}))["current_period_end"]

        async def read_before_the_move(db, event, plan_code):
            return w.workspace, OWNER
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(SW, "_resolve_account", read_before_the_move)
            code, body = await SW.process_store_event(w.db, _store_event("RENEWAL", 1765600000000, transaction_id="GPA.2"))
        assert code == 200 and body["handled"], body
        rows = await w.db.subscriptions.find({}, {"_id": 0}).to_list(length=5)
        assert [(row["id"], row["barn_id"]) for row in rows] == [(new_id, barn_id)]
        assert rows[0]["current_period_end"] != first_period and rows[0]["store_last_event_at_ms"] == 1765600000000
        own = await w.db.barns.find_one({"id": w.workspace}, {"_id": 0})
        assert "subscription_id" not in own
        assert (await w.db.barns.find_one({"id": barn_id}))["subscription_id"] == new_id
        assert await w.db[LEDGER].count_documents({"account_id": w.workspace}) == 0
    _scenario(check, monkeypatch)


@pytest.mark.parametrize("bought_again_as", ["GPA.5", "GPA.0"],
                         ids=["a new purchase", "the store reuses the first purchase's identity"])
def test_a_store_plan_that_ended_on_the_workspace_is_not_taken_for_the_barns_own_later_store_plan(monkeypatch, bought_again_as):
    """Lead's review, 14 Nov 2026. A store row's id is made from its account, so the id the old row would have on
    the barn is the id of ANY store row there. Three steps: a store barn plan expires on the workspace; the person
    creates the barn; they subscribe again in the store. The barn's new row was taken for the old plan "already
    moved": the old row was deleted, the barn's entitlements were overwritten with the free limits while its plan
    was active, the old plan's facts were re-keyed to the barn, and no audit row said any of it."""
    monkeypatch.setenv("APP_ENV", "test")

    async def check(w):
        await SW.process_store_event(w.db, _store_event("INITIAL_PURCHASE", 1763000000000))
        code, body = await SW.process_store_event(w.db, _store_event("EXPIRATION", 1765600000000,
                                                                     expiration_reason="UNSUBSCRIBE"))
        assert code == 200 and body["handled"], body
        old_id = stores.store_subscription_row_id(w.workspace)
        ended = await w.db.subscriptions.find_one({"id": old_id}, {"_id": 0})
        old_facts = await w.db[LEDGER].count_documents({"account_id": w.workspace})
        assert ended["status"] == "canceled" and old_facts >= 1
        barn_id = await w.create_barn()
        assert (await w.db.subscriptions.find_one({"id": old_id}))["barn_id"] == w.workspace   # ended: it stays
        # Apple keeps the original transaction id when someone subscribes again; Google makes a new one. Either way
        # the plan that ended is older than the barn's own, and stays where it ended.
        code, body = await SW.process_store_event(w.db, _store_event(
            "INITIAL_PURCHASE", 1766000000000, transaction_id="GPA.5", original_transaction_id=bought_again_as))
        assert code == 200 and body["handled"], body
        new_id = stores.store_subscription_row_id(barn_id)

        async def as_it_must_be():
            rows = {row["id"]: row for row in await w.db.subscriptions.find({}, {"_id": 0}).to_list(length=5)}
            assert set(rows) == {old_id, new_id}, sorted(rows)
            assert rows[old_id] == ended                                    # the ended plan: where and as it ended
            assert rows[new_id]["status"] == "active" and "moved_from_account_id" not in rows[new_id]
            barn = await w.db.barns.find_one({"id": barn_id}, {"_id": 0})
            assert barn["subscription_id"] == new_id
            assert (await w.me())["subscription"]["plan_tier_code"] == "starter_barn"
            assert await w.db[LEDGER].count_documents({"account_id": w.workspace}) == old_facts
            assert await w.db[LEDGER].count_documents({"moved_from_account_id": {"$exists": True}}) == 0
            assert await w.db.audit_log.count_documents({"action": barn_plan.AUDIT_ACTION}) == 0
            return barn
        after_the_webhook = await as_it_must_be()                # the store webhook settles on its own
        outcome = await barn_plan.settle(w.db, OWNER)
        assert outcome["moved"] == [] and outcome["refiled"] == []
        assert outcome["left"] == [{"subscription_id": old_id, "reason": "barn_has_its_own_store_plan"}]
        assert await as_it_must_be() == after_the_webhook
    _scenario(check, monkeypatch)


def test_a_store_event_older_than_the_barns_row_filed_on_the_old_account_changes_nothing_and_its_row_goes(monkeypatch):
    """The other stray: an event that resolved the old account before the move, applied after it, and OLDER than
    what the barn's row already holds. The barn's row already says what is true; the stray row goes."""
    monkeypatch.setenv("APP_ENV", "test")

    async def check(w):
        await SW.process_store_event(w.db, _store_event("INITIAL_PURCHASE", 1763000000000))
        barn_id = await w.create_barn()
        new_id = stores.store_subscription_row_id(barn_id)
        await SW.process_store_event(w.db, _store_event("RENEWAL", 1765600000000, transaction_id="GPA.2"))
        newest = await w.db.subscriptions.find_one({"id": new_id}, {"_id": 0})
        assert newest["store_last_event_at_ms"] == 1765600000000

        async def read_before_the_move(db, event, plan_code):
            return w.workspace, OWNER
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(SW, "_resolve_account", read_before_the_move)
            code, body = await SW.process_store_event(w.db, _store_event("RENEWAL", 1764000000000, transaction_id="GPA.1b"))
        assert code == 200 and body["handled"], body
        rows = await w.db.subscriptions.find({}, {"_id": 0}).to_list(length=5)
        assert [(row["id"], row["barn_id"]) for row in rows] == [(new_id, barn_id)]
        assert rows[0]["store_last_event_at_ms"] == 1765600000000
        assert rows[0]["current_period_end"] == newest["current_period_end"] and rows[0]["status"] == newest["status"]
        assert (await w.db.barns.find_one({"id": barn_id}))["subscription_id"] == new_id
        assert "subscription_id" not in (await w.db.barns.find_one({"id": w.workspace}, {"_id": 0}) or {})
    _scenario(check, monkeypatch)


def test_one_store_purchase_filed_on_both_accounts_around_the_move_is_made_one_row(monkeypatch):
    """Independent review, 14 Nov 2026. Two events for one purchase: the first read the buyer's row before the barn
    existed and is written after it (on the old account); the second read it after, and the store webhook made the
    barn's row, which carries no record of having moved. Told apart by that record alone, the purchase was left as
    two active rows and the old account kept its pointer and paid limits. A plan in force on the old account after
    the barn exists can only be that late write: the two are one plan."""
    monkeypatch.setenv("APP_ENV", "test")

    async def check(w):
        barn_id = await w.create_barn()
        new_id = stores.store_subscription_row_id(barn_id)
        await SW.process_store_event(w.db, _store_event("RENEWAL", 1765600000000, transaction_id="GPA.2"))
        barns_row = await w.db.subscriptions.find_one({"id": new_id}, {"_id": 0})
        assert barns_row["barn_id"] == barn_id and "moved_from_account_id" not in barns_row

        async def read_before_the_barn(db, event, plan_code):
            return w.workspace, OWNER
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(SW, "_resolve_account", read_before_the_barn)
            code, body = await SW.process_store_event(w.db, _store_event("INITIAL_PURCHASE", 1763000000000))
        assert code == 200 and body["handled"], body
        rows = await w.db.subscriptions.find({}, {"_id": 0}).to_list(length=5)
        assert [(row["id"], row["barn_id"]) for row in rows] == [(new_id, barn_id)]
        assert rows[0]["store_last_event_at_ms"] == 1765600000000          # the newer state is the one kept
        assert (await w.db.barns.find_one({"id": barn_id}))["subscription_id"] == new_id
        assert "subscription_id" not in (await w.db.barns.find_one({"id": w.workspace}, {"_id": 0}) or {})
        # The event filed on the old account wrote that account's mirrors too. The barn's row was made by the
        # webhook and names no account it came from, so nothing said whose mirrors to take down: the old account
        # went on reading as holding a plan (CodeRabbit, 14 Nov 2026).
        assert await w.db.account_subscriptions.count_documents({"account_id": w.workspace}) == 0
        assert await w.db.account_usage_limits.count_documents({"account_id": w.workspace}) == 0
        assert barn_plan.MIRRORS_OF not in rows[0] and not rows[0]["plan_mirrors_stale"]
    _scenario(check, monkeypatch)


def test_a_plan_in_force_left_on_the_old_account_is_not_taken_for_another_purchase_on_the_barn(monkeypatch):
    """Second delta review, 14 Nov 2026. A row in force on the old account is not always a late write of the barn's
    plan: the move leaves one behind on purpose when the account pointed at another plan. With a different store
    purchase on the barn (another manager's, say), "in force, so the same plan" deleted the first purchase's row,
    wrote its fields over the barn's and re-keyed its facts. Only the same purchase is one plan."""
    monkeypatch.setenv("APP_ENV", "test")

    async def check(w):
        barn_id = await w.create_barn()
        new_id, old_id = stores.store_subscription_row_id(barn_id), stores.store_subscription_row_id(w.workspace)
        await SW.process_store_event(w.db, _store_event("INITIAL_PURCHASE", 1763000000000, transaction_id="GPA.7",
                                                        original_transaction_id="GPA.7"))
        barns = await w.db.subscriptions.find_one({"id": new_id}, {"_id": 0})
        # Another purchase, in force, on the old account (filed there by a writer that read the buyer's row early).
        async def read_before_the_barn(db, event, plan_code):
            return w.workspace, OWNER
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(SW, "_resolve_account", read_before_the_barn)
            code, body = await SW.process_store_event(w.db, _store_event("RENEWAL", 1765600000000, transaction_id="GPA.2"))
        assert code == 200 and body["handled"], body
        outcome = await barn_plan.settle(w.db, OWNER)
        assert outcome["moved"] == [] and {"subscription_id": old_id, "reason": "barn_has_its_own_store_plan"} in outcome["left"]
        rows = {row["id"]: row for row in await w.db.subscriptions.find({}, {"_id": 0}).to_list(length=5)}
        assert set(rows) == {new_id, old_id}
        assert rows[new_id] == barns                                      # the barn's own purchase: untouched
        assert rows[old_id]["barn_id"] == w.workspace and rows[old_id]["status"] == "active"
        # A row written before rows named their purchase names none. In force or not, it is not known to be the
        # barn's purchase, so it is left too: nothing is merged on a guess.
        await w.db.subscriptions.update_one({"id": old_id}, {"$unset": {"store_transaction_hash": ""}})
        outcome = await barn_plan.settle(w.db, OWNER)
        assert outcome["moved"] == [] and {"subscription_id": old_id, "reason": "barn_has_its_own_store_plan"} in outcome["left"]
        rows = {row["id"]: row for row in await w.db.subscriptions.find({}, {"_id": 0}).to_list(length=5)}
        assert set(rows) == {new_id, old_id} and rows[new_id] == barns
    _scenario(check, monkeypatch)


def test_another_purchase_written_onto_the_row_that_moved_is_not_the_plan_that_moved(monkeypatch):
    """Third delta review, 14 Nov 2026. The barn's row keeps its record of having come from the workspace for good.
    The plan that moved ends; another store purchase is written onto the same row (a store row's id is its
    account's); a row for the first purchase then appears on the old account. "It came from this workspace" alone
    took the two for one plan: the barn's new purchase was overwritten and the other row deleted."""
    monkeypatch.setenv("APP_ENV", "test")

    async def check(w):
        await SW.process_store_event(w.db, _store_event("INITIAL_PURCHASE", 1763000000000))            # GPA.0
        barn_id = await w.create_barn()
        new_id, old_id = stores.store_subscription_row_id(barn_id), stores.store_subscription_row_id(w.workspace)
        await SW.process_store_event(w.db, _store_event("EXPIRATION", 1764000000000, expiration_reason="UNSUBSCRIBE"))
        await SW.process_store_event(w.db, _store_event("INITIAL_PURCHASE", 1765000000000, transaction_id="GPA.7",
                                                        original_transaction_id="GPA.7"))
        barns = await w.db.subscriptions.find_one({"id": new_id}, {"_id": 0})
        assert (barns["status"], barns["moved_from_account_id"]) == ("active", w.workspace)   # the record stays

        async def read_before_the_barn(db, event, plan_code):
            return w.workspace, OWNER
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(SW, "_resolve_account", read_before_the_barn)
            code, body = await SW.process_store_event(w.db, _store_event("RENEWAL", 1766000000000, transaction_id="GPA.2"))
        assert code == 200 and body["handled"], body
        rows = {row["id"]: row for row in await w.db.subscriptions.find({}, {"_id": 0}).to_list(length=5)}
        assert set(rows) == {new_id, old_id}
        assert {key: value for key, value in rows[new_id].items() if key != "plan_mirrors_stale"} == \
               {key: value for key, value in barns.items() if key != "plan_mirrors_stale"}
        assert rows[new_id]["store_transaction_hash"] != rows[old_id]["store_transaction_hash"]
        # The purchase left on the old account keeps its money facts too: the row and its payments stay together.
        # (The barn's row is one that moved, so the put-right pass looks at it; it re-filed every store fact on the
        # old account to the barn, leaving this purchase's row there and its payment on the barn.)
        its_facts = await w.db[LEDGER].count_documents({"account_id": w.workspace, "source": "store"})
        assert its_facts >= 1
        outcome = await barn_plan.settle(w.db, OWNER)
        assert outcome["moved"] == [] and outcome["refiled"] == []
        assert await w.db[LEDGER].count_documents({"account_id": w.workspace, "source": "store"}) == its_facts
    _scenario(check, monkeypatch)


def test_a_newer_event_of_one_store_purchase_filed_on_the_old_account_leaves_no_mirrors_there(monkeypatch):
    """The other order of the same two events: the one filed on the old account is the NEWER state. The barn's row
    takes it, and the old account's mirrors, written when that event was filed there, are taken down."""
    monkeypatch.setenv("APP_ENV", "test")

    async def check(w):
        barn_id = await w.create_barn()
        new_id = stores.store_subscription_row_id(barn_id)
        await SW.process_store_event(w.db, _store_event("INITIAL_PURCHASE", 1763000000000))
        assert "moved_from_account_id" not in await w.db.subscriptions.find_one({"id": new_id}, {"_id": 0})

        async def read_before_the_barn(db, event, plan_code):
            return w.workspace, OWNER
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(SW, "_resolve_account", read_before_the_barn)
            code, body = await SW.process_store_event(w.db, _store_event("RENEWAL", 1765600000000, transaction_id="GPA.2"))
        assert code == 200 and body["handled"], body
        rows = await w.db.subscriptions.find({}, {"_id": 0}).to_list(length=5)
        assert [(row["id"], row["barn_id"]) for row in rows] == [(new_id, barn_id)]
        assert rows[0]["store_last_event_at_ms"] == 1765600000000          # the newer state, from the old account's row
        assert await w.db.account_subscriptions.count_documents({"account_id": w.workspace}) == 0
        assert await w.db.account_usage_limits.count_documents({"account_id": w.workspace}) == 0
        assert barn_plan.MIRRORS_OF not in rows[0] and not rows[0]["plan_mirrors_stale"]
    _scenario(check, monkeypatch)


@pytest.mark.parametrize("ended_purchase, one_plan", [("GPA.0", True), ("GPA.9", False)],
                         ids=["the same purchase", "another purchase"])
def test_an_end_filed_on_the_old_account_ends_the_barns_own_row_only_when_it_is_the_same_purchase(monkeypatch, ended_purchase, one_plan):
    """The barn's row was made by the store webhook for the barn itself. An end written on the old account
    afterwards, newer than that row, is this plan's end only if it is the same store purchase."""
    monkeypatch.setenv("APP_ENV", "test")

    async def check(w):
        barn_id = await w.create_barn()
        new_id = stores.store_subscription_row_id(barn_id)
        await SW.process_store_event(w.db, _store_event("INITIAL_PURCHASE", 1763000000000))

        async def read_before_the_barn(db, event, plan_code):
            return w.workspace, OWNER
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(SW, "_resolve_account", read_before_the_barn)
            code, body = await SW.process_store_event(w.db, _store_event(
                "EXPIRATION", 1765600000000, expiration_reason="UNSUBSCRIBE", original_transaction_id=ended_purchase))
        assert code == 200 and body["handled"], body
        rows = {row["id"]: row for row in await w.db.subscriptions.find({}, {"_id": 0}).to_list(length=5)}
        barn = await w.db.barns.find_one({"id": barn_id}, {"_id": 0})
        if one_plan:
            assert set(rows) == {new_id} and rows[new_id]["status"] == "canceled"
            assert barn.get("subscription_id") is None
        else:
            assert set(rows) == {new_id, stores.store_subscription_row_id(w.workspace)}
            assert rows[new_id]["status"] == "active" and barn["subscription_id"] == new_id
    _scenario(check, monkeypatch)


def test_an_older_store_state_on_the_old_account_does_not_bring_its_limits_to_the_barn(monkeypatch):
    """CodeRabbit, 14 Nov 2026. The barn's row is the newer one, so it is kept as it is. The old account "held" the
    stray row (the webhook pointed it there), and its limits were copied onto the barn all the same: an older
    state's limits on a barn whose plan is the newer state."""
    monkeypatch.setenv("APP_ENV", "test")

    async def check(w):
        await SW.process_store_event(w.db, _store_event("INITIAL_PURCHASE", 1763000000000))
        barn_id = await w.create_barn()
        await SW.process_store_event(w.db, _store_event("RENEWAL", 1765600000000, transaction_id="GPA.2"))
        paid = (await w.db.barns.find_one({"id": barn_id}))["subscription_entitlements"]
        assert paid

        async def read_before_the_move(db, event, plan_code):
            return w.workspace, OWNER

        async def not_yet(*_args, **_kwargs):
            return dict(barn_plan._NOTHING)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(SW, "_resolve_account", read_before_the_move)
            patch.setattr(barn_plan, "settle", not_yet)              # the older event is filed; nothing settles it yet
            await SW.process_store_event(w.db, _store_event("RENEWAL", 1764000000000, transaction_id="GPA.1b"))
        # What the old account holds for that older state is not what the barn's newer state is entitled to.
        await w.db.barns.update_one({"id": w.workspace}, {"$set": {"subscription_entitlements": {"horse_limit": 1}}})
        outcome = await barn_plan.settle(w.db, OWNER)
        assert len(outcome["moved"]) == 1
        assert (await w.db.barns.find_one({"id": barn_id}))["subscription_entitlements"] == paid
    _scenario(check, monkeypatch)


def test_a_store_purchase_arriving_after_the_barn_exists_is_the_barns_from_the_start(monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")

    async def check(w):
        barn_id = await w.create_barn()
        code, body = await SW.process_store_event(w.db, _store_event("INITIAL_PURCHASE", 1763000000000))
        assert code == 200 and body["handled"], body
        row = await w.db.subscriptions.find_one({}, {"_id": 0})
        assert (row["id"], row["barn_id"]) == (stores.store_subscription_row_id(barn_id), barn_id)
        assert "moved_from_account_id" not in row and await w.db.audit_log.count_documents({"action": barn_plan.AUDIT_ACTION}) == 0
    _scenario(check, monkeypatch)


# ---------------------------------------------------------------------------------------------------------------------
# The editor command (the app's own "create a facility" form), over the real application
# ---------------------------------------------------------------------------------------------------------------------
# ---------------------------------------------------------------------------------------------------------------------
# Third independent review, 13 Nov 2026
# ---------------------------------------------------------------------------------------------------------------------
async def _free_limits(w):
    """What the webhooks give an account that has let go of its plan."""
    return (await H._resolve_plan_for_snapshot(w.db, "free")).get("feature_limits") or {}


async def _a_plan_of_their_own(w, params, status="active", sub_id="sub_their_own_plan"):
    """A personal plan on the person's own account after the barn plan moved, written by the real webhook writer."""
    own = {"customer": "cus_their_own", "metadata": {**params["metadata"], "plan_tier_code": "individual_owner"}}
    await w.checkout_completed(own, sub_id, status)
    account = await w.db.barns.find_one({"id": w.workspace}, {"_id": 0})
    assert account["subscription_id"] == sub_id, account
    return own, sub_id, account["subscription_entitlements"]


@pytest.mark.parametrize("status", ["canceled", "active"])
def test_a_barn_plan_put_right_never_takes_the_persons_own_plans_entitlements(monkeypatch, status):
    """The barn plan moved, and the person then holds a plan of their own on their own account. An update for the
    barn plan, read before the move, writes it back there. The old account's entitlements are now the personal
    plan's: the barn gets the free limits when its plan has ended and its own paid limits when it has not, and the
    personal plan's entitlements stay where they are."""
    async def check(w):
        params, sub_id = await w.buy(status="active")
        before_the_move = await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}, {"_id": 0})
        barn_id = await w.create_barn()
        paid = (await w.db.barns.find_one({"id": barn_id}))["subscription_entitlements"]
        _own, own_id, own_limits = await _a_plan_of_their_own(w, params)
        free = await _free_limits(w)
        assert own_limits and own_limits != free and own_limits != paid and paid != free
        real = H._resolve_subscription_local

        async def stale(_db, subscription_id):
            return dict(before_the_move) if subscription_id == sub_id else await real(_db, subscription_id)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(H, "_resolve_subscription_local", stale)
            await w.subscription_event("customer.subscription.updated", params, sub_id, status)
        barn = await w.db.barns.find_one({"id": barn_id}, {"_id": 0})
        row = await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}, {"_id": 0})
        assert (row["barn_id"], row["status"]) == (barn_id, status)
        if status == "canceled":
            assert (barn["subscription_id"], barn["last_inactive_subscription_id"]) == (None, sub_id)
            assert barn["subscription_entitlements"] == free
        else:
            assert barn["subscription_id"] == sub_id and barn["subscription_entitlements"] == paid
        account = await w.db.barns.find_one({"id": w.workspace}, {"_id": 0})
        assert account["subscription_entitlements"] == own_limits
    _scenario(check, monkeypatch)


def test_a_plan_let_go_while_the_barn_was_being_created_does_not_leave_paid_limits_on_the_barn(monkeypatch):
    """Fourth independent review, 13 Nov 2026. The webhook that lets a plan go writes the status first and the
    account's pointer and free limits after. Barn creation can commit between the two: its snapshot has the unpaid
    status with the old account still pointing at the plan and still holding the paid limits. The barn must not
    take them."""
    async def check(w):
        params, sub_id = await w.buy(status="active")
        paid = (await w.db.barns.find_one({"id": w.workspace}))["subscription_entitlements"]
        await w.db.subscriptions.update_one({"stripe_subscription_id": sub_id}, {"$set": {"status": "unpaid"}})
        barn_id = await w.create_barn()                       # the webhook's second write has not landed
        barn = await w.db.barns.find_one({"id": barn_id}, {"_id": 0})
        free = await _free_limits(w)
        assert (barn["subscription_id"], barn["last_inactive_subscription_id"]) == (None, sub_id)
        assert barn["subscription_entitlements"] == free != paid
    _scenario(check, monkeypatch)


def test_an_unpaid_plan_of_their_own_keeps_its_mirrors_when_the_barn_plan_is_put_right(monkeypatch):
    """Their own plan went unpaid: the old account has no pointer, remembers that plan as the last it let go, and its
    mirror says unpaid. A later put-right of the barn plan must re-derive that mirror, not delete it: with it gone,
    Billing reads "no plan" where the truth is "unpaid"."""
    async def check(w):
        params, sub_id = await w.buy(status="active")
        barn_id = await w.create_barn()
        own, own_id, _limits = await _a_plan_of_their_own(w, params)
        await w.subscription_event("customer.subscription.updated", own, own_id, "unpaid")
        account = await w.db.barns.find_one({"id": w.workspace}, {"_id": 0})
        assert (account.get("subscription_id"), account["last_inactive_subscription_id"]) == (None, own_id)
        assert (await w.db.account_subscriptions.find_one({"account_id": w.workspace}))["subscription_status"] == "unpaid"

        async def read_before_the_move(_db, _invoice):
            return w.workspace
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(H, "_resolve_invoice_barn", read_before_the_move)
            await w.invoice_paid(params, sub_id, "in_late")           # filed on the old account: a put-right follows
        assert await w.db.subscription_invoices.count_documents({"barn_id": barn_id, "stripe_invoice_id": "in_late"}) == 1
        mirror = await w.db.account_subscriptions.find_one({"account_id": w.workspace})
        assert mirror and mirror["subscription_status"] == "unpaid"
        assert await w.db.account_usage_limits.count_documents({"account_id": w.workspace}) == 1
        assert not (await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}))["plan_mirrors_stale"]
    _scenario(check, monkeypatch)


def test_store_facts_recorded_before_facts_named_their_plan_go_with_the_row(monkeypatch):
    """Facts written before this change carry no plan code. An account has one store row, so they were recorded for
    the row that moves."""
    monkeypatch.setenv("APP_ENV", "test")

    async def check(w):
        await SW.process_store_event(w.db, _store_event("INITIAL_PURCHASE", 1763000000000))
        changed = await w.db[LEDGER].update_many({"account_id": w.workspace}, {"$unset": {"refs.plan_tier_code": ""}})
        assert changed.modified_count >= 1
        barn_id = await w.create_barn()
        facts = await w.db[LEDGER].find({}, {"_id": 0}).to_list(length=5)
        assert facts and all(f["account_id"] == barn_id and f["moved_from_account_id"] == w.workspace for f in facts)
    _scenario(check, monkeypatch)


def test_a_mark_set_while_the_mirrors_were_being_re_derived_is_kept(monkeypatch):
    """One call re-derives the mirrors from the row as it was; a move commits meanwhile and marks the row again. The
    first call must not clear the newer mark, or the mirrors keep the older state and nothing retries."""
    async def check(w):
        from core import subscription_records
        _params, sub_id = await w.buy()
        await w.create_barn()
        row = {"stripe_subscription_id": sub_id}
        await w.db.subscriptions.update_one(row, {"$set": {"plan_mirrors_stale": "the mark this call reads"}})
        real, done = subscription_records.sync_account_subscription_by_id, []

        async def a_move_commits_meanwhile(db, **kwargs):
            await real(db, **kwargs)
            if not done:
                done.append(True)
                await db.subscriptions.update_one(row, {"$set": {"plan_mirrors_stale": "a newer mark"}})
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(subscription_records, "sync_account_subscription_by_id", a_move_commits_meanwhile)
            await barn_plan._refresh_mirrors(w.db, OWNER)
            assert (await w.db.subscriptions.find_one(row))["plan_mirrors_stale"] == "a newer mark"
            await barn_plan._refresh_mirrors(w.db, OWNER)             # the newer mark's own call finishes it
        assert (await w.db.subscriptions.find_one(row))["plan_mirrors_stale"] is False
    _scenario(check, monkeypatch)


def test_a_long_history_of_ended_plans_does_not_hide_the_plan_in_force(monkeypatch):
    """CodeRabbit, 14 Nov 2026. The person's rows were read fifty at a time, once. With fifty ended plans before it,
    the plan in force was never looked at, on this call or any later one."""
    async def check(w):
        await w.db.subscriptions.insert_many([
            {"id": f"sub_old_{n}", "stripe_subscription_id": f"sub_old_{n}", "barn_id": w.workspace, "owner_user_id": OWNER,
             "status": "canceled", "plan_tier_code": "starter_barn"} for n in range(55)])
        params, sub_id = await w.buy(status="active")
        barn_id = await w.create_barn()
        assert (await w.facts(sub_id, barn_id))["plan's account"] == barn_id
    _scenario(check, monkeypatch)


def test_a_plan_of_their_own_stored_while_the_old_accounts_mirrors_were_taken_down_keeps_its_mirrors(monkeypatch):
    """CodeRabbit, 14 Nov 2026. The old account is found to hold no plan, so its mirrors are deleted. A plan of the
    person's own stored in between (its webhook writes the account's pointer, then its mirrors) lost its mirrors
    to that delete, and nothing derived them again."""
    async def check(w):
        params, sub_id = await w.buy(status="active")
        await w.create_barn()
        row = {"stripe_subscription_id": sub_id}
        await w.db.subscriptions.update_one(row, {"$set": {"plan_mirrors_stale": "to be redone"}})
        real, landed = barn_plan._plan_the_account_holds, []

        async def their_own_plan_lands_after_the_look(db, account_id):
            if not landed:
                landed.append(True)
                await _a_plan_of_their_own(w, params)        # pointer and mirrors, by the real webhook writer
                return None                                  # what the look saw: no plan yet
            return await real(db, account_id)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(barn_plan, "_plan_the_account_holds", their_own_plan_lands_after_the_look)
            await barn_plan._refresh_mirrors(w.db, OWNER)
        mirror = await w.db.account_subscriptions.find_one({"account_id": w.workspace})
        assert mirror and mirror["subscription_status"] == "active"
        assert await w.db.account_usage_limits.count_documents({"account_id": w.workspace}) == 1
    _scenario(check, monkeypatch)


def test_a_move_whose_audit_row_was_written_and_whose_stamp_was_lost_gets_no_second_audit_row(monkeypatch):
    """CodeRabbit, 14 Nov 2026 (and the lead's follow-up list). A crash between the audit insert and the stamp that
    says it was made left the row unstamped; ten minutes later the next call audited the same move again."""
    async def check(w):
        _params, sub_id = await w.buy()
        await w.create_barn()
        row = {"stripe_subscription_id": sub_id}
        assert await w.db.audit_log.count_documents({"action": barn_plan.AUDIT_ACTION}) == 1
        await w.db.subscriptions.update_one(row, {"$set": {"plan_move_audited_at": None},
                                                  "$unset": {"plan_move_audit_claimed_at": ""}})
        await barn_plan.after_commit(w.db, {"owner_user_id": OWNER, "moved": []})
        assert await w.db.audit_log.count_documents({"action": barn_plan.AUDIT_ACTION}) == 1
        assert (await w.db.subscriptions.find_one(row))["plan_move_audited_at"]
    _scenario(check, monkeypatch)


class _AuditLogUnreadable:
    """The database, with an audit log that cannot be read."""
    def __init__(self, db):
        self._db = db

    def __getattr__(self, name):
        return getattr(self._db, name)

    def __getitem__(self, name):
        return self._db[name]

    @property
    def audit_log(self):
        class _Unreadable:
            async def find_one(self, *_args, **_kwargs):
                raise ConnectionError("the store did not answer")
        return _Unreadable()


def test_a_move_whose_audit_lookup_fails_gives_the_claim_back(monkeypatch):
    """CodeRabbit, 14 Nov 2026. The look for an existing audit row came after the claim and outside the guard that
    gives the claim back: when it failed, the row stayed claimed, and the next call skipped it for ten minutes."""
    async def check(w):
        _params, sub_id = await w.buy()
        await w.create_barn()
        row = {"stripe_subscription_id": sub_id}
        await w.db.audit_log.delete_many({"action": barn_plan.AUDIT_ACTION})
        await w.db.subscriptions.update_one(row, {"$set": {"plan_move_audited_at": None},
                                                  "$unset": {"plan_move_audit_claimed_at": ""}})
        with pytest.raises(ConnectionError):
            await barn_plan.after_commit(_AuditLogUnreadable(w.db), {"owner_user_id": OWNER, "moved": []})
        stored = await w.db.subscriptions.find_one(row)
        assert "plan_move_audit_claimed_at" not in stored and not stored.get("plan_move_audited_at")
        # So the very next call audits it, with no wait.
        await barn_plan.after_commit(w.db, {"owner_user_id": OWNER, "moved": []})
        assert await w.db.audit_log.count_documents({"action": barn_plan.AUDIT_ACTION}) == 1
        assert (await w.db.subscriptions.find_one(row))["plan_move_audited_at"]
    _scenario(check, monkeypatch)


def _app_barn_owner(client, db, status="trialing"):
    """A barn owner made by POST /auth/signup with a barn plan in force on their own workspace, as the webhook
    writer leaves it."""
    from _signup_fixtures import signup_fields

    email = f"barnplan_{uuid.uuid4().hex[:10]}@example.com"
    made = client.post("/api/auth/signup", json={"email": email, "password": "securepass1", "full_name": "Bo Barn",
                                                 "role": "barn_owner", "tier": "starter_barn", **signup_fields("barn_owner")})
    assert made.status_code == 200, made.text
    user, headers = made.json()["user"], {"Authorization": f"Bearer {made.json()['token']}"}
    workspace, sub_id = billing_workspace.personal_workspace_id(user), f"sub_{uuid.uuid4().hex[:10]}"
    db.subscriptions.insert_one({"id": sub_id, "stripe_subscription_id": sub_id, "barn_id": workspace,
                                 "owner_user_id": user["id"], "status": status, "plan_tier_code": "starter_barn",
                                 "stripe_customer_id": "cus_editor", "entitlements_snapshot": {"horse_limit": 20}})
    db.barns.update_one({"id": workspace}, {"$set": {"subscription_id": sub_id, "stripe_customer_id": "cus_editor",
                                                     "subscription_entitlements": {"horse_limit": 20},
                                                     "owner_user_id": user["id"], "account_type": "individual_owner"}},
                        upsert=True)
    return user, headers, workspace, sub_id


def _editor_create(client, user, headers, request_id):
    source = client.get("/api/editor-sources/care_editor_barn_create", params={"subject_id": user["id"]}, headers=headers)
    assert source.status_code == 200, source.text
    body = {"request_id": request_id, "context": {"subject_id": user["id"], "record_id": None,
                                                  "source_version": "everyday-editor:v1"},
            "base_version": source.json()["source_version"],
            "data": {"name": "Editor Stables", "facility_type": "boarding"}}
    return client.post("/api/editor-commands/care_editor_barn_create/create", json=body, headers=headers), body


def test_the_editor_command_moves_the_plan_with_the_person_and_a_replay_moves_nothing(client, isolated_app_database):
    db = isolated_app_database
    user, headers, workspace, sub_id = _app_barn_owner(client, db)
    made, body = _editor_create(client, user, headers, "create-plan-1")
    assert made.status_code in (200, 201), made.text
    person = db.users.find_one({"id": user["id"]}, {"_id": 0})
    barn_id = person["barn_id"]
    assert (person["role"], person["workspace"]) == ("barn_manager", "barn") and barn_id != workspace
    assert "pending_barn_create_id" not in person
    stored, barn = db.subscriptions.find_one({"id": sub_id}, {"_id": 0}), db.barns.find_one({"id": barn_id}, {"_id": 0})
    assert (stored["barn_id"], stored["moved_from_account_id"]) == (barn_id, workspace)
    assert (barn["subscription_id"], barn["stripe_customer_id"], barn["subscription_tier_code"]) == (sub_id, "cus_editor", "starter_barn")
    own = db.barns.find_one({"id": workspace}, {"_id": 0})
    assert "subscription_id" not in own and "stripe_customer_id" not in own
    assert db.audit_log.count_documents({"action": barn_plan.AUDIT_ACTION}) == 1
    # The same command sent again answers from its receipt: no second barn, no second move, no second audit row.
    # (Sent as the screen sends it. With an X-Active-Barn header naming the workspace they left, auth answers 403
    # and the command is never reached: the first version of this test passed on that. Lead's review, 14 Nov 2026.)
    moved_at = stored["moved_at"]
    again = client.post("/api/editor-commands/care_editor_barn_create/create", json=body, headers=headers)
    assert again.status_code == 200, again.text
    assert (again.json()["state"], again.json()["result"]["id"]) == ("completed", barn_id)
    assert db.barns.count_documents({"created_by": user["id"]}) == 1
    assert db.subscriptions.find_one({"id": sub_id})["moved_at"] == moved_at
    assert db.audit_log.count_documents({"action": barn_plan.AUDIT_ACTION}) == 1
    # And what the person then reads is the barn's plan.
    mine = client.get("/api/subscriptions/me", headers=headers).json()
    assert mine["barn_id"] == barn_id and mine["subscription"]["plan_tier_code"] == "starter_barn"


def _receipts(db, user, state):
    return db.registered_editor_command_receipts.count_documents({"actor_id": user["id"], "state": state})


def test_the_editor_command_failing_before_its_commit_is_released_and_the_next_try_creates_the_barn(
        client, isolated_app_database, monkeypatch):
    """Lead, 14 Nov 2026. The screen creates a barn only through this command. A creation whose transaction is KNOWN
    not to have committed is a verified outcome: nothing happened. Before, the marker the command set stayed on the
    person's row, the receipt stayed pending, and every later attempt answered 409: the person could never create
    their barn. Now the marker is cleared, the receipt says nothing was saved, and the next try from the screen (a
    new request id, a fresh source) creates the barn and moves the plan."""
    db = isolated_app_database
    user, headers, workspace, sub_id = _app_barn_owner(client, db)
    real, failed = barn_plan._settle_in, []

    async def fails_once(*args, **kwargs):
        if not failed:
            failed.append(True)
            raise RuntimeError("the store failed before the commit")
        return await real(*args, **kwargs)
    monkeypatch.setattr(barn_plan, "_settle_in", fails_once)
    first, _ = _editor_create(client, user, headers, "create-plan-2")
    assert first.status_code == 200, first.text
    said = first.json()
    assert (said["state"], said["rejection_code"], said["requires_source_review"], said["message"]) == (
        "rejected", "module_action_not_applied", True, bj.NOT_CREATED)
    person = db.users.find_one({"id": user["id"]}, {"_id": 0})
    assert (person["barn_id"], person["role"], person["workspace"]) == (workspace, "barn_owner", "private")
    assert "pending_barn_create_id" not in person and "barn_creation_intent" not in person
    stored = db.subscriptions.find_one({"id": sub_id}, {"_id": 0})
    assert stored["barn_id"] == workspace and "moved_from_account_id" not in stored
    assert db.barns.find_one({"id": workspace})["subscription_id"] == sub_id
    assert db.barns.count_documents({"created_by": user["id"]}) == 0          # no barn was left behind
    assert (_receipts(db, user, "rejected"), _receipts(db, user, "pending"), _receipts(db, user, "completed")) == (1, 0, 0)
    assert db.audit_log.count_documents({"action": barn_plan.AUDIT_ACTION}) == 0
    # A screen that lost the response reads the same from the receipt.
    read = client.get("/api/editor-commands/care_editor_barn_create/create/create-plan-2", headers=headers)
    assert read.status_code == 200 and read.json() == said, read.text
    # The next try, as the screen sends it.
    second, _ = _editor_create(client, user, headers, "create-plan-3")
    assert second.status_code in (200, 201), second.text
    person = db.users.find_one({"id": user["id"]}, {"_id": 0})
    barn_id = person["barn_id"]
    assert (second.json()["state"], second.json()["result"]["id"]) == ("completed", barn_id)
    assert (person["role"], person["workspace"]) == ("barn_manager", "barn") and "pending_barn_create_id" not in person
    stored, barn = db.subscriptions.find_one({"id": sub_id}, {"_id": 0}), db.barns.find_one({"id": barn_id}, {"_id": 0})
    assert (stored["barn_id"], stored["moved_from_account_id"]) == (barn_id, workspace)
    assert (barn["subscription_id"], barn["stripe_customer_id"]) == (sub_id, "cus_editor")
    assert db.barns.count_documents({"created_by": user["id"]}) == 1
    assert db.audit_log.count_documents({"action": barn_plan.AUDIT_ACTION}) == 1


def test_the_editor_command_whose_commit_could_not_be_confirmed_stays_held(client, isolated_app_database, monkeypatch):
    """The one outcome that is not known. Nothing says the barn was made and nothing says it was not: the marker
    stays, the receipt stays pending, and the screen keeps checking it."""
    db = isolated_app_database
    user, headers, workspace, sub_id = _app_barn_owner(client, db)

    async def unconfirmed(*_args, **_kwargs):
        raise PyMongoError("the commit could not be confirmed", error_labels=["UnknownTransactionCommitResult"])
    monkeypatch.setattr(barn_plan, "_settle_in", unconfirmed)
    with pytest.raises(PyMongoError):
        _editor_create(client, user, headers, "create-plan-4")
    person = db.users.find_one({"id": user["id"]}, {"_id": 0})
    assert (person["barn_id"], person["role"], person["workspace"]) == (workspace, "barn_owner", "private")
    assert person["pending_barn_create_id"]
    assert db.subscriptions.find_one({"id": sub_id})["barn_id"] == workspace
    assert (_receipts(db, user, "pending"), _receipts(db, user, "rejected"), _receipts(db, user, "completed")) == (1, 0, 0)


def test_the_editor_command_whose_commit_landed_behind_an_unlabelled_error_is_held_not_released(client, isolated_app_database,
                                                                                               monkeypatch):
    """The worst outcome would be a person told nothing was saved while they are in the barn. Under the command the
    marker decides: a creation that committed moved the person and unset it, so the clear matches nothing, the
    original failure is raised, and the receipt is not released."""
    db = isolated_app_database
    user, headers, workspace, sub_id = _app_barn_owner(client, db)
    unlabelled = OperationFailure("waiting for replication timed out", code=100)
    monkeypatch.setattr(barn_plan, "_in_transaction", _commits_then_raises(unlabelled))
    with pytest.raises(OperationFailure):
        _editor_create(client, user, headers, "create-plan-5")
    person = db.users.find_one({"id": user["id"]}, {"_id": 0})
    assert person["workspace"] == "barn" and person["barn_id"] != workspace
    assert db.subscriptions.find_one({"id": sub_id})["barn_id"] == person["barn_id"]
    assert _receipts(db, user, "rejected") == 0


# ---------------------------------------------------------------------------------------------------------------------
# #960: whose fee invoice a debt shows, in the shape this move makes (lead's ruling, 18 Nov 2026; review S2)
# ---------------------------------------------------------------------------------------------------------------------
class _DunningStripe:
    """What dunning reads of Stripe for a billed fee: each fee item drawn onto one open renewal invoice."""
    def __init__(self, customer, invoice):
        outer = self
        self.invoice = invoice

        class _Items:
            def retrieve(self, item_id, *_a, **_k):
                return {"id": item_id, "invoice": outer.invoice["id"], "customer": customer}

        class _Invoices:
            def retrieve(self, invoice_id, *_a, **_k):
                assert invoice_id == outer.invoice["id"]
                return dict(outer.invoice)

        class _NS:
            pass
        self.v1 = _NS()
        self.v1.invoice_items, self.v1.invoices = _Items(), _Invoices()


def test_a_barns_fee_invoice_is_shown_to_its_management_and_not_to_its_creators_own_account(monkeypatch):
    """The shape core.barn_plan makes. A person's ENDED plan stays on their own workspace and its row keeps the Stripe
    customer; the plan they bought after it moves to the barn they create, and the customer moves with it. One
    customer, two accounts: ``customer_on_another_account`` answers yes both ways. Both plans then end owing their
    fee, and Stripe draws both fee items onto the customer's next invoice, the barn's renewal. The barn's management
    sees that invoice, link and balance, as the barn's portal shows that customer's invoices by design. The person's
    own account is not shown it, and says the fee is billed elsewhere."""
    from core import dunning
    url = "https://invoice.stripe.test/in_barn_renewal"

    async def check(w):
        ended_params, ended = await w.buy(status="canceled")
        # The first Checkout was completed and its plan stored (its webhook above): the one-in-flight guard reads it
        # as such, so a second Checkout may be opened.
        w.stripe.v1.checkout.sessions.retrieve = lambda session_id, *_a, **_k: {
            "id": session_id, "status": "complete", "subscription": ended}
        params, live = await w.buy(status="active")
        customer = params["customer"]
        assert ended_params["customer"] == customer
        barn_id = await w.create_barn()
        facts = await w.facts(live, barn_id)
        assert (facts["plan's account"], facts["barn's customer"], facts["own account's customer"]) == (
            barn_id, customer, None)
        stayed = await w.db.subscriptions.find_one({"stripe_subscription_id": ended}, {"_id": 0})
        assert (stayed["barn_id"], stayed["stripe_customer_id"]) == (w.workspace, customer)
        assert await billing_workspace.customer_on_another_account(w.db, customer, barn_id)
        assert await billing_workspace.customer_on_another_account(w.db, customer, w.workspace)
        # Both plans end owing their fee: the dunning state the tick and the cancel webhook leave. Which account each
        # plan bills is NOT set here: it is what the purchases and the move left (round three, the lead: a field under
        # test is never set by hand; the hand-set decision hid that the move did not carry it).
        for sub_id, item in ((ended, "ii_fee_own"), (live, "ii_fee_barn")):
            await w.db.subscriptions.update_one({"stripe_subscription_id": sub_id}, {"$set": {
                "status": "canceled", "dunning_stage": "restricted", "dunning_ended_owing": True,
                "dunning_fee_cents": dunning.REINSTATEMENT_FEE_CENTS, "dunning_fee_invoice_item_id": item}})
        # The barn's plan now: renewing on the same customer, the invoice both fee items went onto.
        await w.db.subscriptions.insert_one({"id": "sub_barn_renewal", "stripe_subscription_id": "sub_barn_renewal",
                                             "barn_id": barn_id, "stripe_customer_id": customer, "status": "active",
                                             "owner_user_id": w.person["id"], "plan_tier_code": "starter_barn"})
        stripe = _DunningStripe(customer, {"id": "in_barn_renewal", "customer": customer, "status": "open",
                                           "amount_remaining": 16900, "hosted_invoice_url": url})
        monkeypatch.setattr(dunning, "stripe_client", lambda *_a, **_k: stripe)

        barns = await dunning.barn_debt(w.db, barn_id)
        assert barns is not None, "the barn's own moved plan is not the barn's own to dunning"
        assert (barns["balance_cents"], barns["invoice_urls"]) == (16900, [url])
        assert barns["fee_billed_elsewhere"] is False
        own = await dunning.barn_debt(w.db, w.workspace)
        assert (own["balance_cents"], own["invoice_urls"]) == (0, [])
        assert own["fee_billed_elsewhere"] is True
        # As the billing page reads them: the barn they manage, and their own account.
        seen = (await w.me())["debt"]
        assert (seen["balance_cents"], seen["invoice_urls"]) == (16900, [url])
        mine = await w.c.get("/api/subscriptions/me", params={"scope": "own"})
        assert mine.status_code == 200, mine.text
        assert (mine.json()["debt"]["invoice_urls"], mine.json()["debt"]["fee_billed_elsewhere"]) == ([], True)
        assert url not in mine.text
    _scenario(check, monkeypatch)


# ---------------------------------------------------------------------------------------------------------------------
# #960 round three (M1, blocking): a plan moved to the barn its buyer creates is that barn's own plan to dunning.
# Every state here is what the real routes, webhooks, move and dunning engine leave; nothing about which account a
# plan bills is set by hand.
# ---------------------------------------------------------------------------------------------------------------------
class _Listed(dict):
    def __init__(self, data):
        super().__init__(data=list(data), has_more=False)

    def auto_paging_iter(self):
        yield from self["data"]


class _BillingStripe:
    """Stripe through a barn plan's whole life: customers and Checkout sessions for the routes, invoice items and
    invoices for dunning. ``invoices`` is Stripe's own record of each plan's invoices (a plan past due has an open
    one); ``completed`` names the plan each completed session made, as Stripe's session does."""
    def __init__(self):
        self.sessions, self.session_ids, self.items, self.invoices, self.completed = [], [], {}, {}, {}
        outer = self

        class _Customers:
            def create(self, params=None, **_):
                return {"id": f"cus_{uuid.uuid4().hex[:10]}"}

        class _Sessions:
            def create(self, params=None, **_):
                session_id = f"cs_{uuid.uuid4().hex[:8]}"
                outer.sessions.append(params)
                outer.session_ids.append(session_id)
                return {"id": session_id, "url": "https://stripe.test/checkout"}

            def retrieve(self, session_id, *_a, **_k):
                plan = outer.completed.get(session_id)
                return {"id": session_id, "status": "complete" if plan else "open", "subscription": plan,
                        "url": "https://stripe.test/checkout"}

            def list(self, params=None, **_):
                return _Listed([])

            def expire(self, session_id, *_a, **_k):
                return {"id": session_id, "status": "expired"}

        class _Items:
            def list(self, params=None, **_):
                return _Listed([dict(item) for item in outer.items.values()
                                if item.get("customer") == (params or {}).get("customer") and not item.get("deleted")])

            def create(self, params=None, options=None, **_):
                item_id = f"ii_{len(outer.items) + 1}"
                outer.items[item_id] = {"id": item_id, "invoice": None, **(params or {})}
                return dict(outer.items[item_id])

            def retrieve(self, item_id, *_a, **_k):
                return dict(outer.items[item_id])

            def delete(self, item_id, *_a, **_k):
                outer.items[item_id]["deleted"] = True
                return {"id": item_id, "deleted": True}

        class _Invoices:
            def list(self, params=None, **_):
                return _Listed([dict(invoice) for invoice in outer.invoices.values()
                                if invoice.get("subscription") == (params or {}).get("subscription")])

            def retrieve(self, invoice_id, *_a, **_k):
                return dict(outer.invoices[invoice_id])

        class _Subscriptions:
            def list(self, params=None, **_):
                return _Listed([])

        class _Prices:
            def retrieve(self, price_id, *_a, **_k):
                return {"id": price_id, "tax_behavior": "exclusive"}

        class _NS:
            pass
        self.v1 = _NS()
        self.v1.customers, self.v1.invoice_items, self.v1.invoices = _Customers(), _Items(), _Invoices()
        self.v1.subscriptions, self.v1.prices = _Subscriptions(), _Prices()
        self.v1.checkout = _NS()
        self.v1.checkout.sessions = _Sessions()


def _billing_world(w, monkeypatch):
    """The routes and dunning both reach this Stripe."""
    from core import dunning
    stripe = _BillingStripe()
    monkeypatch.setattr(S, "stripe_client", lambda *_a, **_k: stripe)
    monkeypatch.setattr(dunning, "stripe_client", lambda *_a, **_k: stripe)
    return stripe


async def _bought(w, stripe, status="active"):
    """A barn plan bought through the real checkout route and delivered by the real webhook."""
    bought = await w.c.post("/api/subscriptions/checkout",
                            json={"plan_tier_code": "starter_barn", "billing_cycle": "monthly", **ORIGIN})
    assert bought.status_code == 200, bought.text
    params, sub_id = stripe.sessions[-1], f"sub_{uuid.uuid4().hex[:10]}"
    await w.checkout_completed(params, sub_id, status)
    stripe.completed[stripe.session_ids[-1]] = sub_id
    return params, sub_id


async def _row(w, sub_id):
    return await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}, {"_id": 0})


async def _barn(w, barn_id):
    return await w.db.barns.find_one({"id": barn_id}, {"_id": 0}) or {}


def test_a_moved_plan_is_the_barns_own_and_its_stage_is_stamped_on_the_barn_and_lifted_by_recovery(monkeypatch):
    """The founder's own flow: sign up, pay in the private workspace, create the barn. The plan moves to the barn and
    so does the record of which account it bills. Past due, its stage is stamped on the barn; paid, it is lifted."""
    async def check(w):
        stripe = _billing_world(w, monkeypatch)
        params, live = await _bought(w, stripe)
        assert (await _row(w, live))["dunning_billing_barn_id"] == w.workspace   # decided at the purchase
        barn_id = await w.create_barn()
        assert (await _row(w, live))["barn_id"] == barn_id
        await w.subscription_event("customer.subscription.updated", params, live, "past_due")
        assert (await _barn(w, barn_id)).get("dunning_stage") == "warning"
        assert (await _row(w, live))["dunning_billing_barn_id"] == barn_id     # the record says the same
        await w.subscription_event("customer.subscription.updated", params, live, "active")
        barn = await _barn(w, barn_id)
        assert (barn.get("dunning_stage"), bool(barn.get("dunning_restricted"))) == ("none", False)
    _scenario(check, monkeypatch)


def test_a_moved_plan_cancelled_while_past_due_leaves_the_barn_a_debt_and_its_fee_is_claimed_on_re_subscribe(monkeypatch):
    """Past due on the barn, the plan's $50 fee is assessed by the engine at day 46 (what the tick does then), the
    plan is cancelled (the real deleted webhook) with its invoice still open at Stripe: the barn owes, and the plan
    it buys next carries the fee."""
    from core import dunning

    async def check(w):
        stripe = _billing_world(w, monkeypatch)
        params, live = await _bought(w, stripe)
        barn_id = await w.create_barn()
        await w.subscription_event("customer.subscription.updated", params, live, "past_due")
        stripe.invoices["in_live_1"] = {"id": "in_live_1", "subscription": live, "customer": params["customer"],
                                        "status": "open", "amount_remaining": 6999}
        started = datetime.fromisoformat((await _row(w, live))["dunning_started_at"])
        await dunning.sync_dunning_state(w.db, subscription_id=live, status="past_due", now=started + timedelta(days=46))
        assert (await _row(w, live)).get("dunning_fee_invoice_item_id") in stripe.items
        code, _ = await w.event("customer.subscription.deleted", {
            "id": live, "status": "canceled", "customer": params["customer"], "metadata": params["metadata"],
            "items": {"data": [{}]}})
        assert code == 200
        assert (await _row(w, live)).get("dunning_ended_owing") is True
        assert (await dunning.barn_debt(w.db, barn_id))["fee_cents"] == dunning.REINSTATEMENT_FEE_CENTS
        again = await w.c.post("/api/subscriptions/checkout",
                               json={"plan_tier_code": "starter_barn", "billing_cycle": "monthly", **ORIGIN})
        assert again.status_code == 200, again.text
        session = stripe.sessions[-1]
        assert len(session["line_items"]) == 2 and session["metadata"]["dunning_fee_for"] == live
    _scenario(check, monkeypatch)


def test_a_later_change_of_the_buyers_role_does_not_move_the_decision(monkeypatch):
    """The decision moves only with the plan: a buyer who stops managing the barn afterwards does not take the
    barn's plan back to their own account, and its stage is still the barn's."""
    async def check(w):
        stripe = _billing_world(w, monkeypatch)
        params, live = await _bought(w, stripe)
        barn_id = await w.create_barn()
        await w.db.users.update_one({"id": w.person["id"]}, {"$set": {"role": "horse_owner"}})   # demoted
        await w.subscription_event("customer.subscription.updated", params, live, "past_due")
        assert (await _row(w, live))["dunning_billing_barn_id"] == barn_id
        assert (await _barn(w, barn_id)).get("dunning_stage") == "warning"
        await w.db.users.update_one({"id": w.person["id"]}, {"$set": {"role": "barn_owner"}})    # promoted again
        await w.subscription_event("customer.subscription.updated", params, live, "past_due")
        assert (await _row(w, live))["dunning_billing_barn_id"] == barn_id
    _scenario(check, monkeypatch)


def test_a_moved_row_with_no_billing_decision_stays_undecided(monkeypatch):
    """Main's shape: a row written before #960 has no decision at all. The move writes none for it; it is decided
    the first time dunning asks, from where it then sits."""
    async def check(w):
        stripe = _billing_world(w, monkeypatch)
        params, live = await _bought(w, stripe)
        await w.db.subscriptions.update_one({"stripe_subscription_id": live},
                                            {"$unset": {"dunning_billing_barn_id": "", "dunning_billing_decided_at": ""}})
        barn_id = await w.create_barn()
        row = await _row(w, live)
        assert row["barn_id"] == barn_id
        assert "dunning_billing_barn_id" not in row and "dunning_billing_decided_at" not in row
    _scenario(check, monkeypatch)


# ---------------------------------------------------------------------------------------------------------------------
# #960 round four (R1, blocking): a debt that ended on the private workspace before the barn was created. The plan
# that ended stays on the workspace with its debt; the plan bought after it moves to the barn, with the workspace's
# dunning mirrors. The debt follows the account its mirrors moved to (the group lead's ruling, 18 Nov 2026): a new
# subscription never buys the barn out of an old debt, and paying the old debt lifts the barn. All through the real
# routes, webhooks and move; no dunning or billing field is set by hand.
# ---------------------------------------------------------------------------------------------------------------------
async def _old_debt_then_a_new_plan(w, stripe, *, create_barn=True):
    """Unpaid, then cancelled owing on the workspace (its invoice still open at Stripe), then a new plan bought
    there; then, with ``create_barn``, the barn is created while the old invoice is open. Returns the old plan's
    params and id, the new plan's, and the account the new plan sits on."""
    old_params, old = await _bought(w, stripe)
    await w.subscription_event("customer.subscription.updated", old_params, old, "past_due")
    stripe.invoices["in_old_1"] = {"id": "in_old_1", "subscription": old, "customer": old_params["customer"],
                                   "status": "open", "amount_remaining": 6999}
    code, _ = await w.event("customer.subscription.deleted", {
        "id": old, "status": "canceled", "customer": old_params["customer"], "metadata": old_params["metadata"],
        "items": {"data": [{}]}})
    assert code == 200
    assert (await _row(w, old))["dunning_ended_owing"] is True
    new_params, new = await _bought(w, stripe)
    account = w.workspace
    if create_barn:
        account = await w.create_barn()
        assert ((await _row(w, new))["barn_id"], (await _row(w, old))["barn_id"]) == (account, w.workspace)
    # The old debt holds the account the new plan sits on: its stage is shown there.
    assert (await _barn(w, account)).get("dunning_stage") == "warning"
    return old_params, old, new_params, new, account


async def _old_invoice_paid(w, stripe, old_params, old):
    stripe.invoices["in_old_1"]["status"] = "paid"
    await w.invoice_paid(old_params, old, "in_old_1")


def test_a_new_plans_active_update_does_not_lift_a_barn_whose_old_debt_on_the_workspace_is_unpaid(monkeypatch):
    """(b): the barn's live plan is updated active while the plan that ended owing on the workspace is unpaid. The
    barn stays as the old debt holds it. Before, it was lifted: the question "is anything else owed?" read only the
    barn's own rows, and the debt sits on the workspace."""
    async def check(w):
        stripe = _billing_world(w, monkeypatch)
        old_params, old, new_params, new, barn_id = await _old_debt_then_a_new_plan(w, stripe)
        await w.subscription_event("customer.subscription.updated", new_params, new, "active")
        assert (await _barn(w, barn_id)).get("dunning_stage") == "warning"
    _scenario(check, monkeypatch)


def test_paying_the_old_debt_on_the_workspace_lifts_the_barn(monkeypatch):
    """(a): the old plan's invoice is paid. Its debt settles, and the lift acts on the barn its mirrors moved to. Before,
    it acted on the workspace, which had nothing left to lift, and the barn stayed held."""
    async def check(w):
        stripe = _billing_world(w, monkeypatch)
        old_params, old, new_params, new, barn_id = await _old_debt_then_a_new_plan(w, stripe)
        await _old_invoice_paid(w, stripe, old_params, old)
        assert (await _row(w, old)).get("dunning_ended_owing") is False
        barn = await _barn(w, barn_id)
        assert (barn.get("dunning_stage"), bool(barn.get("dunning_restricted"))) == ("none", False)
    _scenario(check, monkeypatch)


def test_with_no_barn_created_the_old_debt_holds_and_lifts_the_workspace_as_before(monkeypatch):
    """The guard: a workspace whose plan never moved behaves exactly as before. The new plan's active update leaves it
    held; paying the old debt lifts it."""
    async def check(w):
        stripe = _billing_world(w, monkeypatch)
        old_params, old, new_params, new, account = await _old_debt_then_a_new_plan(w, stripe, create_barn=False)
        assert account == w.workspace
        await w.subscription_event("customer.subscription.updated", new_params, new, "active")
        assert (await _barn(w, account)).get("dunning_stage") == "warning"
        await _old_invoice_paid(w, stripe, old_params, old)
        assert (await _barn(w, account)).get("dunning_stage") == "none"
    _scenario(check, monkeypatch)


# ---------------------------------------------------------------------------------------------------------------------
# #960 round five (R1 finished; the group lead's ruling, 18 Nov 2026: "Don't let a move shed a restriction").
# Round four made the lift and the "is anything else owed?" question follow a plan that ended owing on the person's
# own account. These are the cases it left: the old debt's later stages, a plan left there unpaid and not cancelled, a
# cancel whose end check runs after the barn exists, and a plan of the person's own bought there afterwards. One rule
# now: when the account's restriction goes to the barn, every plan left there with a stage holds the barn from then
# on, and nothing else (core.dunning.held_account, written by core.barn_plan's move).
# Every state here is what the real checkout route, webhooks, barn creation and dunning engine leave; nothing about
# which account a debt holds is set by hand.
# ---------------------------------------------------------------------------------------------------------------------
async def _cancel(w, params, sub_id, event_id=None):
    w.held[sub_id] = {"status": "canceled", "metadata": params["metadata"]}
    return await w.event("customer.subscription.deleted", {
        "id": sub_id, "status": "canceled", "customer": params["customer"], "metadata": params["metadata"],
        "items": {"data": [{}]}}, event_id=event_id)


async def _an_old_debt_then_a_new_plan(w, stripe, *, cancelled=True):
    """On the person's own account: a barn plan past due, then unpaid, then (unless ``cancelled`` is False) cancelled
    with its invoice still open at Stripe; and a barn plan bought again there. The old debt keeps the account at its
    stage: the new plan did not buy it out."""
    params_old, old = await _bought(w, stripe)
    await w.subscription_event("customer.subscription.updated", params_old, old, "past_due")
    stripe.invoices[f"in_{old}"] = {"id": f"in_{old}", "subscription": old, "customer": params_old["customer"],
                                    "status": "open", "amount_remaining": 6999}
    await w.subscription_event("customer.subscription.updated", params_old, old, "unpaid")
    if cancelled:
        code, _ = await _cancel(w, params_old, old)
        assert code == 200
        assert (await _row(w, old)).get("dunning_ended_owing") is True
    params_new, live = await _bought(w, stripe)
    assert (await _barn(w, w.workspace)).get("dunning_stage") == "warning"
    return params_old, old, params_new, live


async def _the_old_invoice_is_paid(w, stripe, params_old, old):
    """The old plan's open invoice is paid at Stripe, and Stripe's invoice.paid arrives."""
    stripe.invoices[f"in_{old}"].update(status="paid", amount_remaining=0)
    await w.invoice_paid(params_old, old, f"in_{old}")


async def _stage(w, account_id):
    account = await _barn(w, account_id)
    return account.get("dunning_stage") or "none", bool(account.get("dunning_restricted"))



def test_the_new_plan_never_lifts_the_barn_while_the_debt_left_on_the_persons_own_account_is_unpaid(monkeypatch):
    """A new subscription never buys a barn out of an old debt: neither the live plan's "active" update nor its paid
    renewal lifts the barn while the old invoice is open; paying the old invoice does."""
    async def check(w):
        stripe = _billing_world(w, monkeypatch)
        params_old, old, params_new, live = await _an_old_debt_then_a_new_plan(w, stripe)
        barn_id = await w.create_barn()
        await w.subscription_event("customer.subscription.updated", params_new, live, "active")
        assert await _stage(w, barn_id) == ("warning", False)
        await w.invoice_paid(params_new, live, "in_live_renewal")
        await w.subscription_event("customer.subscription.updated", params_new, live, "active")
        assert await _stage(w, barn_id) == ("warning", False)
        await _the_old_invoice_is_paid(w, stripe, params_old, old)
        assert await _stage(w, barn_id) == ("none", False)
    _scenario(check, monkeypatch)


def test_a_debt_left_on_the_persons_own_account_that_reaches_day_60_restricts_the_barn(monkeypatch):
    """Cancelling does not stop the clock, and neither does creating the barn: the old debt's later stages are stamped
    on the barn (what the tick does on that day), not on the account nobody stands in any more."""
    from core import dunning

    async def check(w):
        stripe = _billing_world(w, monkeypatch)
        _params_old, old, params_new, live = await _an_old_debt_then_a_new_plan(w, stripe)
        barn_id = await w.create_barn()
        started = datetime.fromisoformat((await _row(w, old))["dunning_started_at"])
        await dunning.sync_dunning_state(w.db, subscription_id=old, status="canceled", now=started + timedelta(days=60))
        assert (await _row(w, old))["dunning_stage"] == "restricted"
        assert await _stage(w, barn_id) == ("restricted", True)
        await w.subscription_event("customer.subscription.updated", params_new, live, "active")
        assert await _stage(w, barn_id) == ("restricted", True)
    _scenario(check, monkeypatch)


def test_a_plan_left_unpaid_on_the_persons_own_account_holds_the_barn_until_it_is_paid_and_no_longer(monkeypatch):
    """The same debt not yet cancelled: the unpaid plan is left on the person's own account (the barn has its plan),
    and it holds the barn until it is paid. Paid, its hold is over: unpaid again later, it is a plan on the person's
    own account like any other, as before."""
    async def check(w):
        stripe = _billing_world(w, monkeypatch)
        params_old, old, params_new, live = await _an_old_debt_then_a_new_plan(w, stripe, cancelled=False)
        barn_id = await w.create_barn()
        assert ((await _row(w, live))["barn_id"], (await _row(w, old))["barn_id"]) == (barn_id, w.workspace)
        await w.subscription_event("customer.subscription.updated", params_new, live, "active")
        assert await _stage(w, barn_id) == ("warning", False)
        await w.subscription_event("customer.subscription.updated", params_old, old, "active")      # paid at last
        assert (await _row(w, old))["barn_id"] == w.workspace        # still left there: the barn has its plan
        assert await _stage(w, barn_id) == ("none", False)
        await w.subscription_event("customer.subscription.updated", params_old, old, "past_due")
        assert await _stage(w, barn_id) == ("none", False)
        assert await _stage(w, w.workspace) == ("warning", False)
    _scenario(check, monkeypatch)


def test_a_plan_of_their_own_bought_after_the_move_is_judged_on_their_own_account_alone(monkeypatch):
    """The debt that went to the barn holds the barn and nothing else. A personal plan the person buys on their own
    account afterwards restricts and lifts that account by its own payments: it never restricts the barn, the old
    debt does not keep the person's own account restricted, and its recovery does not lift the barn."""
    from core import dunning

    async def check(w):
        stripe = _billing_world(w, monkeypatch)
        params_old, old, _params_new, _live = await _an_old_debt_then_a_new_plan(w, stripe)
        barn_id = await w.create_barn()
        own, own_id, _limits = await _a_plan_of_their_own(w, params_old)
        await w.subscription_event("customer.subscription.updated", own, own_id, "past_due")
        started = datetime.fromisoformat((await _row(w, own_id))["dunning_started_at"])
        await dunning.sync_dunning_state(w.db, subscription_id=own_id, status="past_due", now=started + timedelta(days=60))
        assert await _stage(w, w.workspace) == ("restricted", True)
        assert await _stage(w, barn_id) == ("warning", False)        # the barn is where the old debt left it
        await w.subscription_event("customer.subscription.updated", own, own_id, "active")
        assert await _stage(w, w.workspace) == ("none", False)
        assert await _stage(w, barn_id) == ("warning", False)        # and only the old debt's payment lifts it
        await _the_old_invoice_is_paid(w, stripe, params_old, old)
        assert await _stage(w, barn_id) == ("none", False)
    _scenario(check, monkeypatch)


def test_a_cancel_whose_end_check_ran_only_after_the_barn_existed_still_holds_the_barn(monkeypatch):
    """The cancel is stored, and its end check fails (Stripe redelivers the event). Before the redelivery the person
    buys again and creates the barn. The redelivered cancel marks the debt, and that debt is the barn's to carry: its
    next stage is stamped on the barn, and the new plan does not lift it."""
    from core import dunning
    from fastapi import HTTPException

    async def check(w):
        stripe = _billing_world(w, monkeypatch)
        params_old, old = await _bought(w, stripe)
        await w.subscription_event("customer.subscription.updated", params_old, old, "past_due")
        stripe.invoices[f"in_{old}"] = {"id": f"in_{old}", "subscription": old, "customer": params_old["customer"],
                                        "status": "open", "amount_remaining": 6999}
        await w.subscription_event("customer.subscription.updated", params_old, old, "unpaid")

        async def cannot_run(*_a, **_k):
            raise ConnectionError("the store did not answer")
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(dunning, "_check_subscription_ended", cannot_run)
            with pytest.raises(HTTPException):
                await _cancel(w, params_old, old, event_id="evt_cancel_once")
        stored = await _row(w, old)
        assert (stored["status"], stored.get("dunning_ended_owing")) == ("canceled", None)
        params_new, live = await _bought(w, stripe)
        barn_id = await w.create_barn()
        code, _ = await _cancel(w, params_old, old, event_id="evt_cancel_once")      # Stripe's redelivery
        assert code == 200
        assert (await _row(w, old)).get("dunning_ended_owing") is True
        started = datetime.fromisoformat((await _row(w, old))["dunning_started_at"])
        await dunning.sync_dunning_state(w.db, subscription_id=old, status="canceled", now=started + timedelta(days=31))
        assert await _stage(w, barn_id) == ("final_notice", False)
        await w.subscription_event("customer.subscription.updated", params_new, live, "active")
        assert await _stage(w, barn_id) == ("final_notice", False)
    _scenario(check, monkeypatch)



def test_another_persons_debt_on_their_own_account_never_holds_this_barn(monkeypatch):
    """Only the debts of the account the plan moved from go with it. Someone else, owing on their own account when
    this barn is created, holds nothing here: the barn's own plan, past due and then paid, lifts the barn."""
    async def check(w):
        stripe = _billing_world(w, monkeypatch)
        other = _signed_up(uid="u_someone_else")
        await w.db.users.insert_one(dict(other))

        async def someone_else():
            return await w.db.users.find_one({"id": other["id"]}, {"_id": 0})
        app = FastAPI()
        app.include_router(S.build_router(db=w.db, get_current_user=someone_else), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            theirs = _World(client, w.db, w.stripe, w.held, other)
            _params, their_old, _params_new, _their_live = await _an_old_debt_then_a_new_plan(theirs, stripe)
        params, live = await _bought(w, stripe)
        barn_id = await w.create_barn()
        await w.subscription_event("customer.subscription.updated", params, live, "past_due")
        assert await _stage(w, barn_id) == ("warning", False)
        await w.subscription_event("customer.subscription.updated", params, live, "active")
        assert await _stage(w, barn_id) == ("none", False)
        assert (await _row(w, their_old)).get("dunning_ended_owing") is True      # their debt stands, on their account
        assert await _stage(w, theirs.workspace) == ("warning", False)
    _scenario(check, monkeypatch)


def test_a_recovery_whose_lift_of_the_barn_failed_is_finished_by_stripes_redelivery(monkeypatch):
    """Independent review of round five. The plan left unpaid on the person's own account is paid: its stage is
    stored, and then the lift of the barn it holds fails, so Stripe redelivers the event. The plan names the barn
    until that lift has been made, so the redelivery lifts the barn and not the person's own account. Then its hold
    is over, as after any recovery."""
    from core import dunning
    from fastapi import HTTPException

    async def check(w):
        stripe = _billing_world(w, monkeypatch)
        params_old, old, _params_new, _live = await _an_old_debt_then_a_new_plan(w, stripe, cancelled=False)
        barn_id = await w.create_barn()
        real, failed = dunning._barn_now_paid, []

        async def fails_once(*args, **kwargs):
            if not failed:
                failed.append(True)
                raise ConnectionError("the store did not answer")
            return await real(*args, **kwargs)
        w.held[old] = {"status": "active", "metadata": params_old["metadata"]}
        paid = {"id": old, "status": "active", "customer": params_old["customer"], "metadata": params_old["metadata"],
                "items": {"data": [{}]}}
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(dunning, "_barn_now_paid", fails_once)
            with pytest.raises(HTTPException):
                await w.event("customer.subscription.updated", paid, event_id="evt_paid_once")
            assert failed and (await _row(w, old))["dunning_stage"] == "none"       # stored before the lift failed
            assert await _stage(w, barn_id) == ("warning", False)
            code, _ = await w.event("customer.subscription.updated", paid, event_id="evt_paid_once")
        assert code == 200
        assert await _stage(w, barn_id) == ("none", False)
        await w.subscription_event("customer.subscription.updated", params_old, old, "past_due")
        assert await _stage(w, barn_id) == ("none", False)
        assert await _stage(w, w.workspace) == ("warning", False)
    _scenario(check, monkeypatch)


# ---------------------------------------------------------------------------------------------------------------------
# #960 round six (F1; the group lead's rulings, 18 Nov 2026): a restricted barn must be able to clear itself. The
# owner pays the $50 fee of the debt left on their own account from their OWN billing view, on a Checkout of its own;
# nothing about that debt is shown to the barn's other managers. The Checkout opens on the customer that went to the
# barn with the plan, so the shared-customer refusal lets this one case through and no other: the debt's row records
# the barn it holds, the person may bill that barn today, and no third account holds the customer. Checked when the
# fee is claimed and again when the session is created.
# ---------------------------------------------------------------------------------------------------------------------
class _FeeStripe(_BillingStripe):
    """``_BillingStripe`` plus what a fee-only Checkout is judged by: a session reads as paid once it is in ``paid``,
    and its lines are the ones it was created with. ``price_reads`` counts the reads of a plan price (the fee
    line's tax is read from one before a fee Checkout is created)."""
    def __init__(self):
        super().__init__()
        self.paid, self.price_reads = set(), 0
        outer, sessions = self, self.v1.checkout.sessions
        plain, plain_price = sessions.retrieve, self.v1.prices.retrieve

        def price(price_id, *args, **kwargs):
            outer.price_reads += 1
            return plain_price(price_id, *args, **kwargs)
        self.v1.prices.retrieve = price

        def retrieve(session_id, *args, **kwargs):
            session = plain(session_id, *args, **kwargs)
            if session_id in outer.paid:
                session.update(status="complete", payment_status="paid")
            return session

        class _Lines:
            def list(self, session_id, params=None, **_):
                made = outer.sessions[outer.session_ids.index(session_id)]
                return {"data": [{"amount_subtotal": line["price_data"]["unit_amount"] * line.get("quantity", 1),
                                  "amount_discount": 0,
                                  "price": {"product": {"metadata": dict(line["price_data"]["product_data"]["metadata"])}}}
                                 for line in made.get("line_items", []) if "price_data" in line]}
        sessions.retrieve = retrieve
        sessions.line_items = _Lines()


def _fee_world(w, monkeypatch):
    from core import dunning
    stripe = _FeeStripe()
    monkeypatch.setattr(S, "stripe_client", lambda *_a, **_k: stripe)
    monkeypatch.setattr(dunning, "stripe_client", lambda *_a, **_k: stripe)
    return stripe


async def _a_barn_held_by_an_old_debt_with_its_fee(w, stripe):
    """The old debt left on the person's own account holds the barn, and at day 46 the engine assesses its $50 fee
    (what the tick does on that day): a pending item on the customer that went to the barn with the plan."""
    from core import dunning
    params_old, old, _params_new, live = await _an_old_debt_then_a_new_plan(w, stripe)
    barn_id = await w.create_barn()
    started = datetime.fromisoformat((await _row(w, old))["dunning_started_at"])
    await dunning.sync_dunning_state(w.db, subscription_id=old, status="canceled", now=started + timedelta(days=46))
    assert (await _row(w, old)).get("dunning_fee_invoice_item_id") in stripe.items
    assert await _stage(w, barn_id) == ("suspended", False)
    return params_old, old, live, barn_id


async def _pay_the_fee_from_their_own_view(w):
    return await w.c.post("/api/subscriptions/reinstatement-fee/checkout", json={**ORIGIN, "scope": "own"})


async def _fee_checkout_completed(w, stripe, old):
    """Stripe's own events for the fee Checkout the owner just paid."""
    session_id, made = stripe.session_ids[-1], stripe.sessions[-1]
    stripe.paid.add(session_id)
    code, _ = await w.event("checkout.session.completed", {
        "id": session_id, "mode": "payment", "payment_status": "paid", "status": "complete", "customer": made["customer"],
        "payment_intent": "pi_fee_own_view", "amount_total": 5000, "currency": "usd", "metadata": made["metadata"]})
    assert code == 200
    assert made["metadata"]["dunning_fee_for"] == old


def _refused_as_shared(answer):
    detail = answer.json().get("detail")
    return answer.status_code == 409 and isinstance(detail, dict) and detail.get("code") == S.CUSTOMER_SHARED["code"]


def test_the_owner_pays_the_fee_of_the_debt_holding_their_barn_from_their_own_view_and_the_barn_lifts(monkeypatch):
    """The whole of F1. The owner's own view shows the fee, payable alone; the barn's view shows no debt at all. The
    fee Checkout opens on the old plan's customer (now the barn's), for the fee and nothing else. The old invoice
    paid, the barn is still held by the fee; the fee paid, the barn lifts."""
    from core import dunning

    async def check(w):
        stripe = _fee_world(w, monkeypatch)
        params_old, old, _live, barn_id = await _a_barn_held_by_an_old_debt_with_its_fee(w, stripe)
        own = (await w.me(scope="own")).get("debt")
        assert own and (own["fee_cents"], own["fee_only"]) == (dunning.REINSTATEMENT_FEE_CENTS, True), own
        assert "debt" not in await w.me()                           # the barn's view: no card, no amount
        opened = await _pay_the_fee_from_their_own_view(w)
        assert opened.status_code == 200, opened.text
        made = stripe.sessions[-1]
        assert (made["mode"], made["customer"], len(made["line_items"])) == ("payment", params_old["customer"], 1)
        await _the_old_invoice_is_paid(w, stripe, params_old, old)
        assert await _stage(w, barn_id) == ("suspended", False)    # the fee is still owed
        await _fee_checkout_completed(w, stripe, old)
        assert (await _row(w, old)).get("dunning_ended_owing") is False
        assert await _stage(w, barn_id) == ("none", False)
    _scenario(check, monkeypatch)


def test_another_manager_of_the_barn_is_shown_nothing_of_the_owners_old_debt(monkeypatch):
    """The debt is the owner's own account's. A second manager of the barn sees no card and no amount, on the barn's
    view or on their own, and has no fee to pay."""
    async def check(w):
        stripe = _fee_world(w, monkeypatch)
        _params_old, _old, _live, barn_id = await _a_barn_held_by_an_old_debt_with_its_fee(w, stripe)
        second = {**(await w.user()), "id": "u_second_manager", "email": "u_second_manager@example.test"}
        assert second["barn_id"] == barn_id
        await w.db.users.insert_one(dict(second))

        async def second_manager():
            return await w.db.users.find_one({"id": second["id"]}, {"_id": 0})
        app = FastAPI()
        app.include_router(S.build_router(db=w.db, get_current_user=second_manager), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            theirs = _World(client, w.db, w.stripe, w.held, second)
            assert "debt" not in await theirs.me()
            assert "debt" not in await theirs.me(scope="own")
            for scope in ({}, {"scope": "own"}):
                refused = await client.post("/api/subscriptions/reinstatement-fee/checkout", json={**ORIGIN, **scope})
                assert refused.status_code == 409 and "no reinstatement fee" in refused.text.lower(), refused.text
        assert all(made.get("mode") != "payment" for made in stripe.sessions)
    _scenario(check, monkeypatch)


def test_a_person_who_no_longer_manages_the_barn_cannot_open_the_fee_checkout_on_its_customer(monkeypatch):
    """Condition (ii): the exception is for a person who may bill that barn today. One who no longer manages it is
    refused as before, with the shared-customer words; nothing is sold and the fee goes back."""
    async def check(w):
        stripe = _fee_world(w, monkeypatch)
        _params_old, old, _live, _barn_id = await _a_barn_held_by_an_old_debt_with_its_fee(w, stripe)
        await w.db.users.update_one({"id": w.person["id"]}, {"$set": {"role": "horse_owner"}})
        before, reads = len(stripe.sessions), stripe.price_reads
        assert _refused_as_shared(await _pay_the_fee_from_their_own_view(w))
        assert len(stripe.sessions) == before
        assert (await _row(w, old)).get("dunning_fee_checkout_session_id") is None      # the fee went back
        # Refused at the claim, before anything more is asked of Stripe: the second check, just before the session
        # is created, is for what changes in between (Phase C: with the first check removed the same person was
        # still refused, only later).
        assert stripe.price_reads == reads
    _scenario(check, monkeypatch)


def test_a_third_account_also_holding_the_customer_refuses_the_fee_checkout(monkeypatch):
    """Condition (iii): only the person's own account and the barn the debt holds may hold the customer. A row billed
    to any other account that carries it (the shape from before 27 Oct 2026, written here as that code left it)
    refuses the Checkout as before."""
    async def check(w):
        stripe = _fee_world(w, monkeypatch)
        params_old, old, _live, _barn_id = await _a_barn_held_by_an_old_debt_with_its_fee(w, stripe)
        await w.db.subscriptions.insert_one({
            "id": "sub_on_a_third_account", "stripe_subscription_id": "sub_on_a_third_account", "status": "canceled",
            "barn_id": "barn_someone_elses", "stripe_customer_id": params_old["customer"]})
        before = len(stripe.sessions)
        assert _refused_as_shared(await _pay_the_fee_from_their_own_view(w))
        assert len(stripe.sessions) == before
        assert (await _row(w, old)).get("dunning_fee_checkout_session_id") is None
    _scenario(check, monkeypatch)


def test_a_debt_with_no_record_of_the_barn_it_holds_gets_no_fee_checkout_on_the_shared_customer(monkeypatch):
    """Condition (i): the record is written only by the move. A debt left on an account whose plan moved before this
    code has none (the named limit; built here by removing the record the move wrote, which is that state). It is
    not the barn's to dunning, so no fee-only Checkout is offered or opened for it on the barn's customer."""
    from core import dunning

    async def check(w):
        stripe = _fee_world(w, monkeypatch)
        _params_old, old, _live, _barn_id = await _a_barn_held_by_an_old_debt_with_its_fee(w, stripe)
        await w.db.subscriptions.update_one({"stripe_subscription_id": old}, {"$unset": {dunning.HOLDS_BARN_FIELD: ""}})
        assert (await w.me(scope="own"))["debt"]["fee_only"] is False
        before = len(stripe.sessions)
        refused = await _pay_the_fee_from_their_own_view(w)
        assert refused.status_code == 409, refused.text
        assert len(stripe.sessions) == before
    _scenario(check, monkeypatch)


def test_losing_the_right_to_bill_the_barn_between_the_claim_and_the_session_refuses_at_creation(monkeypatch):
    """The three conditions are asked when the fee is claimed and again just before the session is created. A person
    who stops managing the barn in between (here: while the fee line's tax is being read) is refused then; no session
    is created and the fee goes back."""
    async def check(w):
        stripe = _fee_world(w, monkeypatch)
        _params_old, old, _live, _barn_id = await _a_barn_held_by_an_old_debt_with_its_fee(w, stripe)
        real = S._tax_fee_line_like

        async def demoted_meanwhile(db, client, fee_claim, price_id):
            await w.db.users.update_one({"id": w.person["id"]}, {"$set": {"role": "horse_owner"}})
            return await real(db, client, fee_claim, price_id)
        before = len(stripe.sessions)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(S, "_tax_fee_line_like", demoted_meanwhile)
            assert _refused_as_shared(await _pay_the_fee_from_their_own_view(w))
        assert len(stripe.sessions) == before
        assert (await _row(w, old)).get("dunning_fee_checkout_session_id") is None
    _scenario(check, monkeypatch)



# ---------------------------------------------------------------------------------------------------------------------
# #960 Phase C (22 Nov 2026): the mutants that survived the run at a44bcc1b, each answered by the test it showed was
# missing. Real routes, webhooks, barn creation and engine, as above.
# ---------------------------------------------------------------------------------------------------------------------
def test_a_plan_that_ended_owing_nothing_is_not_recorded_as_holding_the_barn(monkeypatch):
    """The move records the barn only on plans left on the old account that have a stage: they are the ones that set
    the restriction it carries. A plan cancelled there while it was paid owes nothing and answers for nothing; its
    row carries no record after the move."""
    from core import dunning

    async def check(w):
        stripe = _billing_world(w, monkeypatch)
        params_first, first = await _bought(w, stripe)
        code, _ = await _cancel(w, params_first, first)               # cancelled while paid: no stage, no debt
        assert code == 200
        assert ((await _row(w, first)).get("dunning_stage") or "none") == "none"
        _params, live = await _bought(w, stripe)
        barn_id = await w.create_barn()
        assert ((await _row(w, live))["barn_id"], (await _row(w, first))["barn_id"]) == (barn_id, w.workspace)
        assert not (await _row(w, first)).get(dunning.HOLDS_BARN_FIELD)
        assert await _stage(w, barn_id) == ("none", False)
    _scenario(check, monkeypatch)


def test_a_put_right_of_the_barns_plan_does_not_send_a_plan_of_their_own_to_the_barn(monkeypatch):
    """The record is written only when the move carries the old account's restriction (the account held the plan
    that moves). Here the barn's plan moved long ago; the person's own plan, bought on their own account afterwards,
    is past due there. An update for the barn's plan, handled from a row read before the move, files it on the old
    account again, and the move puts it right. That second move carries no restriction, so the person's own plan
    still answers on their own account: its day-60 stage restricts that account and never the barn."""
    from core import dunning

    async def check(w):
        stripe = _billing_world(w, monkeypatch)
        params, live = await _bought(w, stripe)
        before_the_move = await _row(w, live)
        barn_id = await w.create_barn()
        own, own_id, _limits = await _a_plan_of_their_own(w, params)
        await w.subscription_event("customer.subscription.updated", own, own_id, "past_due")
        assert await _stage(w, w.workspace) == ("warning", False)
        real = H._resolve_subscription_local

        async def stale(_db, subscription_id):
            return dict(before_the_move) if subscription_id == live else await real(_db, subscription_id)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(H, "_resolve_subscription_local", stale)
            await w.subscription_event("customer.subscription.updated", params, live, "active")
        assert (await _row(w, live))["barn_id"] == barn_id            # put right
        assert not (await _row(w, own_id)).get(dunning.HOLDS_BARN_FIELD)
        started = datetime.fromisoformat((await _row(w, own_id))["dunning_started_at"])
        await dunning.sync_dunning_state(w.db, subscription_id=own_id, status="past_due", now=started + timedelta(days=60))
        assert await _stage(w, w.workspace) == ("restricted", True)
        assert await _stage(w, barn_id) == ("none", False)
    _scenario(check, monkeypatch)


def test_two_ended_debts_hold_one_barn_and_it_lifts_only_when_both_are_paid(monkeypatch):
    """Two plans that ended owing on the person's own account, one after the other, both hold the barn their
    restriction moved to. Paying one leaves the barn held by the other; paying both lifts it. (An ended debt beside
    a plan that is unpaid and not cancelled cannot arise this way: the checkout sells no further plan then.)"""
    from core import dunning

    async def check(w):
        stripe = _billing_world(w, monkeypatch)
        params_a, first, params_b, second = await _an_old_debt_then_a_new_plan(w, stripe)    # first: cancelled owing
        await w.subscription_event("customer.subscription.updated", params_b, second, "past_due")
        stripe.invoices[f"in_{second}"] = {"id": f"in_{second}", "subscription": second, "customer": params_b["customer"],
                                           "status": "open", "amount_remaining": 6999}
        await w.subscription_event("customer.subscription.updated", params_b, second, "unpaid")
        code, _ = await _cancel(w, params_b, second)
        assert code == 200 and (await _row(w, second)).get("dunning_ended_owing") is True
        _params_live, live = await _bought(w, stripe)
        barn_id = await w.create_barn()
        rows = [await _row(w, first), await _row(w, second), await _row(w, live)]
        assert [row["barn_id"] for row in rows] == [w.workspace, w.workspace, barn_id]
        assert [row.get(dunning.HOLDS_BARN_FIELD) for row in rows] == [barn_id, barn_id, None]
        await _the_old_invoice_is_paid(w, stripe, params_a, first)
        assert (await _row(w, first)).get("dunning_ended_owing") is False
        assert await _stage(w, barn_id) == ("warning", False)         # the second debt still holds it
        await _the_old_invoice_is_paid(w, stripe, params_b, second)
        assert await _stage(w, barn_id) == ("none", False)
    _scenario(check, monkeypatch)


async def _an_unpaid_plan_at_final_notice_then_a_new_plan(w, stripe):
    """As ``_an_old_debt_then_a_new_plan`` with the old plan not cancelled, but further behind: past due for 31 days
    (the engine at day 31, what the tick does then: final notice) before Stripe marks it unpaid. A plan is then
    bought again on the same account, which stays at final notice."""
    from core import dunning
    params_old, old = await _bought(w, stripe)
    await w.subscription_event("customer.subscription.updated", params_old, old, "past_due")
    stripe.invoices[f"in_{old}"] = {"id": f"in_{old}", "subscription": old, "customer": params_old["customer"],
                                    "status": "open", "amount_remaining": 6999}
    started = datetime.fromisoformat((await _row(w, old))["dunning_started_at"])
    await dunning.sync_dunning_state(w.db, subscription_id=old, status="past_due", now=started + timedelta(days=31))
    await w.subscription_event("customer.subscription.updated", params_old, old, "unpaid")
    params_new, live = await _bought(w, stripe)
    assert await _stage(w, w.workspace) == ("final_notice", False)
    return params_old, old, params_new, live


def test_paying_the_plan_that_holds_the_barn_leaves_the_barn_at_its_own_plans_stage(monkeypatch):
    """Final independent review, 22 Nov 2026 (blocking). The plan left unpaid on the person's own account holds the
    barn at final notice. The barn's own plan then falls behind too, at warning; the barn shows the higher stage.
    The unpaid plan is paid. The barn is not lifted (its own plan owes), and it must not keep the paid plan's
    stage: no later sync of its own plan at an unchanged stage would correct it. It shows its own plan's stage,
    and lifts when that plan is paid."""
    async def check(w):
        stripe = _billing_world(w, monkeypatch)
        params_old, old, params_new, live = await _an_unpaid_plan_at_final_notice_then_a_new_plan(w, stripe)
        barn_id = await w.create_barn()
        assert await _stage(w, barn_id) == ("final_notice", False)
        await w.subscription_event("customer.subscription.updated", params_new, live, "past_due")
        assert ((await _row(w, live))["dunning_stage"], await _stage(w, barn_id)) == ("warning", ("final_notice", False))
        await w.subscription_event("customer.subscription.updated", params_old, old, "active")       # paid at last
        assert (await _row(w, old))["dunning_stage"] == "none"
        assert await _stage(w, barn_id) == ("warning", False)
        await w.subscription_event("customer.subscription.updated", params_new, live, "active")
        assert await _stage(w, barn_id) == ("none", False)
    _scenario(check, monkeypatch)


def test_a_lift_overtaken_by_the_barns_own_plan_falling_behind_is_not_made(monkeypatch):
    """Final independent review, 22 Nov 2026. Two subscriptions now write one barn: the plan that holds it from the
    person's own account, and the barn's own plan. The held plan is paid; its recovery finds nothing else owed.
    Before its lift is written, the barn's own plan falls behind and stamps the barn, at the stage the barn already
    showed: no mirror changes, so a lift written "only on the barn as it was read" still goes through. Recovery
    therefore asks once more what is owed after its lift, and puts the barn's own plan's stage back. Without that
    the barn stayed lifted: its own plan's later syncs at an unchanged stage would never stamp it again."""
    from core import dunning

    async def check(w):
        stripe = _billing_world(w, monkeypatch)
        params_old, old, params_new, live = await _an_old_debt_then_a_new_plan(w, stripe, cancelled=False)
        barn_id = await w.create_barn()
        real, overtaken = dunning._barn_now_paid, []

        async def the_barns_plan_falls_behind_meanwhile(*args, **kwargs):
            paid = await real(*args, **kwargs)
            if paid and not overtaken:
                overtaken.append(True)
                await w.subscription_event("customer.subscription.updated", params_new, live, "past_due")
                assert await _stage(w, barn_id) == ("warning", False)        # the barn's own plan's stamp
            return paid
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(dunning, "_barn_now_paid", the_barns_plan_falls_behind_meanwhile)
            await w.subscription_event("customer.subscription.updated", params_old, old, "active")
        assert overtaken
        assert ((await _row(w, live))["dunning_stage"], await _stage(w, barn_id)) == ("warning", ("warning", False))
    _scenario(check, monkeypatch)


def test_a_recovery_finished_by_a_redelivery_does_not_lift_a_barn_whose_own_plan_fell_behind(monkeypatch):
    """The plan left unpaid on the person's own account holds the barn. The barn's own plan then falls behind too.
    The unpaid plan is paid; the lift of the barn fails and Stripe redelivers. The redelivery finishes that
    recovery by recovery's own rule: the barn is not lifted while its own plan is past due. The paid plan's hold is
    over all the same, and the barn lifts when its own plan is paid."""
    from core import dunning
    from fastapi import HTTPException

    async def check(w):
        stripe = _billing_world(w, monkeypatch)
        params_old, old, params_new, live = await _an_unpaid_plan_at_final_notice_then_a_new_plan(w, stripe)
        barn_id = await w.create_barn()
        await w.subscription_event("customer.subscription.updated", params_new, live, "past_due")
        assert await _stage(w, barn_id) == ("final_notice", False)    # the older debt's stage, the higher of the two
        real, failed = dunning._barn_now_paid, []

        async def fails_once(*args, **kwargs):
            if not failed:
                failed.append(True)
                raise ConnectionError("the store did not answer")
            return await real(*args, **kwargs)
        w.held[old] = {"status": "active", "metadata": params_old["metadata"]}
        paid = {"id": old, "status": "active", "customer": params_old["customer"], "metadata": params_old["metadata"],
                "items": {"data": [{}]}}
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(dunning, "_barn_now_paid", fails_once)
            with pytest.raises(HTTPException):
                await w.event("customer.subscription.updated", paid, event_id="evt_old_paid_once")
            code, _ = await w.event("customer.subscription.updated", paid, event_id="evt_old_paid_once")
        assert code == 200 and failed
        # Not lifted: its own plan is past due. And not left at the paid plan's stage: it shows its own plan's.
        assert await _stage(w, barn_id) == ("warning", False)
        assert not (await _row(w, old)).get(dunning.HOLDS_BARN_FIELD)
        await w.subscription_event("customer.subscription.updated", params_new, live, "active")
        assert await _stage(w, barn_id) == ("none", False)
    _scenario(check, monkeypatch)


async def _press_a_plan_of_their_own(w):
    """The plan Checkout for a personal plan, which bills the person's own account whatever barn they stand in."""
    return await w.c.post("/api/subscriptions/checkout",
                          json={"plan_tier_code": "individual_owner", "billing_cycle": "monthly", **ORIGIN})


def test_a_plan_pressed_on_their_own_account_opens_the_fee_alone_and_is_asked_again_before_the_session(monkeypatch):
    """The plan Checkout's fee-only branch, on the owner's own account. While the debt holding their barn has a
    fee, a plan pressed there opens the fee alone (never a second plan beside the barn's). It is the same Checkout
    on the barn's customer, so the same three conditions are asked, after the claim and again just before the
    session is created: an owner who stops managing the barn in between is refused then, and the fee goes back."""
    async def check(w):
        stripe = _fee_world(w, monkeypatch)
        params_old, old, _live, _barn_id = await _a_barn_held_by_an_old_debt_with_its_fee(w, stripe)
        opened = await _press_a_plan_of_their_own(w)
        assert opened.status_code == 200 and opened.json().get("fee_only") is True, opened.text
        made = stripe.sessions[-1]
        assert (made["mode"], made["customer"], len(made["line_items"])) == ("payment", params_old["customer"], 1)
        real = S._tax_fee_line_like

        async def demoted_meanwhile(db, client, fee_claim, price_id):
            await w.db.users.update_one({"id": w.person["id"]}, {"$set": {"role": "horse_owner"}})
            return await real(db, client, fee_claim, price_id)
        before = len(stripe.sessions)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(S, "_tax_fee_line_like", demoted_meanwhile)
            assert _refused_as_shared(await _press_a_plan_of_their_own(w))
        assert len(stripe.sessions) == before
    _scenario(check, monkeypatch)


def test_a_refused_fee_checkout_whose_fee_cannot_be_put_back_holds_the_claim_and_still_refuses(monkeypatch):
    """The refusal puts the fee back first. If that fails (Stripe does not answer when the pending item is made
    again), the claim is left held, to be recovered once it is abandoned, and the person is still refused with the
    same words: no session is created for someone who may not have one."""
    from core import dunning

    async def check(w):
        stripe = _fee_world(w, monkeypatch)
        _params_old, old, _live, _barn_id = await _a_barn_held_by_an_old_debt_with_its_fee(w, stripe)
        await w.db.users.update_one({"id": w.person["id"]}, {"$set": {"role": "horse_owner"}})

        def no_answer(params=None, options=None, **_):
            raise ConnectionError("Stripe did not answer")
        stripe.v1.invoice_items.create = no_answer
        before = len(stripe.sessions)
        assert _refused_as_shared(await _pay_the_fee_from_their_own_view(w))
        assert len(stripe.sessions) == before
        row = await _row(w, old)
        assert row.get(dunning.FEE_CLAIM_HELD) and str(row.get("dunning_fee_checkout_session_id")).startswith("claiming:")
    _scenario(check, monkeypatch)


def test_support_is_told_which_barn_a_paid_debt_still_restricts_and_where_the_debt_is_filed(client, isolated_app_database):
    """The alert for a settled debt whose lift keeps failing (``paid_barn_still_restricted``), through the admin
    route. The barn it names is the one still restricted: the barn the debt holds, which for a debt left on a
    person's own account is not the account its row is filed on. That account is named beside it, so support can
    find the debt. A debt that holds its own account names one account, as before. No Stripe id is shown. (The rows
    are written as ``core.dunning._lift_owed`` leaves them after two failed lifts; the group lead's ruling, 18 Nov
    2026: the alert names both.)"""
    from core import dunning
    from core.auth import hash_pwd
    from privileged_session_support import establish_privileged_session

    db = isolated_app_database
    admin_id = "plat_still_restricted_alert"
    db.users.insert_one({"id": admin_id, "email": f"{admin_id}@example.com", "full_name": "Platform", "role": "admin",
                         "platform_role": "billing_admin", "barn_id": None, "password_hash": hash_pwd("securepass1"),
                         "email_verified": True})
    token = establish_privileged_session(db, admin_id)
    failed = {"dunning_lift_pending": True, "dunning_lift_failures": 2, "dunning_lift_failed_at": "2026-11-20T10:00:00+00:00",
              "status": "canceled", "plan_tier_code": "starter_barn"}
    db.subscriptions.insert_one({"id": "sub_own_barn", "stripe_subscription_id": "sub_own_barn", "barn_id": "barn_own", **failed})
    db.subscriptions.insert_one({"id": "sub_left_on_account", "stripe_subscription_id": "sub_left_on_account",
                                 "barn_id": "acct_owner_someone", dunning.HOLDS_BARN_FIELD: "barn_they_created", **failed})
    alerts = client.get("/api/admin/portal/alerts", headers={"Authorization": f"Bearer {token}"}).json()
    items = alerts.get("items", alerts) if isinstance(alerts, dict) else alerts
    shown = sorted((a for a in items if a["key"] == "paid_barn_still_restricted"), key=lambda a: a["facility_id"])
    assert [(a["facility_id"], a.get("debt_account_id")) for a in shown] == [
        ("barn_own", None), ("barn_they_created", "acct_owner_someone")], shown
    assert all(a["severity"] == "critical" and a["count"] == 2 for a in shown)
    assert "sub_own_barn" not in str(shown) and "sub_left_on_account" not in str(shown)

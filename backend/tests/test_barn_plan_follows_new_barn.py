"""A barn plan bought before the barn exists belongs to the barn once it is created.

Lead, 13 Nov 2026. A public sign-up starts in a private workspace. A barn owner who pays for a barn plan there and
then creates their barn (POST /barn-access/create) got a new barn id, while the subscription, its Stripe customer and
the entitlements stayed on the private workspace: the barn they had paid for read as unpaid.

Real routers and MongoDB. The plan is bought through the real checkout route and delivered to the real webhook
writer; the barn is created through the real barn-access route; only the Stripe client is a stand-in. The acting
person is read from the database on every request, as get_current_user does, because creating a barn rewrites their
row.
"""
from __future__ import annotations

import asyncio
import os
import uuid

import httpx
import motor.motor_asyncio
from fastapi import FastAPI

from core import billing_workspace
from routes import barn_joining as B
from routes import subscriptions as S
from routes import subscriptions_webhook_handlers as H

ORIGIN = {"origin_url": "http://localhost:3000"}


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


def _signed_up_barn_owner(uid="u_barnowner", plan="starter_barn"):
    """The row POST /auth/signup stores for an Equine Facility Owner who chose a barn plan (routes/auth.py)."""
    person = {"id": uid, "role": "barn_owner", "role_status": "active", "email": f"{uid}@example.test",
              "full_name": "Barn Owner", "minor_status": "adult", "signup_source": "marketplace",
              "workspace": "private", "membership_tier": plan, "subscription_plan_code": plan,
              "subscription_status": "pending_payment", "profile_type": "equine_facility_owner"}
    person["barn_id"] = billing_workspace.personal_workspace_id(person)
    return person


def _scenario(check, monkeypatch):
    stripe, held = _Stripe(), {}
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_barn_plan")
    monkeypatch.setenv("APP_BASE_URL", "http://localhost:3000")
    monkeypatch.setattr(S, "stripe_client", lambda *_a, **_k: stripe)
    monkeypatch.setattr(H, "_retrieve_stripe_subscription", lambda sid: {
        "id": sid, "status": held[sid]["status"], "items": {"data": [{}]}, "metadata": held[sid]["metadata"]})

    async def run():
        mongo = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = mongo[f"{os.environ.get('DB_NAME', 'equinesync_test')}_barnplan_{uuid.uuid4().hex[:8]}"]
        owner = _signed_up_barn_owner()
        await db.users.insert_one(dict(owner))
        await db.plans.insert_many([{**tier, "active": True, "stripe_price_id_monthly": f"price_{tier['tier_code']}"}
                                    for tier in S.PLAN_CATALOG if tier["tier_code"] in S.SUBSCRIBABLE_TIERS])

        async def current():
            return await db.users.find_one({"id": owner["id"]}, {"_id": 0})

        async def buy(client, tier, status="trialing"):
            bought = await client.post("/api/subscriptions/checkout",
                                       json={"plan_tier_code": tier, "billing_cycle": "monthly", **ORIGIN})
            assert bought.status_code == 200, bought.text
            params = stripe.sessions[-1]
            sub_id = f"sub_{uuid.uuid4().hex[:10]}"
            held[sub_id] = {"status": status, "metadata": params["metadata"]}
            status_code, _ = await H.process_event(db, {
                "id": f"evt_{uuid.uuid4().hex[:10]}", "type": "checkout.session.completed",
                "data": {"object": {"mode": "subscription", "subscription": sub_id, "customer": params["customer"],
                                    "metadata": params["metadata"]}}})
            assert status_code == 200
            return sub_id

        app = FastAPI()
        app.include_router(S.build_router(db=db, get_current_user=current), prefix="/api")
        app.include_router(B.build_router(db=db, get_current_user=current), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                await check(client, db, owner, buy)
        finally:
            await mongo.drop_database(db.name)
            mongo.close()
    asyncio.run(run())


def test_a_barn_plan_bought_before_the_barn_exists_is_the_new_barns_plan(monkeypatch):
    async def check(client, db, owner, buy):
        workspace = billing_workspace.personal_workspace_id(owner)
        sub_id = await buy(client, "starter_barn")
        # Before the barn exists the plan is on the person's own workspace, which is the barn they manage.
        before = (await client.get("/api/subscriptions/me")).json()
        assert before["barn_id"] == workspace and before["subscription"]["plan_tier_code"] == "starter_barn"
        customer = (await db.barns.find_one({"id": workspace}))["stripe_customer_id"]

        created = await client.post("/api/barn-access/create", json={"name": "Oak Hill", "facility_type": "boarding"})
        assert created.status_code == 201, created.text
        barn_id = created.json()["barn"]["id"]
        person = await db.users.find_one({"id": owner["id"]}, {"_id": 0})
        assert (person["barn_id"], person["role"], person["workspace"]) == (barn_id, "barn_manager", "barn")

        # The barn they paid for reads as paid: its plan, its entitlements, and the Stripe customer that pays for it.
        after = (await client.get("/api/subscriptions/me")).json()
        barn = await db.barns.find_one({"id": barn_id}, {"_id": 0})
        stored = await db.subscriptions.find_one({"stripe_subscription_id": sub_id}, {"_id": 0})
        facts = {"me.barn_id": after.get("barn_id"), "me.subscription": (after.get("subscription") or {}).get("plan_tier_code"),
                 "barn.subscription_id": barn.get("subscription_id"), "barn.stripe_customer_id": barn.get("stripe_customer_id"),
                 "barn.subscription_tier_code": barn.get("subscription_tier_code"),
                 "barn.has_entitlements": bool(barn.get("subscription_entitlements")),
                 "subscription.barn_id": stored.get("barn_id")}
        assert facts == {"me.barn_id": barn_id, "me.subscription": "starter_barn",
                         "barn.subscription_id": stored["id"], "barn.stripe_customer_id": customer,
                         "barn.subscription_tier_code": "starter_barn", "barn.has_entitlements": True,
                         "subscription.barn_id": barn_id}, facts
        # One plan, in one place: the workspace they left no longer shows it as a plan of their own.
        own = (await client.get("/api/subscriptions/me", params={"scope": "own"})).json()
        assert own["subscription"] is None, own
    _scenario(check, monkeypatch)

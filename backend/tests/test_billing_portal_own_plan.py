"""Anyone who pays through Stripe for a plan on their own account can open the portal for that plan, and only that one.

Lead's ruling, 13 Nov 2026. Before this, POST /subscriptions/customer-portal let in barn management, or a horse owner
on an owner plan: a trainer, provider or rider who paid through Checkout got 403, and so had no way to cancel. The
portal, GET /subscriptions/me and GET /billing/usage also resolved a facility trainer or rider to the FACILITY's row.

"Own" means all three: the caller's personal workspace (derived from the user id, never barn_id), the subscription
that workspace points at, and that subscription's owner_user_id being the caller.

Real router and MongoDB. Every plan is bought through the real checkout route and delivered to the real webhook
writer; only the Stripe client is a stand-in.
"""
from __future__ import annotations

import asyncio
import os
import uuid

import httpx
import motor.motor_asyncio
import pytest
from fastapi import FastAPI

from core import active_barn, billing_access, billing_workspace
from core import store_subscriptions as stores
from routes import subscriptions as S
from routes import subscriptions_webhook_handlers as H

FACILITY = "barn_facility"
ORIGIN = {"origin_url": "http://localhost:3000"}
DENIED = "Owner / Barn Manager access required"


class _Stripe:
    """Records what the product asks Stripe for; answers with ids."""
    def __init__(self):
        self.sessions, self.portals, self.by_id = [], [], {}
        outer = self

        class _Customers:
            def create(self, params=None, **_):
                return {"id": f"cus_{uuid.uuid4().hex[:10]}"}

        class _CheckoutSessions:
            def create(self, params=None, **_):
                outer.sessions.append(params)
                made = {"id": f"cs_{uuid.uuid4().hex[:8]}", "url": "https://stripe.test/checkout", "status": "open",
                        "subscription": None}
                outer.by_id[made["id"]] = made
                return dict(made)

            def retrieve(self, session_id, **_):     # read by the one-Checkout-in-flight guard
                return dict(outer.by_id[session_id])

            def expire(self, session_id, **_):
                outer.by_id[session_id]["status"] = "expired"
                return dict(outer.by_id[session_id])

        class _PortalSessions:
            def create(self, params=None, **_):
                outer.portals.append(params)
                return {"url": "https://stripe.test/portal"}

        class _NS:
            pass
        self.v1 = _NS()
        self.v1.customers = _Customers()
        self.v1.checkout = _NS()
        self.v1.checkout.sessions = _CheckoutSessions()
        self.v1.billing_portal = _NS()
        self.v1.billing_portal.sessions = _PortalSessions()


def _solo(uid, role, **extra):
    person = {"id": uid, "role": role, "minor_status": "adult", "email": f"{uid}@example.test", **extra}
    person["barn_id"] = billing_workspace.personal_workspace_id(person)
    return person


def _at_facility(uid, role, **extra):
    return {"id": uid, "role": role, "barn_id": FACILITY, "minor_status": "adult", "email": f"{uid}@example.test", **extra}


PEOPLE = {
    "facility trainer": (_at_facility("u_ftrainer", "trainer"), "trainer_no_lesson"),
    "solo trainer": (_solo("u_strainer", "trainer"), "trainer_no_lesson"),
    "solo provider": (_solo("u_sprovider", "service_provider"), "service_provider_premium"),
    "solo farrier": (_solo("u_sfarrier", "farrier"), "service_provider_premium"),
    "facility rider": (_at_facility("u_rider", "rider"), "individual_owner"),
    "facility horse owner": (_at_facility("u_owner", "horse_owner"), "individual_owner"),
    "solo horse owner": (_solo("u_sowner", "horse_owner"), "private_owner_plus"),
}
MANAGER = _at_facility("u_manager", "barn_manager")
GROOM = _at_facility("u_groom", "groom")


class _World:
    """One scenario's app, database, Stripe stand-in and acting person."""
    def __init__(self, client, db, stripe, held):
        self.c, self.db, self.stripe, self._held, self.actor = client, db, stripe, held, None

    def workspace(self, person):
        return billing_workspace.personal_workspace_id(person)

    async def customer(self, account_id):
        return (await self.db.barns.find_one({"id": account_id}) or {}).get("stripe_customer_id")

    async def buy(self, person, tier, status="active"):
        """The real checkout route as ``person``, then checkout.session.completed to the real webhook writer."""
        self.actor = person
        before = len(self.stripe.sessions)
        bought = await self.c.post("/api/subscriptions/checkout", json={"plan_tier_code": tier, "billing_cycle": "monthly", **ORIGIN})
        assert bought.status_code == 200 and len(self.stripe.sessions) == before + 1, bought.text
        params = self.stripe.sessions[-1]
        sub_id = f"sub_{uuid.uuid4().hex[:10]}"
        self._held[sub_id] = {"status": status, "metadata": params["metadata"]}
        session_id = bought.json()["session_id"]
        self.stripe.by_id[session_id].update(status="complete", subscription=sub_id)     # paid
        status_code, _ = await H.process_event(self.db, {
            "id": f"evt_{uuid.uuid4().hex[:10]}", "type": "checkout.session.completed",
            "data": {"object": {"id": session_id, "mode": "subscription", "subscription": sub_id,
                                "customer": params["customer"], "metadata": params["metadata"]}}})
        assert status_code == 200
        return sub_id

    async def portal(self, person, **body):
        """POST the portal as ``person``; returns the response and the customer Stripe was asked for (or None)."""
        self.actor = person
        before = len(self.stripe.portals)
        response = await self.c.post("/api/subscriptions/customer-portal", json={**ORIGIN, **body})
        opened = self.stripe.portals[before:]
        assert len(opened) == (1 if response.status_code == 200 else 0), response.text
        return response, (opened[0]["customer"] if opened else None)

    async def me(self, person, **params):
        self.actor = person
        return await self.c.get("/api/subscriptions/me", params=params)

    async def usage(self, person, **params):
        self.actor = person
        return await self.c.get("/api/billing/usage", params=params)


def _scenario(check, monkeypatch):
    stripe, held = _Stripe(), {}
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_own_plan")
    monkeypatch.setenv("APP_BASE_URL", "http://localhost:3000")
    monkeypatch.setattr(S, "stripe_client", lambda *_a, **_k: stripe)
    monkeypatch.setattr(H, "_retrieve_stripe_subscription", lambda sid: {
        "id": sid, "status": held[sid]["status"], "items": {"data": [{}]}, "metadata": held[sid]["metadata"]})

    async def run():
        mongo = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = mongo[f"{os.environ.get('DB_NAME', 'equinesync_test')}_ownplan_{uuid.uuid4().hex[:8]}"]
        await db.users.insert_many([dict(p) for p, _ in PEOPLE.values()] + [dict(MANAGER), dict(GROOM)])
        await db.barns.insert_one({"id": FACILITY, "name": "Facility"})
        await db.plans.insert_many([{**tier, "active": True, "stripe_price_id_monthly": f"price_{tier['tier_code']}"}
                                    for tier in S.PLAN_CATALOG if tier["tier_code"] in S.SUBSCRIBABLE_TIERS])
        world = _World(None, db, stripe, held)

        async def current():
            return dict(world.actor)
        app = FastAPI()
        app.include_router(S.build_router(db=db, get_current_user=current), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                world.c = client
                # The facility has a paid plan and a Stripe customer of its own, bought by its manager.
                await world.buy(MANAGER, "starter_barn")
                world.facility_customer = await world.customer(FACILITY)
                assert world.facility_customer
                await check(world)
        finally:
            await mongo.drop_database(db.name)
            mongo.close()
    asyncio.run(run())


PAYERS = ["facility trainer", "solo trainer", "solo provider", "solo farrier", "facility rider"]


@pytest.mark.parametrize("who", PAYERS)
def test_a_trainer_provider_or_rider_who_pays_opens_the_portal_for_their_own_plan(monkeypatch, who):
    person, tier = PEOPLE[who]

    async def check(w):
        sub_id = await w.buy(person, tier)
        own_customer = await w.customer(w.workspace(person))
        assert own_customer and own_customer != w.facility_customer
        row = await w.db.subscriptions.find_one({"id": sub_id})
        assert row["barn_id"] == w.workspace(person) and row["owner_user_id"] == person["id"]
        response, customer = await w.portal(person)
        assert response.status_code == 200 and response.json() == {"url": "https://stripe.test/portal"}, response.text
        assert customer == own_customer
    _scenario(check, monkeypatch)


@pytest.mark.parametrize("who", ["facility trainer", "facility rider"])
def test_a_facility_trainer_or_rider_never_receives_the_facilitys_portal(monkeypatch, who):
    person, tier = PEOPLE[who]

    async def check(w):
        # With no plan of their own: refused, and Stripe is never asked, though the facility has a customer.
        refused, customer = await w.portal(person)
        assert refused.status_code == 403 and refused.json()["detail"] == DENIED and customer is None
        await w.buy(person, tier)
        response, customer = await w.portal(person)
        assert response.status_code == 200
        assert customer == await w.customer(w.workspace(person)) and customer != w.facility_customer
        # Staff with no plan of their own are refused the same way.
        refused, customer = await w.portal(GROOM)
        assert refused.status_code == 403 and customer is None
    _scenario(check, monkeypatch)


def test_a_former_manager_who_bought_the_barns_plan_cannot_open_its_portal_as_a_trainer(monkeypatch):
    """They are still that subscription's owner_user_id; ownership alone must not be the rule."""
    async def check(w):
        facility_plan = await w.db.subscriptions.find_one({"barn_id": FACILITY})
        assert facility_plan["owner_user_id"] == MANAGER["id"]
        now_a_trainer = {**MANAGER, "role": "trainer"}
        await w.db.users.update_one({"id": MANAGER["id"]}, {"$set": {"role": "trainer"}})
        refused, customer = await w.portal(now_a_trainer)
        assert refused.status_code == 403 and refused.json()["detail"] == DENIED and customer is None
        mine = await w.me(now_a_trainer)
        assert mine.status_code == 200 and mine.json()["subscription"] is None
        assert mine.json()["barn_id"] == w.workspace(now_a_trainer) != FACILITY
    _scenario(check, monkeypatch)


@pytest.mark.parametrize("role", ["barn_manager", "barn_owner", "admin"])
def test_managers_and_barn_owners_keep_the_barns_portal_as_today(monkeypatch, role):
    async def check(w):
        manager = {**MANAGER, "role": role}
        response, customer = await w.portal(manager)
        assert response.status_code == 200 and customer == w.facility_customer
        mine = (await w.me(manager)).json()
        assert mine["barn_id"] == FACILITY and mine["subscription"]["plan_tier_code"] == "starter_barn"
        assert mine["account"] == {"scope": "barn"}
        assert (await w.usage(manager)).json()["plan_tier_code"] == "starter_barn"
    _scenario(check, monkeypatch)


def test_a_manager_with_a_plan_of_their_own_opens_each_portal_by_its_scope(monkeypatch):
    async def check(w):
        refused, customer = await w.portal(MANAGER, scope="own")     # no plan of their own yet
        assert refused.status_code == 403 and refused.json()["detail"] == S.NO_OWN_PLAN and customer is None
        await w.buy(MANAGER, "trainer_lesson_15")                      # a personal tier bills the manager's own workspace
        own_customer = await w.customer(w.workspace(MANAGER))
        assert own_customer and own_customer != w.facility_customer
        assert (await w.portal(MANAGER))[1] == w.facility_customer     # the barn's by default, as today
        assert (await w.portal(MANAGER, scope="own"))[1] == own_customer
        barn_view, own_view = (await w.me(MANAGER)).json(), (await w.me(MANAGER, scope="own")).json()
        assert barn_view["subscription"]["plan_tier_code"] == "starter_barn" and barn_view["barn_id"] == FACILITY
        assert own_view["subscription"]["plan_tier_code"] == "trainer_lesson_15"
        assert own_view["barn_id"] == w.workspace(MANAGER) and own_view["account"]["scope"] == "own"
    _scenario(check, monkeypatch)


@pytest.mark.parametrize("scope", ["barn", "", "OWN", "all"])
def test_any_scope_but_own_is_refused_and_never_falls_back_to_the_barn(monkeypatch, scope):
    async def check(w):
        for person in (MANAGER, PEOPLE["facility trainer"][0]):
            refused, customer = await w.portal(person, scope=scope)
            assert refused.status_code == 422 and refused.json()["detail"]["code"] == "billing_scope_invalid"
            assert customer is None
            assert (await w.me(person, scope=scope)).status_code == 422
            assert (await w.usage(person, scope=scope)).status_code == 422
    _scenario(check, monkeypatch)


@pytest.mark.parametrize("who", ["facility horse owner", "solo horse owner"])
def test_horse_owners_who_open_the_portal_today_still_do(monkeypatch, who):
    person, tier = PEOPLE[who]

    async def check(w):
        await w.buy(person, tier)
        response, customer = await w.portal(person)
        assert response.status_code == 200 and customer == await w.customer(w.workspace(person)) != w.facility_customer
        mine = (await w.me(person)).json()
        assert mine["subscription"]["plan_tier_code"] == tier and mine["barn_id"] == w.workspace(person)
    _scenario(check, monkeypatch)


@pytest.mark.parametrize("role_there", ["horse_owner", "rider"])
def test_an_owner_standing_in_a_facility_as_its_client_opens_the_portal_for_their_own_plan(monkeypatch, role_there):
    """X-Active-Barn puts the request in the facility with the role held there (core.active_barn). As a horse_owner
    there this passed before; as a rider there it was refused, because the facility's row was resolved."""
    home = _solo("u_client", "horse_owner")

    async def check(w):
        await w.db.users.insert_one(dict(home))
        await w.buy(home, "individual_owner")
        await w.db.account_memberships.insert_one({
            "id": "am_client", "user_id": home["id"], "barn_id": FACILITY, "role": role_there,
            "account_type": "facility", "membership_status": "active", "role_status": "active"})
        standing = dict(home)
        await active_barn.apply_active_barn(w.db, standing, FACILITY)
        assert standing["barn_id"] == FACILITY and standing["role"] == role_there
        response, customer = await w.portal(standing)
        assert response.status_code == 200 and customer == await w.customer(w.workspace(home)) != w.facility_customer
        return standing
    _scenario(check, monkeypatch)


@pytest.mark.parametrize("role_there", ["horse_owner", "rider"])
def test_an_owner_standing_in_a_facility_as_its_client_reads_their_own_plan(monkeypatch, role_there):
    home = _solo("u_client", "horse_owner")

    async def check(w):
        await w.db.users.insert_one(dict(home))
        await w.buy(home, "individual_owner")
        await w.db.account_memberships.insert_one({
            "id": "am_client", "user_id": home["id"], "barn_id": FACILITY, "role": role_there,
            "account_type": "facility", "membership_status": "active", "role_status": "active"})
        standing = dict(home)
        await active_barn.apply_active_barn(w.db, standing, FACILITY)
        mine = (await w.me(standing)).json()
        assert mine["subscription"]["plan_tier_code"] == "individual_owner" and mine["barn_id"] == w.workspace(home)
        assert mine["account"] == {"scope": "own", "in_barn": True, "plan_awaiting_payment": None}
    _scenario(check, monkeypatch)


def test_the_portals_customer_is_the_personal_workspaces_never_one_carried_on_a_subscription_row(monkeypatch):
    """An old personal plan row can carry a barn's customer id (founder item 21g). The row is not the source."""
    person, tier = PEOPLE["facility trainer"]

    async def check(w):
        sub_id = await w.buy(person, tier)
        own_customer = await w.customer(w.workspace(person))
        await w.db.subscriptions.update_one({"id": sub_id}, {"$set": {"stripe_customer_id": w.facility_customer}})
        response, customer = await w.portal(person)
        assert response.status_code == 200 and customer == own_customer != w.facility_customer
        # With no customer on the workspace itself, the one on the subscription row is still not used.
        await w.db.barns.update_one({"id": w.workspace(person)}, {"$unset": {"stripe_customer_id": ""}})
        refused, customer = await w.portal(person)
        assert refused.status_code == 400 and customer is None
    _scenario(check, monkeypatch)


def test_a_personal_workspace_that_shares_its_customer_with_another_account_is_refused(monkeypatch):
    """Before 27 Oct 2026 a non-manager's checkout could stamp its customer on a facility row. Opening that customer's
    portal could show the other account's billing, so the person's own portal is refused until it is sorted out."""
    person, tier = PEOPLE["facility trainer"]

    async def check(w):
        await w.buy(person, tier)
        await w.db.barns.update_one({"id": w.workspace(person)}, {"$set": {"stripe_customer_id": w.facility_customer}})
        refused, customer = await w.portal(person)
        assert refused.status_code == 409 and refused.json()["detail"] == S.CUSTOMER_SHARED and customer is None
    _scenario(check, monkeypatch)


def test_a_customer_that_sits_only_on_another_accounts_row_is_refused(monkeypatch):
    """The state the 27 Oct 2026 fix left behind: a non-manager's checkout stamped THEIR customer on the facility's
    row. No plan billed to the facility carries it (the person's plan is filed on their own account), so the other
    account's row is the only thing that says the customer is shared. That alone refuses the person's own portal.
    (#1462's mutant S12: the test above also has a plan billed elsewhere carrying the customer, so it passed with the
    check of the other account's row removed.)"""
    person, tier = PEOPLE["facility trainer"]

    async def check(w):
        await w.buy(person, tier)
        own_customer = await w.customer(w.workspace(person))
        assert own_customer and own_customer != w.facility_customer
        await w.db.barns.update_one({"id": FACILITY}, {"$set": {"stripe_customer_id": own_customer}})
        # Only the row: no plan billed to another account carries this customer.
        assert await w.db.subscriptions.find_one(
            {"stripe_customer_id": own_customer, "barn_id": {"$ne": w.workspace(person)}}) is None
        assert await billing_workspace.customer_on_another_account(w.db, own_customer, w.workspace(person))
        refused, customer = await w.portal(person)
        assert refused.status_code == 409 and refused.json()["detail"] == S.CUSTOMER_SHARED and customer is None
    _scenario(check, monkeypatch)


def test_another_persons_plan_is_never_reachable_through_a_pointer(monkeypatch):
    trainer, tier = PEOPLE["facility trainer"]
    other, other_tier = PEOPLE["solo trainer"]

    async def check(w):
        others_sub = await w.buy(other, other_tier)
        facility_sub = (await w.db.barns.find_one({"id": FACILITY}))["subscription_id"]
        await w.db.barns.update_one({"id": w.workspace(trainer)}, {"$set": {
            "id": w.workspace(trainer), "stripe_customer_id": "cus_trainer_own", **S._personal_row_fields(trainer)}}, upsert=True)
        for pointer in (others_sub, facility_sub):
            # The trainer's workspace points at a plan billed to another account.
            await w.db.barns.update_one({"id": w.workspace(trainer)}, {"$set": {"subscription_id": pointer}})
            refused, customer = await w.portal(trainer)
            assert refused.status_code == 403 and customer is None
            assert (await w.me(trainer)).json()["subscription"] is None
            assert (await w.usage(trainer)).json()["plan_tier_code"] == "free"
        # Billed to the trainer's own workspace, but owned by someone else.
        mine = await w.buy(trainer, tier)
        await w.db.subscriptions.update_one({"id": mine}, {"$set": {"owner_user_id": other["id"]}})
        refused, customer = await w.portal(trainer)
        assert refused.status_code == 403 and customer is None
        assert (await w.me(trainer)).json()["subscription"] is None
    _scenario(check, monkeypatch)


def test_store_subscriptions_and_minors_are_refused_as_today(monkeypatch):
    trainer, _tier = PEOPLE["facility trainer"]

    async def check(w):
        # A plan the App Store sold is managed there: 409, and Stripe is never asked.
        workspace = w.workspace(trainer)
        row = stores.subscription_row_from_store_purchase(
            account_id=workspace, owner_user_id=trainer["id"], store="app_store",
            product_id="com.equinesync.app.trainer_no_lesson.monthly", status="active", environment="sandbox")
        await w.db.subscriptions.insert_one(dict(row))
        await w.db.barns.update_one({"id": workspace}, {"$set": {
            "subscription_id": row["id"], "stripe_customer_id": "cus_left_over", **S._personal_row_fields(trainer)}}, upsert=True)
        refused, customer = await w.portal(trainer)
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "subscription_source_conflict"
        assert customer is None
        # A minor is refused first on all three, whatever their role and whatever they hold.
        for minor in ({**trainer, "minor_status": "minor_13_to_17"}, {**PEOPLE["facility rider"][0], "minor_status": "minor_13_to_17"},
                      {**MANAGER, "minor_status": "minor_13_to_17"}):
            refused, customer = await w.portal(minor)
            assert refused.status_code == 403 and refused.json()["detail"] == billing_access.REFUSAL and customer is None
            for read in (await w.me(minor), await w.usage(minor)):
                assert read.status_code == 403 and read.json()["detail"] == billing_access.REFUSAL
    _scenario(check, monkeypatch)


def test_a_rider_whose_age_is_not_on_record_is_refused_and_an_adult_rider_is_not(monkeypatch):
    """Riders are the one role added here that can be a minor. No age on record (an invited rider before 31 Oct 2026)
    is not treated as adult for billing: refused on all three, with the minor refusal."""
    rider, tier = PEOPLE["facility rider"]
    unknown = {k: v for k, v in rider.items() if k != "minor_status"}

    async def check(w):
        await w.buy(rider, tier)
        for read in (await w.me(unknown), await w.usage(unknown)):
            assert read.status_code == 403 and read.json()["detail"] == billing_access.REFUSAL
        refused, customer = await w.portal(unknown)
        assert refused.status_code == 403 and refused.json()["detail"] == billing_access.REFUSAL and customer is None
        assert (await w.me(rider)).status_code == 200 and (await w.portal(rider))[0].status_code == 200
        # Every other role with no age fields is an adult, as before.
        trainer, trainer_tier = PEOPLE["solo trainer"]
        ageless = {k: v for k, v in trainer.items() if k != "minor_status"}
        await w.buy(trainer, trainer_tier)
        assert (await w.portal(ageless))[0].status_code == 200
    _scenario(check, monkeypatch)


def test_subscriptions_me_and_usage_show_a_facility_trainers_own_plan_never_the_facilitys(monkeypatch):
    trainer, tier = PEOPLE["facility trainer"]

    async def check(w):
        # No plan of their own: their own (empty) account, not the facility's plan and not a refusal.
        mine, usage = await w.me(trainer), await w.usage(trainer)
        assert mine.status_code == 200 and usage.status_code == 200
        assert mine.json() == {"barn_id": w.workspace(trainer), "subscription": None, "stripe_plan_in_force": False, "plan_in_force_tiers": [],
                               "checkout_open": True, "account": {"scope": "own", "in_barn": True, "plan_awaiting_payment": None}}
        assert usage.json()["plan_tier_code"] == "free"
        assert await w.db.barns.count_documents({"id": w.workspace(trainer)}) == 0     # a read creates no row
        await w.buy(trainer, tier)
        mine = (await w.me(trainer)).json()
        assert mine["barn_id"] == w.workspace(trainer) and mine["subscription"]["plan_tier_code"] == tier
        assert mine["subscription"]["status"] == "active" and mine["account"]["scope"] == "own"
        for raw in ("id", "stripe_customer_id", "stripe_subscription_id", "stripe_price_id"):
            assert raw not in mine["subscription"]
        assert (await w.usage(trainer)).json()["plan_tier_code"] == tier
    _scenario(check, monkeypatch)


def test_the_own_account_view_says_whether_they_are_in_a_barn_and_whether_a_chosen_plan_is_unpaid(monkeypatch):
    """The Billing page words "no plan of your own" three ways, and each has to be true of the person."""
    in_barn, _ = PEOPLE["facility trainer"]
    solo, solo_tier = PEOPLE["solo provider"]
    chose = {**solo, "subscription_status": "pending_payment", "subscription_plan_code": solo_tier}   # as sign-up leaves it

    async def account(w, person):
        return (await w.me(person)).json()["account"]

    async def check(w):
        assert await account(w, in_barn) == {"scope": "own", "in_barn": True, "plan_awaiting_payment": None}
        assert await account(w, solo) == {"scope": "own", "in_barn": False, "plan_awaiting_payment": None}
        assert await account(w, chose) == {"scope": "own", "in_barn": False, "plan_awaiting_payment": solo_tier,
                                           "awaiting_trial_days": S.TRIAL_DAYS, "awaiting_tax_at_checkout": False}
        # The pay button says whether today is charged, so the view carries the trial its Checkout will have, by
        # checkout's own rule: 14 days, none for a provider a barn or owner invited, and unknown (None, so the page
        # promises nothing) when the invite cannot be read.
        trainer = {**PEOPLE["solo trainer"][0], "subscription_status": "pending_payment",
                   "subscription_plan_code": "trainer_lesson_15"}
        assert (await account(w, trainer))["awaiting_trial_days"] == S.TRIAL_DAYS
        assert (await account(w, {**chose, "via_invite_id": "inv_1"}))["awaiting_trial_days"] == 0
        with pytest.MonkeyPatch.context() as patch:
            async def unreadable(*_a, **_k):
                raise S.TrialEligibilityUnavailable("store")
            patch.setattr(S, "provider_was_invited", unreadable)
            assert (await account(w, chose))["awaiting_trial_days"] is None
            assert (await account(w, trainer))["awaiting_trial_days"] == S.TRIAL_DAYS   # only the provider plan asks
        assert "awaiting_trial_days" not in await account(w, solo)
        # What checkout changes on a live session, by checkout's own predicates (independent review, 13 Nov 2026).
        # With automatic tax on, the price the page shows is before tax, so the page is told.
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("STRIPE_LIVE_AUTOMATIC_TAX_ENABLED", "true")
            assert (await account(w, chose))["awaiting_tax_at_checkout"] is False      # a test key: never taxed
            patch.setenv("STRIPE_API_KEY", "sk_live_never_called")
            assert (await account(w, chose))["awaiting_tax_at_checkout"] is True
        # A founder proof must produce one real charge, so its Checkout carries no trial: the page must not say
        # "You are not charged today" to the platform billing role who is about to be charged.
        with pytest.MonkeyPatch.context() as patch:
            staff = {**trainer, "platform_role": "super_admin"}
            patch.setenv("STRIPE_LIVE_FOUNDER_CHECKOUT_PROOF_ENABLED", "true")
            patch.setattr(S.privileged_session, "ok", lambda user: True)
            assert (await account(w, staff))["awaiting_trial_days"] == S.TRIAL_DAYS     # a test key: the trial stands
            patch.setenv("STRIPE_API_KEY", "sk_live_never_called")
            assert (await account(w, staff))["awaiting_trial_days"] == 0
            assert (await account(w, trainer))["awaiting_trial_days"] == S.TRIAL_DAYS   # a customer keeps their trial
            patch.setattr(S.privileged_session, "ok", lambda user: False)
            assert (await account(w, staff))["awaiting_trial_days"] == S.TRIAL_DAYS     # no privileged session: no proof
        # A free choice, or a status other than pending_payment, is not a plan waiting to be paid for.
        assert (await account(w, {**chose, "subscription_plan_code": "service_provider_free"}))["plan_awaiting_payment"] is None
        assert (await account(w, {**chose, "subscription_status": "free"}))["plan_awaiting_payment"] is None
        # A legacy account with no barn reads barn_id "primary" (core.tenancy); with no such barn they are in none.
        assert await w.db.barns.count_documents({"id": "primary"}) == 0
        assert (await account(w, {**solo, "barn_id": "primary"}))["in_barn"] is False
        # A barn whose profile still lives in the older collection exists all the same (core.tenancy.find_barn_doc).
        await w.db.barn.insert_one({"id": "barn_unmigrated", "name": "Old Mill"})
        assert (await account(w, {**solo, "barn_id": "barn_unmigrated"}))["in_barn"] is True
        # Once paid, the plan itself shows; the user row is never updated, and the page must not say "not active yet".
        sub_id = await w.buy(chose, solo_tier)
        paid = (await w.me(chose)).json()
        assert paid["subscription"]["plan_tier_code"] == solo_tier and paid["account"]["plan_awaiting_payment"] is None
        # After that plan ends (the webhooks clear the pointer and keep the row), it is still not "waiting to be paid".
        await H._mirror_inactive_subscription_to_barn(w.db, barn_id=w.workspace(chose), stripe_subscription_id=sub_id)
        ended = (await w.me(chose)).json()
        assert ended["subscription"] is None and ended["account"]["plan_awaiting_payment"] is None
    _scenario(check, monkeypatch)


async def _checkout_as(w, person, tier):
    """POST /subscriptions/checkout as the page's pay button sends it. Returns the response and what Stripe was asked."""
    w.actor = person
    before = len(w.stripe.sessions)
    response = await w.c.post("/api/subscriptions/checkout", json={"plan_tier_code": tier, "billing_cycle": "monthly", **ORIGIN})
    return response, w.stripe.sessions[before:]


def _chose_at_sign_up(person, tier, **extra):
    return {**person, "subscription_status": "pending_payment", "subscription_plan_code": tier, **extra}


@pytest.mark.parametrize("role_status", ["pending_review", "rejected"])
def test_an_account_awaiting_review_or_rejected_is_sold_nothing_and_the_page_is_told(monkeypatch, role_status):
    """Lead, 13 Nov 2026. A held or rejected account reaches this router and nothing of the product
    (core.auth.pending_account_blocked). The pay button's Checkout would have started a trial and charged the card at
    day 14 while every product route still answered "awaiting review", and a rejected account could subscribe.
    Checkout refuses before anything is created, and /subscriptions/me tells the page so it offers no button."""
    from core.auth import PENDING_REFUSAL
    provider, tier = PEOPLE["solo provider"]
    held = _chose_at_sign_up(provider, tier, role_status=role_status)

    async def check(w):
        account = (await w.me(held)).json()["account"]
        assert account["plan_awaiting_payment"] == tier and account["awaiting_review"] is True
        refused, asked = await _checkout_as(w, held, tier)
        assert refused.status_code == 403 and refused.json()["detail"] == PENDING_REFUSAL and asked == []
        assert await w.db.barns.count_documents({"id": w.workspace(held)}) == 0     # no account row, so no customer either
        # Approved, the same person is told nothing about a review and is sold the plan.
        approved = {**held, "role_status": "active"}
        assert "awaiting_review" not in (await w.me(approved)).json()["account"]
        await w.buy(approved, tier)
        # Held again with a plan they already have: managing or cancelling it stays open (the portal, as for #1456).
        opened, customer = await w.portal(held)
        assert opened.status_code == 200 and customer == await w.customer(w.workspace(held))
        again, asked = await _checkout_as(w, held, tier)
        assert again.status_code == 403 and asked == []                              # and still nothing new is sold
    _scenario(check, monkeypatch)


@pytest.mark.parametrize("who", ["a trainer who signed up", "a provider someone invited", "a founder proof on a live key"])
def test_the_trial_the_page_is_told_is_the_trial_checkout_gives(monkeypatch, who):
    """Lead's reviewer, 13 Nov 2026. The words beside the pay button come from /subscriptions/me; the trial comes
    from the checkout route. Both are asked here for the same person, and must agree with each other and with what
    Stripe is sent. Without this, a trial rule added to checkout alone passes every other test."""
    trainer, provider = PEOPLE["solo trainer"][0], PEOPLE["solo provider"][0]
    person, tier, expected = {
        "a trainer who signed up": (_chose_at_sign_up(trainer, "trainer_lesson_15"), "trainer_lesson_15", S.TRIAL_DAYS),
        "a provider someone invited": (_chose_at_sign_up(provider, "service_provider_premium", via_invite_id="inv_1"),
                                       "service_provider_premium", 0),
        "a founder proof on a live key": (_chose_at_sign_up(trainer, "trainer_lesson_15", platform_role="super_admin"),
                                          "trainer_lesson_15", 0),
    }[who]

    async def check(w):
        with pytest.MonkeyPatch.context() as patch:
            if who == "a founder proof on a live key":
                patch.setenv("STRIPE_API_KEY", "sk_live_never_called")
                patch.setenv("STRIPE_LIVE_CHECKOUT_ENABLED", "true")
                patch.setenv("STRIPE_LIVE_FOUNDER_CHECKOUT_PROOF_ENABLED", "true")
                patch.setattr(S.privileged_session, "ok", lambda user: True)
            told = (await w.me(person)).json()["account"]["awaiting_trial_days"]
            response, asked = await _checkout_as(w, person, tier)
        assert response.status_code == 200, response.text
        given = response.json()["trial_days"] or 0
        assert told == given == expected
        sent = (asked[0].get("subscription_data") or {}).get("trial_period_days") or 0
        assert sent == expected
    _scenario(check, monkeypatch)


def test_each_portal_session_opened_is_audited_with_its_scope_and_account_and_no_stripe_id(monkeypatch):
    """Lead's condition, 13 Nov 2026: who, own or barn scope, the account; never a customer id. A person's own session
    is filed under their own account, so it does not appear in the barn's audit view."""
    trainer, tier = PEOPLE["facility trainer"]

    async def opened(w):
        return [row async for row in w.db.audit_log.find({"action": "billing.portal_opened"}, {"_id": 0}).sort("ts", 1)]

    async def check(w):
        refused, _ = await w.portal(trainer)                 # no plan of their own yet: refused, and nothing is recorded
        assert refused.status_code == 403 and await opened(w) == []
        await w.buy(trainer, tier)
        await w.buy(MANAGER, "trainer_lesson_15")
        for person, body in ((trainer, {}), (MANAGER, {}), (MANAGER, {"scope": "own"})):
            assert (await w.portal(person, **body))[0].status_code == 200
        rows = await opened(w)
        assert [(r["actor_user_id"], r["metadata"], r["barn_id"], r["resource_id"]) for r in rows] == [
            (trainer["id"], {"scope": "own"}, w.workspace(trainer), w.workspace(trainer)),
            (MANAGER["id"], {"scope": "barn"}, FACILITY, FACILITY),
            (MANAGER["id"], {"scope": "own"}, w.workspace(MANAGER), w.workspace(MANAGER)),
        ]
        assert all(r["resource_type"] == "billing_account" and r["outcome"] == "success" for r in rows)
        assert "cus_" not in repr(rows)
        assert await w.db.audit_log.count_documents({"action": "billing.portal_opened", "barn_id": FACILITY}) == 1
    _scenario(check, monkeypatch)


def test_a_former_manager_whose_own_workspace_points_at_the_barns_plan_reaches_none_of_it(monkeypatch):
    """The rule's own case, and the one only its barn_id half refuses: they are the facility plan's owner_user_id, and
    their personal row points at it, but the plan is billed to the facility. Ownership and a pointer are not enough."""
    async def check(w):
        facility_plan = await w.db.subscriptions.find_one({"barn_id": FACILITY})
        assert facility_plan["owner_user_id"] == MANAGER["id"] and facility_plan["plan_tier_code"] == "starter_barn"
        now_a_trainer = {**MANAGER, "role": "trainer"}
        await w.db.users.update_one({"id": MANAGER["id"]}, {"$set": {"role": "trainer"}})
        workspace = w.workspace(now_a_trainer)
        await w.db.barns.update_one({"id": workspace}, {"$set": {
            "id": workspace, "subscription_id": facility_plan["id"], "stripe_customer_id": "cus_their_own",
            **S._personal_row_fields(now_a_trainer)}}, upsert=True)
        refused, customer = await w.portal(now_a_trainer)
        assert refused.status_code == 403 and refused.json()["detail"] == DENIED and customer is None
        mine = (await w.me(now_a_trainer)).json()
        assert mine["subscription"] is None and mine["barn_id"] == workspace
        assert "starter_barn" not in repr(mine)
        assert (await w.usage(now_a_trainer)).json()["plan_tier_code"] == "free"
    _scenario(check, monkeypatch)


def test_a_non_managers_usage_counts_their_own_account_never_the_facilitys(monkeypatch):
    trainer, tier = PEOPLE["facility trainer"]

    async def check(w):
        await w.db.horses.insert_many([{"id": f"h{i}", "barn_id": FACILITY, "name": f"Horse {i}"} for i in range(3)])
        facility = (await w.usage(MANAGER)).json()["usage"]
        # The facility's own counts: its three horses; its trainer and groom as staff, its manager as owner-manager.
        assert facility["horses"]["used"] == 3
        assert (facility["staff"]["used"], facility["owner_managers"]["used"], facility["users"]["used"]) == (2, 1, 3)
        for bought in (False, True):
            if bought:
                await w.buy(trainer, tier)
            own = (await w.usage(trainer)).json()["usage"]
            assert own["horses"]["used"] == 0 and own["users"]["used"] == 0 and own["staff"]["used"] == 0
        await w.db.horses.insert_one({"id": "h-own", "barn_id": w.workspace(trainer), "name": "Their own"})
        assert (await w.usage(trainer)).json()["usage"]["horses"]["used"] == 1
        assert (await w.usage(MANAGER)).json()["usage"]["horses"]["used"] == 3
    _scenario(check, monkeypatch)


# ---- lows from the lead's money review of #1456 (13 Nov 2026) -------------------------------------------------------

def test_a_plan_on_their_own_account_with_no_owner_recorded_is_shown_but_not_opened(monkeypatch):
    """The app has written the buyer on every subscription since 23 Sep 2026, so a row without one is a plan it did not
    create. Hidden, its owner would be shown the plan grid and could buy twice; so it is read, marked, and the portal
    (which opens a Stripe customer) stays strict."""
    owner, tier = PEOPLE["solo horse owner"]

    async def check(w):
        sub_id = await w.buy(owner, tier)
        await w.db.subscriptions.update_one({"id": sub_id}, {"$unset": {"owner_user_id": ""}})
        mine = (await w.me(owner)).json()
        assert mine["subscription"]["plan_tier_code"] == tier and mine["subscription"]["status"] == "active"
        assert mine["account"] == {"scope": "own", "in_barn": False, "plan_awaiting_payment": None, "owner_unconfirmed": True}
        assert (await w.usage(owner)).json()["plan_tier_code"] == tier
        refused, customer = await w.portal(owner)
        assert refused.status_code == 409 and refused.json()["detail"] == S.OWNER_UNCONFIRMED and customer is None
        # With the buyer on record the same plan reads without the mark and the portal opens.
        await w.db.subscriptions.update_one({"id": sub_id}, {"$set": {"owner_user_id": owner["id"]}})
        assert "owner_unconfirmed" not in (await w.me(owner)).json()["account"]
        assert (await w.portal(owner))[0].status_code == 200
        # Someone else's name on it is never "no owner": hidden, as before.
        await w.db.subscriptions.update_one({"id": sub_id}, {"$set": {"owner_user_id": "u_someone_else"}})
        assert (await w.me(owner)).json()["subscription"] is None
    _scenario(check, monkeypatch)


def test_a_held_account_is_sold_nothing_whichever_barn_it_stands_in(monkeypatch):
    """Review of #1463 (lead, 14 Nov 2026). Whether an account is held is judged from the role it signed up in.
    core.active_barn puts a request in another barn with the role held THERE and keeps ``home_role``. A marketplace
    sign-up in a reviewed role whose record carries no review status is held (a damaged record is never an
    approval, core.auth.pending_account_blocked); standing in a facility as a horse owner it was read as a horse
    owner, so it was not held, and it was sold a plan."""
    from core.auth import PENDING_REFUSAL
    provider, tier = PEOPLE["solo provider"]
    damaged = {**_chose_at_sign_up(provider, tier), "signup_source": "marketplace"}
    assert "role_status" not in damaged and damaged["role"] == "service_provider"

    async def check(w):
        at_home, asked = await _checkout_as(w, damaged, tier)
        assert at_home.status_code == 403 and at_home.json()["detail"] == PENDING_REFUSAL and asked == []
        await w.db.account_memberships.insert_one({
            "id": f"am_{damaged['id']}", "user_id": damaged["id"], "barn_id": FACILITY, "role": "horse_owner",
            "account_type": "facility", "membership_status": "active", "role_status": "active"})
        standing = dict(damaged)
        await active_barn.apply_active_barn(w.db, standing, FACILITY)
        assert (standing["role"], standing["home_role"], standing["barn_id"]) == ("horse_owner", "service_provider", FACILITY)
        refused, asked = await _checkout_as(w, standing, "individual_owner")   # a plan the role held there may buy
        assert refused.status_code == 403 and refused.json()["detail"] == PENDING_REFUSAL and asked == [], refused.text
        assert (await w.me(standing)).json()["account"].get("awaiting_review") is True
    _scenario(check, monkeypatch)


def test_the_no_age_rule_follows_the_persons_own_role_not_the_one_held_in_the_barn_they_stand_in(monkeypatch):
    """core.active_barn puts the request in another barn with the role held there and keeps home_role. An owner with no
    age fields is an adult wherever they stand; a rider with none is not served by standing somewhere as an owner."""
    ageless = lambda person: {k: v for k, v in person.items() if k != "minor_status"}   # noqa: E731
    home_owner = ageless(_solo("u_client_owner", "horse_owner"))
    home_rider = ageless(_solo("u_client_rider", "rider"))

    async def stand_in_facility(w, person, role_there):
        await w.db.account_memberships.insert_one({
            "id": f"am_{person['id']}", "user_id": person["id"], "barn_id": FACILITY, "role": role_there,
            "account_type": "facility", "membership_status": "active", "role_status": "active"})
        standing = dict(person)
        await active_barn.apply_active_barn(w.db, standing, FACILITY)
        assert (standing["role"], standing["home_role"], standing["barn_id"]) == (role_there, person["role"], FACILITY)
        return standing

    async def check(w):
        await w.db.users.insert_many([dict(home_owner), dict(home_rider)])
        await w.buy(home_owner, "individual_owner")
        as_rider = await stand_in_facility(w, home_owner, "rider")
        response, customer = await w.portal(as_rider)
        assert response.status_code == 200 and customer == await w.customer(w.workspace(home_owner))
        assert (await w.me(as_rider)).json()["subscription"]["plan_tier_code"] == "individual_owner"
        as_owner = await stand_in_facility(w, home_rider, "horse_owner")
        for read in (await w.me(as_owner), await w.usage(as_owner)):
            assert read.status_code == 403 and read.json()["detail"] == billing_access.REFUSAL
        refused, customer = await w.portal(as_owner)
        assert refused.status_code == 403 and refused.json()["detail"] == billing_access.REFUSAL and customer is None
    _scenario(check, monkeypatch)


def test_a_customer_that_a_subscription_billed_elsewhere_carries_is_shared_too(monkeypatch):
    """The one definition of "this customer is also someone else's" (core.billing_workspace.customer_on_another_account):
    another account's row, or a subscription billed to another account. Account deletion judges it the same way."""
    trainer, tier = PEOPLE["facility trainer"]

    async def check(w):
        await w.buy(trainer, tier)
        own_customer = await w.customer(w.workspace(trainer))
        assert not await billing_workspace.customer_on_another_account(w.db, own_customer, w.workspace(trainer))
        assert (await w.portal(trainer))[0].status_code == 200
        # A plan billed to the facility before 27 Oct 2026 that was paid through the trainer's customer.
        await w.db.subscriptions.insert_one({"id": "sub_stray", "barn_id": FACILITY, "owner_user_id": trainer["id"],
                                             "plan_tier_code": "trainer_lesson_15", "status": "canceled",
                                             "stripe_subscription_id": "sub_stray", "stripe_customer_id": own_customer})
        assert await billing_workspace.customer_on_another_account(w.db, own_customer, w.workspace(trainer))
        refused, customer = await w.portal(trainer)
        assert refused.status_code == 409 and refused.json()["detail"] == S.CUSTOMER_SHARED and customer is None
        assert not await billing_workspace.customer_on_another_account(w.db, None, w.workspace(trainer))
    _scenario(check, monkeypatch)


def test_a_members_old_plan_row_carrying_the_barns_customer_does_not_lock_the_barns_managers_out(monkeypatch):
    """The legacy shape the other way round: a member's personal plan row carries the BARN's customer id. The barn's
    portal is the barn's, as before; the shared-customer refusal is for a person's own portal only."""
    trainer, _tier = PEOPLE["facility trainer"]

    async def check(w):
        await w.db.subscriptions.insert_one({"id": "sub_old_personal", "barn_id": w.workspace(trainer),
                                             "owner_user_id": trainer["id"], "plan_tier_code": "trainer_lesson_15",
                                             "status": "canceled", "stripe_subscription_id": "sub_old_personal",
                                             "stripe_customer_id": w.facility_customer})
        assert await billing_workspace.customer_on_another_account(w.db, w.facility_customer, FACILITY)
        response, customer = await w.portal(MANAGER)
        assert response.status_code == 200 and customer == w.facility_customer
    _scenario(check, monkeypatch)


def test_subscriptions_me_returns_only_what_the_plan_card_reads(monkeypatch):
    """An allowlist. A subscription row also carries raw provider ids, account and buyer ids, and who comped or voided a
    plan and why; none of that is the reader's business, the plan's owner included."""
    trainer, tier = PEOPLE["facility trainer"]
    private = {"comped_by": "u_platform_admin", "comped_by_platform_role": "super_admin", "comp_reason": "pilot",
               "voided_by": "u_platform_admin", "void_reason": "duplicate", "provider_livemode": False,
               "pending_emails": ["welcome"], "internal_note": "do not show"}

    async def check(w):
        sub_id = await w.buy(trainer, tier)
        await w.db.subscriptions.update_one({"id": sub_id}, {"$set": {
            **private, "cancel_at_period_end": True, "cancel_at": "2026-12-13T00:00:00+00:00", "amount_cents": 2900}})
        for person, params in ((trainer, {}), (MANAGER, {})):
            shown = (await w.me(person, **params)).json()["subscription"]
            assert set(shown) <= S.SUBSCRIPTION_VIEW_FIELDS | {"billing_provider", "manage_through"}, sorted(shown)
            for hidden in (*private, "id", "barn_id", "owner_user_id", "stripe_customer_id", "stripe_subscription_id",
                           "stripe_price_id"):
                assert hidden not in shown
            assert shown["billing_provider"] and shown["manage_through"] and shown["status"] == "active"
        mine = (await w.me(trainer)).json()["subscription"]
        assert mine["plan_tier_code"] == tier and mine["billing_cycle"] == "monthly"
        assert mine["cancel_at_period_end"] is True and mine["cancel_at"] == "2026-12-13T00:00:00+00:00"
        assert mine["amount_cents"] == 2900
        assert "pilot" not in repr(mine) and "u_platform_admin" not in repr(mine)
    _scenario(check, monkeypatch)


def test_a_refused_attempt_at_their_own_billing_is_filed_under_their_own_account_not_the_barn(monkeypatch):
    """require() records permission.denied under the user's barn. Standing in a facility, a trainer's refused attempt at
    their own billing would show to that facility's audit readers; it is filed under the account they asked about."""
    from core import audit
    trainer, _tier = PEOPLE["facility trainer"]
    denials = []
    monkeypatch.setattr(audit, "record_denial", lambda user, capability, message: denials.append((dict(user), capability)))

    async def check(w):
        refused, customer = await w.portal(trainer)
        assert refused.status_code == 403 and refused.json()["detail"] == DENIED and customer is None
        assert [(user["id"], user["barn_id"], capability) for user, capability in denials] == [
            (trainer["id"], w.workspace(trainer), "barn:manage")]
        assert denials[0][0]["barn_id"] != FACILITY
    _scenario(check, monkeypatch)


@pytest.mark.parametrize("scope", ["barn", ""])
def test_a_minor_is_refused_before_a_mistyped_scope_is_judged(monkeypatch, scope):
    async def check(w):
        minor = {**MANAGER, "minor_status": "minor_13_to_17"}
        refused, customer = await w.portal(minor, scope=scope)
        assert refused.status_code == 403 and refused.json()["detail"] == billing_access.REFUSAL and customer is None
        for read in (await w.me(minor, scope=scope), await w.usage(minor, scope=scope)):
            assert read.status_code == 403 and read.json()["detail"] == billing_access.REFUSAL
    _scenario(check, monkeypatch)


def test_subscriptions_me_says_whether_a_web_checkout_would_open(monkeypatch):
    """#1618, lead's ruling of 9 Dec 2026: GET /subscriptions/me carries ``checkout_open``, asked of the predicate the
    checkout guard asks, so no screen offers a web purchase that POST /subscriptions/checkout refuses."""
    provider, tier = PEOPLE["solo provider"]

    async def open_(w):
        body = (await w.me(provider)).json()
        assert "checkout_open" in body
        return body["checkout_open"]

    async def check(w):
        assert await open_(w) is True                                    # a test key: Checkout opens
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("STRIPE_API_KEY", "sk_live_never_called")
            patch.delenv("STRIPE_LIVE_CHECKOUT_ENABLED", raising=False)
            assert await open_(w) is False                               # a live key with the switch off
            w.actor = provider
            before = len(w.stripe.sessions)
            refused = await w.c.post("/api/subscriptions/checkout",
                                     json={"plan_tier_code": tier, "billing_cycle": "monthly", **ORIGIN})
            assert refused.status_code == 503, refused.text              # and the purchase is refused, as it says
            assert refused.json()["detail"] == "Live checkout requires founder readiness approval before it can be enabled."
            assert len(w.stripe.sessions) == before
            patch.setenv("STRIPE_LIVE_CHECKOUT_ENABLED", "true")
            assert await open_(w) is True                                # a live key with the switch on
        assert (await w.me(MANAGER)).json()["checkout_open"] is True     # a barn's page says it too

    _scenario(check, monkeypatch)

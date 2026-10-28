"""Security: a person who does not manage a facility never bills it (27 Oct 2026).

A facility trainer's or free owner's checkout used to overwrite the facility
barn's subscription pointer, tier and entitlements. Real Mongo, private
database per test; no Stripe calls (the paid path is checked at the
workspace rule, and the webhook with a stubbed subscription read).
"""
import asyncio
import os
import uuid

import httpx
import motor.motor_asyncio
from fastapi import FastAPI

from core import billing_workspace
from routes import subscriptions as S
from routes import subscriptions_webhook_handlers as H

FACILITY = "barn_facility"
PAID_POINTER = "sub_facility_paid"


def _scenario(callback):
    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_guard_{uuid.uuid4().hex[:8]}"]
        people = {
            "trainer": {"id": "u_trainer", "role": "trainer", "barn_id": FACILITY, "minor_status": "adult"},
            "owner": {"id": "u_owner", "role": "horse_owner", "barn_id": FACILITY, "minor_status": "adult"},
            "manager": {"id": "u_manager", "role": "barn_manager", "barn_id": FACILITY, "minor_status": "adult"},
        }
        solo = {"id": "u_solo", "role": "trainer", "minor_status": "adult"}
        solo["barn_id"] = billing_workspace.personal_workspace_id(solo)
        people["solo"] = solo
        await db.users.insert_many([dict(p) for p in people.values()])
        await db.barns.insert_one({"id": FACILITY, "name": "Paid Facility", "subscription_id": PAID_POINTER,
                                   "subscription_tier_code": "advanced_barn", "subscription_entitlements": {"horses": 60}})
        actor = {"value": people["trainer"]}

        async def current():
            return dict(actor["value"])
        app = FastAPI()
        app.include_router(S.build_router(db=db, get_current_user=current), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
                await callback(c, db, people, actor)
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(run())


async def _facility_untouched(db):
    barn = await db.barns.find_one({"id": FACILITY})
    assert barn["subscription_id"] == PAID_POINTER
    assert barn["subscription_tier_code"] == "advanced_barn"
    assert barn["subscription_entitlements"] == {"horses": 60}
    assert await db.subscriptions.count_documents({"barn_id": FACILITY}) == 0


def test_a_facility_trainer_or_free_owner_finalizing_free_leaves_the_facility_alone():
    async def check(c, db, people, actor):
        for who, tier in (("trainer", "free"), ("owner", "free"), ("trainer", "service_provider_free")):
            actor["value"] = people[who]
            r = await c.post("/api/subscriptions/checkout", json={"plan_tier_code": tier, "billing_cycle": "monthly", "origin_url": "http://localhost:3000"})
            assert r.status_code == 200, r.text
            await _facility_untouched(db)
            personal = billing_workspace.personal_workspace_id(people[who])
            row = await db.barns.find_one({"id": personal})
            assert row["subscription_id"] == f"{tier}_{personal}" and row["owner_user_id"] == people[who]["id"]
    _scenario(check)


def test_a_manager_and_a_solo_signup_still_finalize_their_own_barn():
    async def check(c, db, people, actor):
        actor["value"] = people["solo"]
        r = await c.post("/api/subscriptions/checkout", json={"plan_tier_code": "free", "billing_cycle": "monthly", "origin_url": "http://localhost:3000"})
        assert r.status_code == 200, r.text
        solo_barn = await db.barns.find_one({"id": people["solo"]["barn_id"]})
        assert solo_barn["subscription_id"] == f"free_{people['solo']['barn_id']}"
        actor["value"] = people["manager"]
        r = await c.post("/api/subscriptions/checkout", json={"plan_tier_code": "free", "billing_cycle": "monthly", "origin_url": "http://localhost:3000"})
        assert r.status_code == 200, r.text
        assert (await db.barns.find_one({"id": FACILITY}))["subscription_id"] == f"free_{FACILITY}"
    _scenario(check)


def test_paid_personal_plans_bill_the_buyers_own_workspace():
    async def check(c, db, people, actor):
        trainer, owner, manager, solo = (people[k] for k in ("trainer", "owner", "manager", "solo"))
        assert S._billing_workspace_id(trainer, "trainer_lesson_15") == billing_workspace.personal_workspace_id(trainer)
        assert S._billing_workspace_id(owner, "individual_owner") == billing_workspace.personal_workspace_id(owner)
        assert S._billing_workspace_id(solo, "trainer_lesson_15") == solo["barn_id"]
        assert S._billing_workspace_id(manager, "advanced_barn") == FACILITY
        assert S._billing_workspace_id(trainer, None) == FACILITY  # read paths unchanged
        assert not await billing_workspace.may_bill_barn(db, trainer, FACILITY)
        assert await billing_workspace.may_bill_barn(db, manager, FACILITY)
        await db.account_memberships.insert_one({"user_id": "u_trainer", "barn_id": "barn_other", "role": "barn_manager",
                                                 "membership_status": "active"})
        assert await billing_workspace.may_bill_barn(db, trainer, "barn_other")  # manages a second barn
    _scenario(check)


def _completed(barn_id, owner, sub_id):
    return {"id": f"evt_{uuid.uuid4().hex[:10]}", "type": "checkout.session.completed",
            "data": {"object": {"mode": "subscription", "subscription": sub_id, "customer": "cus_x",
                                "metadata": {"barn_id": barn_id, "owner_user_id": owner, "plan_tier_code": "trainer_lesson_15",
                                             "billing_cycle": "monthly"}}}}


def test_session_metadata_cannot_repoint_a_facility_the_buyer_does_not_manage(monkeypatch):
    monkeypatch.setattr(H, "_retrieve_stripe_subscription", lambda sid: {"id": sid, "status": "active", "items": {"data": [{}]}})

    async def check(c, db, people, actor):
        status, _ = await H.process_event(db, _completed(FACILITY, "u_trainer", "sub_trainer"))
        assert status == 200
        await _facility_untouched(db)
        personal = billing_workspace.personal_workspace_id(people["trainer"])
        assert (await db.subscriptions.find_one({"id": "sub_trainer"}))["barn_id"] == personal
        assert (await db.barns.find_one({"id": personal}))["subscription_id"] == "sub_trainer"
        # an ending subscription never clears a pointer it does not hold
        await H._mirror_inactive_subscription_to_barn(db, barn_id=FACILITY, stripe_subscription_id="sub_trainer")
        await _facility_untouched(db)
        # the manager's own session still points the facility
        status, _ = await H.process_event(db, _completed(FACILITY, "u_manager", "sub_manager"))
        assert status == 200 and (await db.barns.find_one({"id": FACILITY}))["subscription_id"] == "sub_manager"
    _scenario(check)


def test_the_read_only_inventory_flags_pointers_a_non_manager_set():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("billing_pointer_inventory",
                                                  Path(__file__).resolve().parents[1] / "scripts" / "billing_pointer_inventory.py")
    inv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(inv)

    async def check(c, db, people, actor):
        await db.barns.update_one({"id": FACILITY}, {"$set": {"subscription_id": "free_barn_facility", "subscription_tier_code": "free"}})
        await db.subscriptions.insert_many([
            {"id": "free_barn_facility", "barn_id": FACILITY, "owner_user_id": "u_trainer", "plan_tier_code": "free",
             "status": "active", "stripe_subscription_id": None},
            {"id": "sub_paid", "barn_id": FACILITY, "owner_user_id": "u_manager", "plan_tier_code": "advanced_barn",
             "status": "active", "stripe_subscription_id": "sub_paid", "created_at": "2026-10-01"},
            {"id": "sub_stray", "barn_id": FACILITY, "owner_user_id": "u_trainer", "plan_tier_code": "trainer_lesson_15",
             "status": "active", "stripe_subscription_id": "sub_stray", "created_at": "2026-09-01"}])
        before = await db.barns.find_one({"id": FACILITY})
        report = await inv.inventory(db)
        assert report["read_only"] and report["barns_flagged"] == 1
        flagged = report["findings"][0]
        assert flagged["pointer_set_by_non_manager"]["owner_user_id"] == "u_trainer"
        assert flagged["free_pointer_over_paid"]["active_paid_subscription_id"] == "sub_paid"
        assert [s["subscription_id"] for s in flagged["non_manager_subscriptions"]] == ["sub_stray"]
        assert await db.barns.find_one({"id": FACILITY}) == before  # nothing written
    _scenario(check)

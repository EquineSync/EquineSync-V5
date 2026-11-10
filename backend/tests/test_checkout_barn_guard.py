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
                                                 "account_type": "facility", "membership_status": "active"})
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


def test_a_personal_plan_already_on_a_facility_changes_nothing_there(monkeypatch):
    """Rows a non-manager attached before the fix: their dunning, plan change,
    usage limits and replays never reach the facility, which points at the
    manager's plan."""
    from core import dunning, subscription_records

    async def check(c, db, people, actor):
        await db.subscriptions.insert_many([
            {"id": PAID_POINTER, "barn_id": FACILITY, "owner_user_id": "u_manager", "plan_tier_code": "advanced_barn",
             "stripe_subscription_id": PAID_POINTER, "status": "active"},
            {"id": "sub_stray", "barn_id": FACILITY, "owner_user_id": "u_trainer", "plan_tier_code": "trainer_lesson_15",
             "stripe_subscription_id": "sub_stray", "status": "active"}])
        stray = await db.subscriptions.find_one({"id": "sub_stray"}, {"_id": 0})
        await H._refresh_entitlements(db, stray, "trainer_lesson_50")
        await subscription_records.sync_account_subscription_records(db, stray)
        assert await db.account_usage_limits.count_documents({"account_id": FACILITY}) == 0
        await dunning.sync_dunning_state(db, subscription_id="sub_stray", status="past_due")
        barn = await db.barns.find_one({"id": FACILITY})
        assert "dunning_stage" not in barn and "dunning_restricted" not in barn
        replay = _completed(FACILITY, "u_trainer", "sub_stray")
        status, _ = await H.process_event(db, replay)
        assert status == 200
        barn = await db.barns.find_one({"id": FACILITY})
        assert barn["subscription_id"] == PAID_POINTER and barn["subscription_entitlements"] == {"horses": 60}
        # the facility's own plan still writes its mirrors
        paid = await db.subscriptions.find_one({"id": PAID_POINTER}, {"_id": 0})
        await subscription_records.sync_account_subscription_records(db, paid)
        assert await db.account_usage_limits.count_documents({"account_id": FACILITY}) == 1
    _scenario(check)


def test_a_manager_buying_a_personal_plan_bills_their_own_workspace_and_free_never_replaces_paid():
    async def check(c, db, people, actor):
        manager = people["manager"]
        for tier in ("trainer_lesson_15", "individual_owner", "service_provider_premium"):
            assert S._billing_workspace_id(manager, tier) == billing_workspace.personal_workspace_id(manager)
        await db.subscriptions.insert_one({"id": PAID_POINTER, "barn_id": FACILITY, "owner_user_id": "u_manager",
                                           "plan_tier_code": "advanced_barn", "stripe_subscription_id": PAID_POINTER,
                                           "status": "active"})
        actor["value"] = manager
        r = await c.post("/api/subscriptions/checkout", json={"plan_tier_code": "free", "billing_cycle": "monthly",
                                                               "origin_url": "http://localhost:3000"})
        assert r.status_code == 409
        await _facility_untouched_except_rows(db)
    _scenario(check)


async def _facility_untouched_except_rows(db):
    barn = await db.barns.find_one({"id": FACILITY})
    assert barn["subscription_id"] == PAID_POINTER and barn["subscription_tier_code"] == "advanced_barn"


def test_the_inventory_finds_a_cleared_pointer_a_borrowed_customer_and_store_rows():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("billing_pointer_inventory2",
                                                  Path(__file__).resolve().parents[1] / "scripts" / "billing_pointer_inventory.py")
    inv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(inv)

    async def check(c, db, people, actor):
        await db.barns.update_one({"id": FACILITY}, {"$set": {"subscription_id": None, "stripe_customer_id": "cus_trainer"}})
        await db.subscriptions.insert_many([
            {"id": "sub_mgr", "barn_id": FACILITY, "owner_user_id": "u_manager", "plan_tier_code": "advanced_barn",
             "status": "active", "stripe_subscription_id": "sub_mgr", "stripe_customer_id": "cus_mgr", "created_at": "2026-10-01"},
            {"id": "sub_tr", "barn_id": FACILITY, "owner_user_id": "u_trainer", "plan_tier_code": "trainer_lesson_15",
             "status": "canceled", "stripe_subscription_id": "sub_tr", "stripe_customer_id": "cus_trainer"},
            {"id": f"store_{FACILITY}", "barn_id": FACILITY, "owner_user_id": "u_owner", "plan_tier_code": "individual_owner",
             "status": "active", "stripe_subscription_id": None, "created_at": "2026-09-01"}])
        report = await inv.inventory(db)
        flagged = report["findings"][0]
        assert flagged["pointer_empty_with_active_paid"]["active_paid_subscription_id"] == "sub_mgr"
        assert flagged["stripe_customer_from_non_manager"]["owner_user_id"] == "u_trainer"
        assert [s["source"] for s in flagged["non_manager_subscriptions"]] == ["store"]
    _scenario(check)


def test_second_review_holes_are_closed(monkeypatch):
    import importlib.util
    from pathlib import Path
    from core import dunning
    spec = importlib.util.spec_from_file_location("billing_pointer_inventory3",
                                                  Path(__file__).resolve().parents[1] / "scripts" / "billing_pointer_inventory.py")
    inv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(inv)

    async def check(c, db, people, actor):
        await db.barns.update_one({"id": FACILITY}, {"$set": {"dunning_restricted": True, "dunning_stage": "restricted"}})
        await db.subscriptions.insert_many([
            {"id": PAID_POINTER, "barn_id": FACILITY, "owner_user_id": "u_manager", "plan_tier_code": "advanced_barn",
             "stripe_subscription_id": PAID_POINTER, "status": "past_due"},
            {"id": "sub_stray", "barn_id": FACILITY, "owner_user_id": "u_trainer", "plan_tier_code": "trainer_lesson_15",
             "stripe_subscription_id": "sub_stray", "status": "past_due", "dunning_stage": "restricted"}])
        # 1. a stray row recovering never lifts the facility's own restriction
        await dunning.sync_dunning_state(db, subscription_id="sub_stray", status="active")
        assert (await db.barns.find_one({"id": FACILITY}))["dunning_restricted"] is True
        # 2. a redelivered subscription.created for the stray row never repoints the facility
        created = {"id": f"evt_{uuid.uuid4().hex[:10]}", "type": "customer.subscription.created",
                   "data": {"object": {"id": "sub_stray", "status": "active", "items": {"data": [{}]},
                                       "metadata": {"barn_id": FACILITY, "owner_user_id": "u_trainer",
                                                    "plan_tier_code": "trainer_lesson_15"}}}}
        await H.process_event(db, created)
        assert (await db.barns.find_one({"id": FACILITY}))["subscription_id"] == PAID_POINTER
        # 3. an active store plan blocks a free finalize like a Stripe one
        await db.barns.update_one({"id": FACILITY}, {"$set": {"subscription_id": f"store_{FACILITY}"}})
        await db.subscriptions.insert_one({"id": f"store_{FACILITY}", "barn_id": FACILITY, "owner_user_id": "u_manager",
                                           "plan_tier_code": "advanced_barn", "status": "active", "store": "app_store",
                                           "billing_provider": "app_store"})
        actor["value"] = people["manager"]
        r = await c.post("/api/subscriptions/checkout", json={"plan_tier_code": "free", "billing_cycle": "monthly",
                                                               "origin_url": "http://localhost:3000"})
        assert r.status_code == 409
        # 4. a facility whose only trace is a borrowed Stripe customer is still scanned
        await db.barns.insert_one({"id": "barn_quiet", "name": "Quiet", "stripe_customer_id": "cus_tr_old"})
        await db.subscriptions.insert_one({"id": "sub_old", "barn_id": "barn_elsewhere", "owner_user_id": "u_trainer",
                                           "status": "canceled", "stripe_subscription_id": "sub_old", "stripe_customer_id": "cus_tr_old"})
        report = await inv.inventory(db)
        quiet = [f for f in report["findings"] if f["barn_id"] == "barn_quiet"]
        assert quiet and quiet[0]["stripe_customer_from_non_manager"]["owner_user_id"] == "u_trainer"
    _scenario(check)


def test_a_second_barn_bills_only_as_the_read_path_places_the_person():
    """Facilities' 4 Nov assessment: a corrected row (barn_id NEW, stale account_id OLD) made may_bill_barn true at
    OLD, and a person acting at a barn by a groom row passed on a later manager row. core/barn_members decides now."""
    async def check(c, db, people, actor):
        trainer = people["trainer"]
        await db.account_memberships.insert_many([
            {"user_id": "u_trainer", "barn_id": "barn_new", "account_id": "barn_old", "role": "barn_manager",
             "account_type": "facility", "membership_status": "active"},
            {"user_id": "u_trainer", "barn_id": "barn_two", "role": "groom",
             "account_type": "facility", "membership_status": "active"},
            {"user_id": "u_trainer", "barn_id": "barn_two", "role": "barn_manager",
             "account_type": "facility", "membership_status": "active"},
            {"user_id": "u_trainer", "barn_id": "barn_paused", "role": "barn_manager", "role_status": "suspended",
             "account_type": "facility", "membership_status": "active"},
        ])
        assert await billing_workspace.may_bill_barn(db, trainer, "barn_new")
        assert not await billing_workspace.may_bill_barn(db, trainer, "barn_old")  # the corrected row's old barn
        assert not await billing_workspace.may_bill_barn(db, trainer, "barn_two")  # acts there as groom (first row)
        assert not await billing_workspace.may_bill_barn(db, trainer, "barn_paused")  # a suspended role isn't one
        # Placement only: a status change after purchase doesn't repoint a subscription on a webhook replay.
        await db.users.update_one({"id": "u_trainer"}, {"$set": {"account_status": "closed"}})
        assert await billing_workspace.may_bill_barn(db, trainer, "barn_new")
        # Webhooks resolve the barn the same way: a session opened at OLD bills the buyer's own workspace now.
        assert await billing_workspace.billing_barn_for(db, "barn_old", "u_trainer") == \
            billing_workspace.personal_workspace_id(trainer)
    _scenario(check)


def test_at_their_home_barn_the_stored_home_role_decides():
    """#1351 review 2: at a person's home barn the read path uses their home role, not a membership row there; a
    primary-barn person with no stored barn_id is at home in the primary barn."""
    async def check(c, db, people, actor):
        owner = people["owner"]  # home FACILITY, home role horse_owner
        await db.account_memberships.insert_one({"user_id": "u_owner", "barn_id": FACILITY, "role": "barn_manager",
                                                 "account_type": "facility", "membership_status": "active"})
        assert not await billing_workspace.may_bill_barn(db, {**owner, "barn_id": "elsewhere"}, FACILITY)
        primary = {"id": "u_primary_mgr", "role": "barn_manager", "minor_status": "adult"}
        await db.users.insert_one(dict(primary))  # no barn_id stored: the primary barn is home
        assert await billing_workspace.may_bill_barn(db, {**primary, "barn_id": "elsewhere"}, "primary")
    _scenario(check)

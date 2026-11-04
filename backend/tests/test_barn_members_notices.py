"""Each adopted notice site tells someone who works at the barn only by a second-barn membership, and leaves out
an ended account (3 Nov 2026: recipient builders read only users.barn_id). The rule itself: test_barn_members.py."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

pytestmark = pytest.mark.usefixtures("_require_mongo")
BARN = "barn_here"


def _membership(user_id, role):
    return {"id": "m_" + uuid.uuid4().hex[:8], "user_id": user_id, "barn_id": BARN, "account_id": BARN,
            "account_type": "facility", "membership_status": "active", "source": "invite", "role": role}


def _run(check):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=3000)
        db = client["es_bm_notices_" + uuid.uuid4().hex[:10]]
        try:
            await db.users.insert_many([
                {"id": "home_manager", "barn_id": BARN, "role": "barn_manager", "full_name": "Home Manager"},
                {"id": "home_admin", "barn_id": BARN, "role": "admin", "full_name": "Home Admin"},
                {"id": "ended_manager", "barn_id": BARN, "role": "barn_manager", "account_status": "deleted"},
                {"id": "guest_manager", "barn_id": "other", "role": "rider", "full_name": "Guest Manager"},
                {"id": "guest_trainer", "barn_id": "other", "role": "groom", "full_name": "Guest Trainer"},
                {"id": "other_manager", "barn_id": "other", "role": "barn_manager"},
            ])
            await db.account_memberships.insert_many([_membership("guest_manager", "barn_manager"),
                                                      _membership("guest_trainer", "trainer")])
            await db.barns.insert_one({"id": BARN, "status": "active"})
            return await check(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    return asyncio.run(go())


def _manager_set(found):
    assert "guest_manager" in found and "home_manager" in found
    assert "ended_manager" not in found and "other_manager" not in found


def test_hlc_notices_and_horse_documents():
    from core.hlc_notices import barn_management_ids
    from core.horse_documents import manager_user_ids

    async def check(db):
        return (await barn_management_ids(db, BARN, ["admin", "barn_manager"]), await manager_user_ids(db, BARN),
                await barn_management_ids(db, None, ["admin"]))
    transfers, documents, nobody = _run(check)
    _manager_set(transfers)
    _manager_set(documents)
    assert nobody == []


def test_community_help_staff_and_alert_routing():
    from core.community_help import alert_recipients, assigned_trainer_id, barn_staff_ids

    async def check(db):
        staff = await barn_staff_ids(db, BARN, ["admin", "barn_manager"])
        by_membership = await assigned_trainer_id(db, BARN, {"trainer_id": "guest_trainer"})
        ended = await assigned_trainer_id(db, BARN, {"trainer_id": "ended_manager"})
        routed = await alert_recipients(db, BARN, {"trainer_id": "guest_trainer"})
        return staff, by_membership, ended, routed
    staff, by_membership, ended, routed = _run(check)
    _manager_set(staff)
    assert by_membership == "guest_trainer" and ended is None
    assert routed[0] == ["guest_trainer"]


def test_need_help_recipients_keep_order_and_show_the_role_held_here():
    from core.care_help import current_recipients

    async def check(db):
        return await current_recipients(db, BARN, ["guest_manager", "ended_manager", "other_manager", "home_manager"])
    rows = _run(check)
    assert [r["user_id"] for r in rows] == ["guest_manager", "home_manager"]
    assert rows[0]["role"] == "barn_manager"   # the membership's role, not the home role (rider)


def test_location_status_notice():
    from core.facility_locations import notify_status

    async def check(db):
        location = {"id": "loc1", "barn_id": BARN, "version": 2, "name": "Stall 4", "status": "closed"}
        sent = await notify_status(db, location, {"id": "home_admin"})
        return sent, {row["user_id"] for row in await db.notifications.find({}).to_list(None)}
    sent, told = _run(check)
    _manager_set(told)
    assert "guest_trainer" in told and "home_admin" not in told and sent == len(told)


def test_provider_kyc_barn_recipients_return_whole_people():
    from core.provider_kyc import barn_recipients

    async def check(db):
        return await barn_recipients(db, {"id": BARN})
    people = _run(check)
    _manager_set({p["id"] for p in people})
    assert all(p.get("full_name") for p in people)


def test_break_glass_notice_counts_a_membership_recorded_by_account_id():
    from core.break_glass import _barn_management_ids

    async def check(db):
        await db.users.insert_one({"id": "account_keyed", "barn_id": "other", "role": "rider"})
        await db.account_memberships.insert_one({**_membership("account_keyed", "barn_owner"), "barn_id": None})
        return await _barn_management_ids(db, BARN)
    found = _run(check)
    _manager_set(found)
    assert "account_keyed" in found


def test_a_custodian_removed_from_the_horse_is_not_told_of_its_missed_care():
    # FD-27 still applies per recipient, whatever barn route the person is on.
    from core.care_lifecycle import sweep_missed_care

    async def check(db):
        now = datetime(2026, 11, 3, 12, tzinfo=timezone.utc)
        window = (now - timedelta(hours=3)).isoformat()
        await db.horses.insert_one({"id": "h1", "barn_id": BARN, "trainer_id": "guest_trainer",
                                    "removed_custodian_user_ids": ["guest_trainer", "guest_manager"]})
        await db.tasks.insert_one({"id": "t1", "tenant_id": "tenant", "barn_id": BARN, "status": "scheduled", "missed_at": None,
                                   "title": "Evening feed", "category": "feed", "linked_horse_ids": ["h1"],
                                   "scheduled_at": window, "window_end": window})
        await sweep_missed_care(db, tenant_id="tenant", now=now, barn_id=BARN)
        return {row["user_id"] for row in await db.notifications.find({}).to_list(None)}
    told = _run(check)
    assert "guest_trainer" not in told and "guest_manager" not in told and "home_manager" in told


def test_missed_care_tells_management_and_the_assigned_trainer_by_membership():
    from core.care_lifecycle import sweep_missed_care

    async def check(db):
        now = datetime(2026, 11, 3, 12, tzinfo=timezone.utc)
        await db.horses.insert_one({"id": "h1", "barn_id": BARN, "name": "Clover", "trainer_id": "guest_trainer"})
        window = (now - timedelta(hours=3)).isoformat()
        await db.tasks.insert_one({"id": "t1", "tenant_id": "tenant", "barn_id": BARN, "status": "scheduled", "missed_at": None,
                                   "title": "Evening feed", "category": "feed", "linked_horse_ids": ["h1"],
                                   "scheduled_at": window, "window_end": window})
        stamped = await sweep_missed_care(db, tenant_id="tenant", now=now, barn_id=BARN)
        return stamped, {row["user_id"] for row in await db.notifications.find({}).to_list(None)}
    stamped, told = _run(check)
    assert stamped == 1
    _manager_set(told)
    assert "guest_trainer" in told

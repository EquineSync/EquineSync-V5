"""core/barn_members.member_ids: who at a barn holds a role there, home barn and second-barn memberships both,
current accounts only (3 Nov 2026: barn notices were missing people who work at a barn by membership)."""
import asyncio
import os
import uuid

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core.barn_members import member_ids

pytestmark = pytest.mark.usefixtures("_require_mongo")


def _run(seed):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=3000)
        db = client["es_barn_members_" + uuid.uuid4().hex[:10]]
        try:
            return await seed(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    return asyncio.run(go())


def _membership(user_id, barn_id, role, **extra):
    return {"id": "m_" + uuid.uuid4().hex[:8], "user_id": user_id, "barn_id": barn_id, "account_id": barn_id,
            "account_type": "facility", "membership_status": "active", "source": "invite", "role": role, **extra}


def test_home_barn_and_second_barn_members_holding_the_role_are_included():
    async def seed(db):
        await db.users.insert_many([
            {"id": "home_mgr", "barn_id": "b1", "role": "barn_manager"},
            {"id": "home_groom", "barn_id": "b1", "role": "groom"},
            {"id": "guest_trainer", "barn_id": "b2", "role": "trainer"},
            {"id": "guest_mgr", "barn_id": "b2", "role": "rider"},          # manager here only by membership
            {"id": "other_barn_mgr", "barn_id": "b2", "role": "barn_manager"},
        ])
        await db.account_memberships.insert_many([
            _membership("guest_trainer", "b1", "trainer"),
            _membership("guest_mgr", "b1", "barn_manager"),
        ])
        return (await member_ids(db, "b1", ["barn_manager", "barn_owner"]),
                await member_ids(db, "b1", ["trainer"]),
                await member_ids(db, "b2", ["barn_manager"]))
    managers, trainers, b2_managers = _run(seed)
    assert managers == ["guest_mgr", "home_mgr"]
    assert trainers == ["guest_trainer"]
    assert b2_managers == ["other_barn_mgr"]   # guest_mgr's home role at b2 is rider


def test_ended_suspended_mirrored_and_roleless_memberships_are_left_out():
    async def seed(db):
        await db.users.insert_many([
            {"id": "ended_home", "barn_id": "b1", "role": "trainer", "account_status": "deleted"},
            {"id": "suspended_guest", "barn_id": "b2", "role": "trainer", "account_status": "suspended"},
            {"id": "ended_membership", "barn_id": "b2", "role": "trainer"},
            {"id": "mirror_only", "barn_id": "b2", "role": "trainer"},
            {"id": "roleless", "barn_id": "b2", "role": "trainer"},
            {"id": "home_rider_with_membership", "barn_id": "b1", "role": "rider"},
            {"id": "closed_home", "barn_id": "b1", "role": "trainer", "account_status": "closed"},
            {"id": "role_suspended_home", "barn_id": "b1", "role": "trainer", "role_status": "suspended"},
            {"id": "closed_guest", "barn_id": "b2", "role": "trainer", "account_status": "closed"},
            {"id": "pending_home", "barn_id": "b1", "role": "trainer", "role_status": "pending_review"},
            {"id": "disabled_home", "barn_id": "b1", "role": "trainer", "disabled": True},
        ])
        await db.account_memberships.insert_many([
            _membership("suspended_guest", "b1", "trainer"),
            _membership("ended_membership", "b1", "trainer", membership_status="ended"),
            _membership("mirror_only", "b1", "trainer", source="users_mirror"),
            {**_membership("roleless", "b1", "trainer"), "role": None},
            _membership("home_rider_with_membership", "b1", "trainer"),   # at their home barn the home role decides
            _membership("closed_guest", "b1", "trainer"),
        ])
        return await member_ids(db, "b1", ["trainer"])
    assert _run(seed) == []


def test_the_primary_barn_includes_users_with_no_barn_id():
    async def seed(db):
        await db.users.insert_many([
            {"id": "legacy_owner", "role": "barn_owner"},
            {"id": "blank_owner", "barn_id": "", "role": "barn_owner"},
            {"id": "elsewhere", "barn_id": "b2", "role": "barn_owner"},
        ])
        return await member_ids(db, "primary", ["barn_owner"])
    assert _run(seed) == ["blank_owner", "legacy_owner"]


def test_no_barn_or_no_roles_reads_nothing():
    async def seed(db):
        return await member_ids(db, "", ["trainer"]), await member_ids(db, "b1", [])
    assert _run(seed) == ([], [])

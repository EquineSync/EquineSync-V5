"""A notice from a barn that isn't the reader's home barn names that barn in its title (3 Nov 2026): people who work
at a second barn now get its notices, and nothing else on the row said which barn they were about."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core import in_app_notices

pytestmark = pytest.mark.usefixtures("_require_mongo")
BARN = "barn_here"


def _run(check):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=3000)
        db = client["es_notice_barn_" + uuid.uuid4().hex[:10]]
        try:
            await db.barns.insert_one({"id": BARN, "name": "Willow Farm", "status": "active"})
            await db.users.insert_many([
                {"id": "home_mgr", "barn_id": BARN, "role": "barn_manager"},
                {"id": "guest_mgr", "barn_id": "other", "role": "rider"},
            ])
            await db.account_memberships.insert_one(
                {"id": "m1", "user_id": "guest_mgr", "barn_id": BARN, "account_id": BARN, "account_type": "facility",
                 "membership_status": "active", "source": "invite", "role": "barn_manager"})
            return await check(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    return asyncio.run(go())


def _titles(rows):
    return {row["user_id"]: row["title"] for row in rows}


def test_the_title_names_the_barn_only_for_a_reader_from_another_barn():
    async def check(db):
        for uid in ("home_mgr", "guest_mgr"):
            await in_app_notices.insert_one(db, {"id": "n_" + uid, "user_id": uid, "barn_id": BARN, "title": "Stall 4 is closed"})
        await in_app_notices.insert_one(db, {"id": "n_nobarn", "user_id": "guest_mgr", "title": "No barn on this row"})
        return await db.notifications.find({}, {"_id": 0}).to_list(None)
    rows = _run(check)
    by_id = {r["id"]: r["title"] for r in rows}
    assert by_id == {"n_home_mgr": "Stall 4 is closed", "n_guest_mgr": "Willow Farm: Stall 4 is closed",
                     "n_nobarn": "No barn on this row"}


def test_an_upsert_and_insert_many_name_it_too():
    async def check(db):
        row = {"id": "n1", "user_id": "guest_mgr", "barn_id": BARN, "title": "Upserted"}
        await in_app_notices.update_one(db, {"id": "n1"}, {"$setOnInsert": row}, upsert=True)
        await in_app_notices.insert_many(db, [{"id": "n2", "user_id": "guest_mgr", "barn_id": BARN, "title": "Many"}])
        await in_app_notices.update_one(db, {"id": "n1"}, {"$set": {"read_at": "now"}})   # not a creation: untouched
        return await db.notifications.find({}, {"_id": 0}).sort("id", 1).to_list(None)
    assert [r["title"] for r in _run(check)] == ["Willow Farm: Upserted", "Willow Farm: Many"]


def test_a_failed_lookup_or_an_unnamed_barn_still_writes_the_notice():
    class Broken:
        def __getattr__(self, name):
            raise RuntimeError("no store")

    async def check(db):
        await db.barns.update_one({"id": BARN}, {"$unset": {"name": 1}})
        await in_app_notices.insert_one(db, {"id": "n1", "user_id": "guest_mgr", "barn_id": BARN, "title": "Plain"})
        kept = await in_app_notices._named(type("D", (), {"users": Broken()})(), {"user_id": "u", "barn_id": "b", "title": "T"})
        return (await db.notifications.find_one({"id": "n1"}))["title"], kept["title"]
    assert _run(check) == ("Plain", "T")


def test_missed_care_reaches_a_second_barn_manager_by_name():
    from core.care_lifecycle import sweep_missed_care

    async def check(db):
        now = datetime(2026, 11, 3, 12, tzinfo=timezone.utc)
        window = (now - timedelta(hours=3)).isoformat()
        await db.tasks.insert_one({"id": "t1", "tenant_id": "tenant", "barn_id": BARN, "status": "scheduled", "missed_at": None,
                                   "title": "Evening feed", "category": "feed", "linked_horse_ids": [],
                                   "scheduled_at": window, "window_end": window})
        await sweep_missed_care(db, tenant_id="tenant", now=now, barn_id=BARN)
        return await db.notifications.find({}, {"_id": 0}).to_list(None)
    rows = _run(check)
    assert _titles(rows) == {"home_mgr": "1 care task missed", "guest_mgr": "Willow Farm: 1 care task missed"}
    assert {r["barn_id"] for r in rows} == {BARN}

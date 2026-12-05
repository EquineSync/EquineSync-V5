"""FF-11-R005, the rest of the row (#1615; lead CQ10 on #1700, 24 Nov 2026; founder FF11-1 and FF11-2, 15 Nov 2026).

FF11-2, "own trainers and management": only the horse's own trainers and barn management publish an update about
it. FF11-1, "frozen at publish": "The owners and lessees at the time it was sent, as training updates work; a later
owner doesn't read earlier ones." Real Mongo, private database, the owner-update router in process with synthetic
people.
"""
import asyncio
import os
import uuid

import httpx
import motor.motor_asyncio
import pytest
from fastapi import FastAPI

BARN = "barn-ff11"
PEOPLE = {
    "mgr": {"role": "barn_manager"},     # barn management
    "tr_own": {"role": "trainer"},       # the horse's own trainer
    "tr_other": {"role": "trainer"},     # a trainer in the barn, not this horse's
    "own": {"role": "horse_owner", "birthdate": "1980-01-01", "minor_status": "adult"},
    "own2": {"role": "horse_owner", "birthdate": "1981-01-01", "minor_status": "adult"},   # an owner added later
    "les": {"role": "horse_owner", "birthdate": "1982-01-01", "minor_status": "adult"},    # the horse's lessee
}


def _scenario(callback):
    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_ff11_{uuid.uuid4().hex[:8]}"]
        for uid, extra in PEOPLE.items():
            await db.users.insert_one({"id": uid, "barn_id": BARN, "email": f"{uid}@example.test", "account_status": "active",
                                       "role_status": "active", "full_name": uid.title(), **extra})
        await db.horses.insert_one({"id": "h1", "barn_id": BARN, "name": "Mercury", "owner_id": "own",
                                    "trainer_id": "tr_own"})
        acting = {"user": None}

        async def list_collection(coll, query=None, sort_field=None, limit=500):
            return await db[coll].find(query or {}, {"_id": 0}).sort(sort_field or "created_at", -1).to_list(limit)
        from routes.owner_updates import build_router
        app = FastAPI()
        app.include_router(build_router(db=db, get_current_user=lambda: acting["user"], list_collection=list_collection,
                                        clean=lambda d: {k: v for k, v in d.items() if k != "_id"},
                                        new_id=lambda: uuid.uuid4().hex), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                def as_(uid):
                    acting["user"] = {"id": uid, "barn_id": BARN, **PEOPLE[uid]}
                    return api
                await callback(db, as_)
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(run())


async def _draft(as_, author="mgr", body="Mercury finished the evening hand-walk."):
    created = await as_(author).post("/api/owner-updates", json={"horse_id": "h1", "body": body})
    assert created.status_code == 200, created.text
    return created.json()


# ---------------- FF11-2: who may publish ----------------

def test_a_trainer_who_is_not_the_horses_own_may_not_publish_its_update():
    async def check(db, as_):
        draft = await _draft(as_)
        refused = await as_("tr_other").post(f"/api/owner-updates/{draft['id']}/publish")
        assert refused.status_code == 403, refused.text
        assert (await db.owner_updates.find_one({"id": draft["id"]}))["status"] == "draft"
    _scenario(check)


def test_a_trainer_who_is_not_the_horses_own_may_not_approve_its_update():
    async def check(db, as_):
        draft = await _draft(as_)
        assert (await as_("mgr").post(f"/api/owner-updates/{draft['id']}/submit")).status_code == 200
        refused = await as_("tr_other").post(f"/api/owner-updates/{draft['id']}/approve")
        assert refused.status_code == 403, refused.text
        assert (await db.owner_updates.find_one({"id": draft["id"]}))["status"] == "pending_review"
    _scenario(check)


@pytest.mark.parametrize("publisher", ["tr_own", "mgr"])
def test_the_horses_own_trainer_and_barn_management_publish_as_before(publisher):
    async def check(db, as_):
        draft = await _draft(as_)
        published = await as_(publisher).post(f"/api/owner-updates/{draft['id']}/publish")
        assert published.status_code == 200, published.text
        assert published.json()["status"] == "published" and published.json()["published_by"] == publisher
    _scenario(check)


@pytest.mark.parametrize("reviewer", ["tr_own", "mgr"])
def test_the_horses_own_trainer_and_barn_management_approve_as_before(reviewer):
    async def check(db, as_):
        draft = await _draft(as_, author="tr_own" if reviewer == "mgr" else "mgr")
        assert (await as_("mgr").post(f"/api/owner-updates/{draft['id']}/submit")).status_code == 200
        approved = await as_(reviewer).post(f"/api/owner-updates/{draft['id']}/approve")
        assert approved.status_code == 200, approved.text
        assert approved.json()["status"] == "published" and approved.json()["reviewed_by"] == reviewer
    _scenario(check)


# ---------------- FF11-1: the audience is the owners and lessees at publish ----------------

async def _lease(db, uid, horse="h1"):
    from datetime import datetime, timedelta, timezone
    await db.horses.update_one({"id": horse}, {"$addToSet": {"lessee_user_ids": uid}})
    await db.horse_access_grants.insert_one({
        "id": f"lease-{uid}", "horse_id": horse, "barn_id": BARN, "grant_type": "lessee", "status": "active",
        "grantee_user_id": uid, "ends_at": (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()})


async def _published(as_, publisher="mgr", body="Mercury finished the evening hand-walk."):
    draft = await _draft(as_, body=body)
    out = await as_(publisher).post(f"/api/owner-updates/{draft['id']}/publish")
    assert out.status_code == 200, out.text
    return out.json()


def test_a_published_update_records_the_owners_and_lessees_of_that_moment():
    async def check(db, as_):
        await _lease(db, "les")
        update = await _published(as_)
        assert (await db.owner_updates.find_one({"id": update["id"]}))["audience_user_ids"] == ["les", "own"]
    _scenario(check)


def test_an_approved_update_records_its_audience_too():
    async def check(db, as_):
        draft = await _draft(as_, author="tr_own")
        assert (await as_("tr_own").post(f"/api/owner-updates/{draft['id']}/submit")).status_code == 200
        assert (await as_("mgr").post(f"/api/owner-updates/{draft['id']}/approve")).status_code == 200
        assert (await db.owner_updates.find_one({"id": draft["id"]}))["audience_user_ids"] == ["own"]
    _scenario(check)


def test_a_later_owner_doesnt_read_an_update_published_before_them():
    async def check(db, as_):
        earlier = await _published(as_)
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2"]}})
        later = await _published(as_, body="Mercury had his feet trimmed.")
        listed = [row["id"] for row in (await as_("own2").get("/api/owner-updates")).json()]
        assert listed == [later["id"]]
        assert (await as_("own2").get(f"/api/owner-updates/{earlier['id']}")).status_code == 404
        assert (await as_("own2").get(f"/api/owner-updates/{later['id']}")).status_code == 200
        # The owner it was sent to still reads both, as before.
        assert sorted(row["id"] for row in (await as_("own").get("/api/owner-updates")).json()) == sorted([earlier["id"], later["id"]])
        assert (await as_("own").get(f"/api/owner-updates/{earlier['id']}")).status_code == 200
    _scenario(check)


def test_an_update_published_before_audiences_were_recorded_reads_as_before():
    async def check(db, as_):
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2"]}})
        await db.owner_updates.insert_one({
            "id": "legacy", "horse_id": "h1", "barn_id": BARN, "body": "An older update.", "kind": "routine",
            "visibility": "owner_facing", "status": "published", "author_user_id": "mgr", "published_by": "mgr",
            "published_at": "2026-11-01T10:00:00+00:00", "created_at": "2026-11-01T10:00:00+00:00"})
        for reader in ("own", "own2"):
            assert [row["id"] for row in (await as_(reader).get("/api/owner-updates")).json()] == ["legacy"], reader
            assert (await as_(reader).get("/api/owner-updates/legacy")).status_code == 200, reader
    _scenario(check)


def test_the_email_audience_is_the_audience_recorded_at_publish():
    async def check(db, as_):
        from core import owner_update_email as oue
        update = await _published(as_)
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["own2"]}})
        doc = await db.owner_updates.find_one({"id": update["id"]}, {"_id": 0})
        assert await oue.care_update_audience(db, doc) == ["own"]   # never the later owner
        legacy = {k: v for k, v in doc.items() if k != "audience_user_ids"}
        assert await oue.care_update_audience(db, legacy) == ["own", "own2"]   # an older row: as before
    _scenario(check)

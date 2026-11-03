"""Founder C47, design row 13 (lead rulings 3 Nov 2026): who reads an owner update when a horse's owner is a minor.

With COMMS_FEATURES=minor_sender_policy on:
- a guardian whose link to the minor owner stands, with the COMMUNICATION scope, reads the horse's published
  owner-facing care updates and the training updates published to the minor, with the child named;
- a minor owner does not read an update whose author may not message minors (stamped at publish, an unstamped
  older one decided now), and each read that hides any leaves one ids-free audit row.
With it off, every read is as before. Real Mongo, private database, the owner-update router in process.
"""
import asyncio
import os
import uuid

import httpx
import motor.motor_asyncio
import pytest
from fastapi import FastAPI

BARN = "barn-r13"
PEOPLE = {
    "mgr": {"role": "barn_manager"},          # management without a training program: may not message minors
    "tr": {"role": "trainer"},                # any trainer may
    "kid": {"role": "horse_owner", "full_name": "Tia Rider", "birthdate": "2011-05-01", "minor_status": "minor_13_to_17"},
    "adult": {"role": "horse_owner", "birthdate": "1980-01-01", "minor_status": "adult"},
    "mom": {"role": "parent", "birthdate": "1980-01-01", "minor_status": "adult"},
    "aunt": {"role": "parent", "birthdate": "1980-01-01", "minor_status": "adult"},
}


def _scenario(callback, *, c47=True, link=None):
    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_r13_{uuid.uuid4().hex[:8]}"]
        for uid, extra in PEOPLE.items():
            await db.users.insert_one({"id": uid, "barn_id": BARN, "email": f"{uid}@example.test", "account_status": "active",
                                       "role_status": "active", "full_name": uid.title(), **extra})
        await db.horses.insert_many([{"id": "h1", "barn_id": BARN, "name": "Halo", "owner_id": "kid"},
                                     {"id": "h2", "barn_id": BARN, "name": "Mercury", "owner_id": "adult"}])
        await db.student_profiles.insert_one({"id": "sp-kid", "barn_id": BARN, "user_id": "kid", "birthdate": "2011-05-01",
                                              "minor_status": "minor_13_to_17"})
        await db.guardian_links.insert_one({"id": "gl-mom", "barn_id": BARN, "student_profile_id": "sp-kid",
                                            "guardian_user_id": "mom", "status": "active", "version": 1,
                                            "authority_scopes": ["COMMUNICATION"], **(link or {})})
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
    old = os.environ.get("COMMS_FEATURES")
    os.environ["COMMS_FEATURES"] = "minor_sender_policy" if c47 else ""
    try:
        asyncio.run(run())
    finally:
        if old is None:
            os.environ.pop("COMMS_FEATURES", None)
        else:
            os.environ["COMMS_FEATURES"] = old


async def _publish(as_, author, horse="h1", body="A good session."):
    made = await as_(author).post("/api/owner-updates", json={"horse_id": horse, "body": body})
    assert made.status_code in (200, 201), made.text
    out = await as_(author).post(f"/api/owner-updates/{made.json()['id']}/publish")
    assert out.status_code == 200, out.text
    return out.json()


def test_with_c47_off_every_read_is_as_before():
    async def check(db, as_):
        by_mgr = await _publish(as_, "mgr")
        assert [u["id"] for u in (await as_("kid").get("/api/owner-updates")).json()] == [by_mgr["id"]]
        assert (await as_("kid").get(f"/api/owner-updates/{by_mgr['id']}")).status_code == 200
        assert (await as_("mom").get("/api/owner-updates")).status_code == 403
        assert (await as_("mom").get(f"/api/owner-updates/{by_mgr['id']}")).status_code == 403
        assert await db.audit_log.count_documents({"action": "minor_communication.owner_update_hidden"}) == 0
    _scenario(check, c47=False)


def test_the_stamp_is_the_authors_real_answer_even_with_c47_off():
    async def check(db, as_):
        assert (await _publish(as_, "mgr"))["author_may_reach_minors"] is False
        assert (await _publish(as_, "tr"))["author_may_reach_minors"] is True
    _scenario(check, c47=False)


def test_a_guardian_reads_their_childs_horse_with_the_child_named():
    async def check(db, as_):
        by_mgr, by_tr = await _publish(as_, "mgr"), await _publish(as_, "tr")
        other = await _publish(as_, "mgr", horse="h2")
        listed = (await as_("mom").get("/api/owner-updates")).json()
        assert sorted(u["id"] for u in listed) == sorted([by_mgr["id"], by_tr["id"]])     # not h2
        assert all(u["for_child"] == "Tia" and u["body"] == "For Tia: A good session." for u in listed)
        one = await as_("mom").get(f"/api/owner-updates/{by_mgr['id']}")
        assert one.status_code == 200 and one.json()["body"].startswith("For Tia: ")
        assert (await as_("mom").get(f"/api/owner-updates/{other['id']}")).status_code == 403
        assert (await as_("mom").get("/api/owner-updates", params={"horse_id": "h2"})).json() == []
        assert (await as_("aunt").get("/api/owner-updates")).status_code == 403               # no link: as before
        draft = await as_("tr").post("/api/owner-updates", json={"horse_id": "h1", "body": "Not yet."})
        assert (await as_("mom").get(f"/api/owner-updates/{draft.json()['id']}")).status_code == 404
    _scenario(check)


@pytest.mark.parametrize("link", [{"authority_scopes": ["WAIVER"]}, {"status": "suspended"}, {"status": "revoked"},
                                  {"restricted_scopes": ["COMMUNICATION"]}])
def test_a_guardian_without_a_standing_communication_link_reads_nothing(link):
    async def check(db, as_):
        update = await _publish(as_, "tr")
        assert (await as_("mom").get("/api/owner-updates")).status_code == 403
        assert (await as_("mom").get(f"/api/owner-updates/{update['id']}")).status_code == 403
    _scenario(check, link=link)


def test_a_minor_owner_does_not_read_an_author_who_may_not_message_minors():
    async def check(db, as_):
        by_mgr, by_tr = await _publish(as_, "mgr"), await _publish(as_, "tr")
        assert [u["id"] for u in (await as_("kid").get("/api/owner-updates")).json()] == [by_tr["id"]]
        assert (await as_("kid").get(f"/api/owner-updates/{by_mgr['id']}")).status_code == 404
        assert (await as_("kid").get(f"/api/owner-updates/{by_tr['id']}")).status_code == 200
        rows = await db.audit_log.find({"action": "minor_communication.owner_update_hidden"}, {"_id": 0}).to_list(10)
        assert [r["metadata"] for r in rows] == [{"kind": "care", "hidden": 1, "shown": 1},
                                                 {"kind": "care", "hidden": 1, "shown": 0}]
        assert not any(p in str(rows) for p in ("kid", "mgr", by_mgr["id"]))                # ids-free
        adult_view = await _publish(as_, "mgr", horse="h2")
        assert [u["id"] for u in (await as_("adult").get("/api/owner-updates")).json()] == [adult_view["id"]]
    _scenario(check)


def test_an_unstamped_older_update_is_decided_from_the_authors_standing_now():
    async def check(db, as_):
        base = {"barn_id": BARN, "horse_id": "h1", "body": "Old.", "kind": "routine", "visibility": "owner_facing",
                "status": "published", "published_at": "2026-10-01T00:00:00+00:00", "created_at": "2026-10-01T00:00:00+00:00"}
        await db.owner_updates.insert_many([{**base, "id": "old-mgr", "author_user_id": "mgr"},
                                            {**base, "id": "old-tr", "author_user_id": "tr"},
                                            {**base, "id": "old-gone", "author_user_id": "nobody"}])
        assert [u["id"] for u in (await as_("kid").get("/api/owner-updates")).json()] == ["old-tr"]
        await db.training_programs.insert_one({"id": "p1", "barn_id": BARN, "trainer_user_id": "mgr", "status": "active"})
        assert sorted(u["id"] for u in (await as_("kid").get("/api/owner-updates")).json()) == ["old-mgr", "old-tr"]
    _scenario(check)


def test_training_updates_follow_the_same_rules():
    async def check(db, as_):
        from core import training_program_updates as tpu
        base = {"barn_id": BARN, "horse_id": "h1", "superseded_by": None, "audience_user_ids": ["kid"], "revision": 1,
                "date": "2026-10-02", "text": "Worked well.", "delivery": {"state": "published", "visible_in_app": True}}
        await db[tpu.UPDATES].insert_many([
            {**base, "id": "t-tr", "work_id": "w1", "published_by_user_id": "tr", "author_may_reach_minors": True},
            {**base, "id": "t-mgr", "work_id": "w2", "published_by_user_id": "mgr", "author_may_reach_minors": False},
            {**base, "id": "t-old", "work_id": "w3", "published_by_user_id": "mgr"}])
        user = lambda uid: {"id": uid, "barn_id": BARN, **PEOPLE[uid]}           # noqa: E731
        kid = await tpu.owner_updates(db, user("kid"), "h1")
        assert [i["id"] for i in kid["items"]] == ["t-tr"]
        mom = await tpu.owner_updates(db, user("mom"), "h1")
        assert sorted(i["id"] for i in mom["items"]) == ["t-mgr", "t-old", "t-tr"]
        assert all(i["for_child"] == "Tia" and i["text"] == "For Tia: Worked well." for i in mom["items"])
        from fastapi import HTTPException
        with pytest.raises(HTTPException):
            await tpu.owner_updates(db, user("aunt"), "h1")
        with pytest.raises(HTTPException):
            await tpu.owner_updates(db, user("mom"), "h2")
    _scenario(check)


def test_training_updates_with_c47_off_are_as_before():
    async def check(db, as_):
        from fastapi import HTTPException
        from core import training_program_updates as tpu
        await db[tpu.UPDATES].insert_one({"id": "t-mgr", "barn_id": BARN, "horse_id": "h1", "superseded_by": None,
                                          "audience_user_ids": ["kid"], "revision": 1, "date": "2026-10-02", "text": "x",
                                          "work_id": "w2", "published_by_user_id": "mgr", "author_may_reach_minors": False})
        kid = await tpu.owner_updates(db, {"id": "kid", "barn_id": BARN, **PEOPLE["kid"]}, "h1")
        assert [i["id"] for i in kid["items"]] == ["t-mgr"]
        with pytest.raises(HTTPException):
            await tpu.owner_updates(db, {"id": "mom", "barn_id": BARN, **PEOPLE["mom"]}, "h1")
    _scenario(check, c47=False)

"""FF-29-R012 PR 1 (`instruction_review_actions`, dormant behind ``COMMS_FEATURES=instruction_review_actions``): a care
instruction review notice needs action while the reader's own need for the change it names is open.

Care (FF-08-R005, behind ``CARE_INSTRUCTION_REVIEWS_ENABLED``) sends ``care_instruction_review.review_needed`` to each
worker with a new need and ``care_instruction_review.urgent_change`` to management; both carry the change's id as
``event_id``. The need is Care's row in ``care_instruction_reviews`` for that change and worker. Nothing here writes to
Care's records.

Real MongoDB, private database, through the notifications router, as in test_notification_actions.py.
"""
import asyncio
import uuid

import httpx
import pytest
from fastapi import FastAPI

import notifications as N
from core import notification_actions as actions
from core.mongo import mongo_client_kwargs

GROOM = {"id": "groom_a", "role": "groom", "barn_id": "barn-a"}
OTHER = {"id": "groom_b", "role": "groom", "barn_id": "barn-a"}
MANAGER = {"id": "mgr_a", "role": "barn_manager", "barn_id": "barn-a"}
REVIEW_NEEDED = "care_instruction_review.review_needed"
URGENT = "care_instruction_review.urgent_change"


def note(nid, user, event_type, change_id, read=False):
    return {"id": nid, "user_id": user["id"], "event_type": event_type, "event_id": change_id, "summary": nid,
            "category": "care_instruction_review", "barn_id": "barn-a", "subject_horse_ids": ["h1"],
            "read_at": "2026-12-01T09:00:00+00:00" if read else None, "created_at": "2026-12-01T08:00:00+00:00"}


def need(worker, change_id, version, status):
    return {"id": f"cir_{change_id}_{worker['id']}", "horse_id": "h1", "barn_id": "barn-a", "worker_id": worker["id"],
            "version": version, "change_id": change_id, "status": status, "urgent": False, "urgent_carried": False,
            "opened_at": "2026-12-01T08:00:00+00:00", "closed_at": None, "reviewed_at": None}


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "instruction_review_actions")
    monkeypatch.setenv("CARE_INSTRUCTION_REVIEWS_ENABLED", "true")


@pytest.fixture
def on_mongo(mongo_url, _require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_ff29_r012_" + uuid.uuid4().hex]
            acting = {"user": GROOM}
            try:
                app = FastAPI()
                app.include_router(N.build_router(db, lambda: acting["user"], include_sms_webhooks=False), prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    def as_(user):
                        acting["user"] = user
                        return api
                    await scenario(db, as_)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


async def listed(api, view="all"):
    r = await api.get(f"/api/notifications?view={view}")
    assert r.status_code == 200, r.text
    return r.json()["items"]


async def waiting(api):
    return [n["id"] for n in await listed(api, "action")]


def test_a_review_notice_waits_while_the_readers_need_is_open_read_or_not(on, on_mongo):
    async def scenario(db, as_):
        await db.care_instruction_reviews.insert_one(need(GROOM, "cic_1", 1, "open"))
        await db.notifications.insert_one(note("n1", GROOM, REVIEW_NEEDED, "cic_1", read=True))
        api = as_(GROOM)
        assert await waiting(api) == ["n1"]
        [item] = await listed(api)
        assert item["action_needed"] is True
    on_mongo(scenario)


def test_v2_supersedes_v1_so_only_the_newer_notice_waits(on, on_mongo):
    async def scenario(db, as_):
        await db.care_instruction_reviews.insert_many([need(GROOM, "cic_1", 1, "superseded"), need(GROOM, "cic_2", 2, "open")])
        await db.notifications.insert_many([note("n1", GROOM, REVIEW_NEEDED, "cic_1"), note("n2", GROOM, REVIEW_NEEDED, "cic_2")])
        assert await waiting(as_(GROOM)) == ["n2"]
    on_mongo(scenario)


def test_a_reviewed_or_unassigned_need_waits_no_longer_and_a_reopened_one_waits_again(on, on_mongo):
    async def scenario(db, as_):
        await db.care_instruction_reviews.insert_many([need(GROOM, "cic_1", 1, "reviewed"), need(GROOM, "cic_2", 1, "unassigned")])
        await db.notifications.insert_many([note("n1", GROOM, REVIEW_NEEDED, "cic_1"), note("n2", GROOM, REVIEW_NEEDED, "cic_2")])
        api = as_(GROOM)
        assert await waiting(api) == []
        await db.care_instruction_reviews.update_one({"change_id": "cic_2"}, {"$set": {"status": "open"}})   # back on the horse
        assert await waiting(api) == ["n2"]
    on_mongo(scenario)


def test_only_the_readers_own_need_counts(on, on_mongo):
    async def scenario(db, as_):
        # Someone else's open need for the same change doesn't make the reader's notice wait.
        await db.care_instruction_reviews.insert_many([need(OTHER, "cic_1", 1, "open"), need(GROOM, "cic_1", 1, "reviewed")])
        await db.notifications.insert_many([note("n1", GROOM, REVIEW_NEEDED, "cic_1"), note("n2", OTHER, REVIEW_NEEDED, "cic_1")])
        assert await waiting(as_(GROOM)) == []
        assert await waiting(as_(OTHER)) == ["n2"]
    on_mongo(scenario)


def test_a_managers_urgent_notice_waits_only_on_a_need_of_their_own(on, on_mongo):
    async def scenario(db, as_):
        await db.notifications.insert_many([note("u1", MANAGER, URGENT, "cic_1"), note("u2", MANAGER, URGENT, "cic_2")])
        await db.care_instruction_reviews.insert_one(need(MANAGER, "cic_2", 2, "open"))   # a manager who works the horse
        api = as_(MANAGER)
        assert await waiting(api) == ["u2"]
        items = {n["id"]: n for n in await listed(api)}
        assert items["u1"]["action_needed"] is False
    on_mongo(scenario)


def test_with_cares_reviews_off_nothing_waits(on, on_mongo, monkeypatch):
    """There is no review page to act on."""
    monkeypatch.setenv("CARE_INSTRUCTION_REVIEWS_ENABLED", "false")

    async def scenario(db, as_):
        await db.care_instruction_reviews.insert_one(need(GROOM, "cic_1", 1, "open"))
        await db.notifications.insert_one(note("n1", GROOM, REVIEW_NEEDED, "cic_1"))
        api = as_(GROOM)
        assert await waiting(api) == []
        [item] = await listed(api)
        assert item["action_needed"] is False
    on_mongo(scenario)


@pytest.mark.parametrize("features", ["", "message_corrections,opened_state"])
def test_switched_off_the_notices_are_not_tracked_and_nothing_changes(on_mongo, monkeypatch, features):
    monkeypatch.setenv("COMMS_FEATURES", features)
    monkeypatch.setenv("CARE_INSTRUCTION_REVIEWS_ENABLED", "true")

    async def scenario(db, as_):
        await db.care_instruction_reviews.insert_one(need(GROOM, "cic_1", 1, "open"))
        await db.notifications.insert_many([note("n1", GROOM, REVIEW_NEEDED, "cic_1"), note("u1", GROOM, URGENT, "cic_1")])
        api = as_(GROOM)
        assert await waiting(api) == []
        for item in await listed(api):
            assert "action_needed" not in item   # untracked, exactly as before
        assert REVIEW_NEEDED not in actions.tracked() and URGENT not in actions.tracked()
    on_mongo(scenario)


def test_the_switch_is_read_when_the_list_is_read(on_mongo, monkeypatch):
    monkeypatch.setenv("CARE_INSTRUCTION_REVIEWS_ENABLED", "true")
    monkeypatch.setenv("COMMS_FEATURES", "")

    async def scenario(db, as_):
        await db.care_instruction_reviews.insert_one(need(GROOM, "cic_1", 1, "open"))
        await db.notifications.insert_one(note("n1", GROOM, REVIEW_NEEDED, "cic_1"))
        api = as_(GROOM)
        assert await waiting(api) == []
        monkeypatch.setenv("COMMS_FEATURES", "instruction_review_actions")
        assert await waiting(api) == ["n1"]
    on_mongo(scenario)


def test_many_notices_cost_one_read(on, on_mongo):
    async def scenario(db, as_):
        notes = []
        for i in range(60):
            await db.care_instruction_reviews.insert_one(need(GROOM, f"cic_{i}", i, "open" if i % 3 == 0 else "reviewed"))
            notes.append(note(f"n{i}", GROOM, REVIEW_NEEDED if i % 2 else URGENT, f"cic_{i}"))
        reads = {"count": 0}

        class Counting:
            def __getitem__(self, name):
                collection = db[name]

                class Counted:
                    def find(self, *args, **kwargs):
                        reads["count"] += 1
                        return collection.find(*args, **kwargs)
                return Counted()

            def __getattr__(self, name):
                return self[name]
        annotated = await actions.annotate(Counting(), notes, GROOM)
        assert reads["count"] <= 2   # one batch per tracked type
        assert {n["id"] for n in annotated if n["action_needed"]} == {f"n{i}" for i in range(60) if i % 3 == 0}
    on_mongo(scenario)


def test_an_unreadable_need_never_claims_an_action(on, on_mongo, monkeypatch):
    async def scenario(db, as_):
        await db.notifications.insert_one(note("n1", GROOM, REVIEW_NEEDED, "cic_1"))

        async def broken(*args, **kwargs):
            raise RuntimeError("store unavailable")
        monkeypatch.setitem(actions.SWITCHED_RESOLVERS, REVIEW_NEEDED, broken)
        api = as_(GROOM)
        assert await waiting(api) == []
        [item] = await listed(api)
        assert item["action_needed"] is False
    on_mongo(scenario)



def test_the_one_notice_helper_follows_the_switch(on_mongo, monkeypatch):
    monkeypatch.setenv("CARE_INSTRUCTION_REVIEWS_ENABLED", "true")

    async def scenario(db, as_):
        await db.care_instruction_reviews.insert_one(need(GROOM, "cic_1", 1, "open"))
        n = note("n1", GROOM, REVIEW_NEEDED, "cic_1")
        monkeypatch.setenv("COMMS_FEATURES", "")
        assert await actions.action_needed(db, n, GROOM) is None   # not tracked
        monkeypatch.setenv("COMMS_FEATURES", "instruction_review_actions")
        assert await actions.action_needed(db, n, GROOM) is True
    on_mongo(scenario)

# ---------------- end to end, with Care's own writers, notices and review ----------------
# The care-profile writer runs in the real app (Care records the change, opens the needs and sends the notices); the
# notices are read through the real notifications route; the review runs through Care's router.
from tests.test_care_instruction_reviews import (PROFILE, db, h, run, task)  # noqa: E402,F401  (db is a fixture)


@pytest.fixture
def care_on(monkeypatch):
    from core import care_instruction_reviews as cir
    monkeypatch.setenv(cir.ENV, "1")
    monkeypatch.setattr(cir, "_indexed", set())
    monkeypatch.setenv("COMMS_FEATURES", "instruction_review_actions")


def waiting_for(client, uid):
    r = client.get("/api/notifications?view=action", headers=h(uid))
    assert r.status_code == 200, r.text
    return [(n["event_type"], n["event_id"]) for n in r.json()["items"]]


def test_with_cares_own_records_v1_stops_waiting_when_v2_lands_and_reviewing_v2_ends_it(client, care_on, db):
    task(db, "t_a", user="groom_a")
    assert client.patch(PROFILE, headers=h("mgr_cir"), json={"feeding": {"amount": "3 qt"}}).status_code == 200
    v1 = db.care_instruction_changes.find_one({"version": 1})["id"]
    assert waiting_for(client, "groom_a") == [(REVIEW_NEEDED, v1)]
    assert client.patch(PROFILE, headers=h("mgr_cir"), json={"feeding": {"amount": "4 qt"}}).status_code == 200
    v2 = db.care_instruction_changes.find_one({"version": 2})["id"]
    assert {n["event_id"] for n in db.notifications.find({"user_id": "groom_a", "event_type": REVIEW_NEEDED})} == {v1, v2}
    assert waiting_for(client, "groom_a") == [(REVIEW_NEEDED, v2)]   # V1's need is superseded
    assert waiting_for(client, "mgr_cir") == []                      # the author isn't asked

    async def review(as_, mdb):
        r = await as_("groom_a", "post", "/api/care/instruction-reviews/horses/h_comet/review", json={"version": 2})
        assert r.status_code == 200, r.text
    run(db, review)
    assert waiting_for(client, "groom_a") == []

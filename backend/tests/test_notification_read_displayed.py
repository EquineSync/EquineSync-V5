"""FF-29-R001: "mark read" acts only on the notifications the reader was shown.

Real MongoDB. The bell used ``/notifications/read-all``, which also marked
unread notifications on other pages and any that arrived after the list was
fetched. ``/notifications/read-displayed`` marks only the ids it is given, only
the caller's own, and nothing but the read marker.
"""
import asyncio
import uuid

import httpx
import pytest
from fastapi import FastAPI

from core.mongo import mongo_client_kwargs
from routes import notification_reads

OWNER = {"id": "owner-1", "role": "horse_owner", "barn_id": "barn"}
EARLIER = "2026-10-01T08:00:00+00:00"


def note(nid, user_id="owner-1", read_at=None, **extra):
    return {"id": nid, "user_id": user_id, "event_type": "owner_request.updated", "summary": nid,
            "read_at": read_at, "created_at": "2026-10-27T10:00:00+00:00", **extra}


@pytest.fixture
def on_mongo(mongo_url, _require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient

    def run(scenario, user=OWNER):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_notification_reads_test_" + uuid.uuid4().hex]
            try:
                app = FastAPI()
                app.include_router(notification_reads.build_router(db, lambda: user), prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    await scenario(db, api)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


async def read_state(db):
    return {n["id"]: n["read_at"] async for n in db.notifications.find({}, {"_id": 0, "id": 1, "read_at": 1})}


def test_only_the_displayed_ids_are_marked_and_other_pages_and_new_arrivals_stay_unread(on_mongo):
    async def scenario(db, api):
        await db.notifications.insert_many([note("shown-1"), note("shown-2"), note("next-page"), note("arrived-later")])
        r = await api.post("/api/notifications/read-displayed", json={"ids": ["shown-1", "shown-2"]})
        assert r.status_code == 200, r.text
        assert r.json() == {"ok": True, "marked": 2}
        state = await read_state(db)
        assert state["shown-1"] and state["shown-2"]
        assert state["next-page"] is None and state["arrived-later"] is None
    on_mongo(scenario)


def test_another_users_notification_is_never_marked_even_when_its_id_is_sent(on_mongo):
    async def scenario(db, api):
        await db.notifications.insert_many([note("mine"), note("theirs", user_id="someone-else")])
        r = await api.post("/api/notifications/read-displayed", json={"ids": ["mine", "theirs"]})
        assert r.json()["marked"] == 1
        state = await read_state(db)
        assert state["mine"] and state["theirs"] is None
    on_mongo(scenario)


def test_an_already_read_notification_keeps_its_first_read_time(on_mongo):
    async def scenario(db, api):
        await db.notifications.insert_many([note("old", read_at=EARLIER), note("new")])
        r = await api.post("/api/notifications/read-displayed", json={"ids": ["old", "new", "new"]})
        assert r.json()["marked"] == 1
        assert (await read_state(db))["old"] == EARLIER
    on_mongo(scenario)


def test_reading_changes_only_the_read_marker_so_the_action_stays_open(on_mongo):
    async def scenario(db, api):
        await db.notifications.insert_one(note("ask", action_required=True, action_state="open",
                                               link="/owner-portal", event_id="req-1"))
        before = await db.notifications.find_one({"id": "ask"}, {"_id": 0})
        await api.post("/api/notifications/read-displayed", json={"ids": ["ask"]})
        after = await db.notifications.find_one({"id": "ask"}, {"_id": 0})
        assert after.pop("read_at") and before.pop("read_at") is None
        assert after == before
    on_mongo(scenario)


@pytest.mark.parametrize("body", [
    {"ids": []},
    {"ids": [f"n{i}" for i in range(notification_reads.MAX_DISPLAYED_IDS + 1)]},
    {"ids": ["a"], "all": True},
    {"ids": [""]},
    {"ids": ["a" * (notification_reads.MAX_ID_LENGTH + 1)]},
    {},
])
def test_an_empty_oversized_or_widened_request_is_refused_and_marks_nothing(on_mongo, body):
    async def scenario(db, api):
        await db.notifications.insert_one(note("a"))
        r = await api.post("/api/notifications/read-displayed", json=body)
        assert r.status_code == 422, r.text
        assert (await read_state(db))["a"] is None
    on_mongo(scenario)


def test_the_assembled_app_serves_the_route_behind_the_facility_dependencies(app):
    import server

    route = next(r for r in app.routes if getattr(r, "path", "") == "/api/notifications/read-displayed")
    assert route.methods == {"POST"}
    assert all(dep in route.dependencies for dep in server.PRODUCT_FACILITY_DEPS)

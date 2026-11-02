"""FF-28-R009 (PR 1): what happened for each person a message names.

Real MongoDB, private database, through the real send path
(core/provider_messaging.compose_message) and the operations router. States
are kept apart per recipient (can read it in the app, bell written or turned
off, email and text not requested, acknowledged), a retry never duplicates or
moves a state back, every recipient the message did not reach comes with an
action, and only the sender and the barn's management can read them.
"""
import asyncio
import uuid

import httpx
import pytest
from fastapi import FastAPI

from core import message_outcomes as outcomes
from core.mongo import mongo_client_kwargs
from test_message_notices import BARN, BODY, OTHER, TRAINER, seed

MANAGER = {"id": "manager", "role": "barn_manager", "barn_id": BARN, "full_name": "Mia Manager"}
FAR_MANAGER = {"id": "far-manager", "role": "barn_manager", "barn_id": OTHER, "full_name": "Far Manager"}


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch):
    async def record(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", record)


@pytest.fixture
def on_mongo(mongo_url, _require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_message_outcomes_" + uuid.uuid4().hex]
            acting = {"user": None}
            try:
                await seed(db)
                for person in (MANAGER, FAR_MANAGER):
                    await db.users.insert_one({**person, "email": person["id"] + "@example.invalid", "email_verified": True,
                                               "account_status": "active", "role_status": "active", "minor_status": "adult"})
                from routes.operations import build_router

                async def list_collection(coll, query=None, sort_field=None, limit=500):
                    return await db[coll].find(query or {}, {"_id": 0}).sort(sort_field or "created_at", -1).to_list(limit)
                app = FastAPI()
                app.include_router(build_router(
                    db=db, get_current_user=lambda: dict(acting["user"]), list_collection=list_collection,
                    clean=lambda d: {k: v for k, v in d.items() if k != "_id"}, new_id=lambda: uuid.uuid4().hex), prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    async def get(user, mid):
                        acting["user"] = user
                        return await api.get(f"/api/messages/{mid}/outcomes")
                    await scenario(db, get)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


async def send(db, mid, **doc):
    from core.provider_messaging import compose_message
    return await compose_message(db, TRAINER, {"subject": "Farrier Friday", "body": BODY, **doc}, None, new_id=lambda: mid)


def by_user(view):
    return {r["user_id"]: r for r in view["recipients"]}


def test_each_person_named_has_their_own_states_and_the_sender_none(on_mongo):
    async def scenario(db, get):
        await send(db, "m-mixed", to_user_id="owner", participant_user_ids=["owner", "groom", "far", "pending"])
        r = await get(TRAINER, "m-mixed")
        assert r.status_code == 200, r.text
        assert r.headers["cache-control"] == "no-store, private"
        rows = by_user(r.json())
        assert set(rows) == {"owner", "groom", "far", "pending"}            # never the sender
        assert rows["owner"]["in_app"] == rows["groom"]["in_app"] == "available"
        assert rows["far"]["in_app"] == rows["pending"]["in_app"] == "not_available"
        assert rows["far"]["actions"] == [outcomes.ACTIONS["not_available"]]
        assert rows["owner"]["notice"] == rows["groom"]["notice"] == "notified"
        assert rows["far"]["notice"] is None                               # never a reader, never notified
        for row in rows.values():
            assert {c["state"] for c in row["channels"].values()} == {"not_requested"}
        counts = r.json()["counts"]
        assert counts == {"recipients": 4, "available": 2, "not_available": 2, "guardian_instead": 0,
                          "notified": 2, "not_notified": 0, "acknowledged": 0}
        assert "delivered" not in str(r.json()).lower()                    # no state claims delivery
        assert BODY not in r.text
    on_mongo(scenario)


def test_a_minor_held_to_their_guardian_shows_as_guardian_instead(on_mongo):
    async def scenario(db, get):
        await send(db, "m-kid", to_user_id="kid", participant_user_ids=["kid", "mom"], guardian_user_ids=["mom"],
                   student_profile_id="sp-kid")
        rows = by_user((await get(TRAINER, "m-kid")).json())
        assert rows["kid"]["in_app"] == "guardian_instead"
        assert rows["kid"]["actions"] == [outcomes.ACTIONS["guardian_instead"]]
        assert rows["mom"]["in_app"] == "available" and rows["mom"]["notice"] == "notified"
    on_mongo(scenario)


def test_a_reader_who_turned_notices_off_is_told_apart_from_one_notified(on_mongo):
    async def scenario(db, get):
        await db.notification_preferences.insert_one({"user_id": "owner", "inbox_enabled": False})
        await send(db, "m-pref", to_user_id="owner", participant_user_ids=["owner", "groom"])
        view = (await get(TRAINER, "m-pref")).json()
        rows = by_user(view)
        assert rows["owner"]["in_app"] == "available" and rows["owner"]["notice"] == "not_notified_preference"
        assert outcomes.ACTIONS["not_notified_preference"] in rows["owner"]["actions"]
        assert rows["groom"]["notice"] == "notified"
        assert view["counts"]["notified"] == 1 and view["counts"]["not_notified"] == 1
    on_mongo(scenario)


def test_acknowledgment_comes_from_the_message_and_an_earlier_wording_does_not_count(on_mongo):
    async def scenario(db, get):
        from core.provider_messaging import acknowledge_message
        await send(db, "m-ack", to_user_id="owner", participant_user_ids=["owner", "groom"])
        owner = await db.users.find_one({"id": "owner"}, {"_id": 0})
        await acknowledge_message(db, owner, "m-ack")
        view = (await get(TRAINER, "m-ack")).json()
        assert by_user(view)["owner"]["acknowledged_at"] and by_user(view)["groom"]["acknowledged_at"] is None
        assert view["counts"]["acknowledged"] == 1
        await db.messages.update_one({"id": "m-ack"}, {"$set": {"correction_version": 2}})   # the wording changed
        view = (await get(TRAINER, "m-ack")).json()
        assert by_user(view)["owner"]["acknowledged_at"] is None and view["counts"]["acknowledged"] == 0
    on_mongo(scenario)


def test_a_retry_or_a_repeated_dispatch_adds_nothing_and_never_moves_back(on_mongo):
    async def scenario(db, get):
        await send(db, "m-retry", to_user_id="owner", participant_user_ids=["owner"])
        message = await db.messages.find_one({"id": "m-retry"}, {"_id": 0})
        assert await outcomes.record_send(db, message, ["owner"]) == 0
        await outcomes.record_notice(db, "m-retry", "owner", False)          # a late pass that would say "off"
        assert await db[outcomes.COLLECTION].count_documents({"message_id": "m-retry"}) == 1
        assert by_user((await get(TRAINER, "m-retry")).json())["owner"]["notice"] == "notified"
    on_mongo(scenario)


def test_a_contact_hold_is_named_without_claiming_anything_was_sent(on_mongo):
    async def scenario(db, get):
        await db.users.update_one({"id": "owner"}, {"$unset": {"email": ""}})
        await send(db, "m-hold", to_user_id="owner", participant_user_ids=["owner"])
        email = by_user((await get(TRAINER, "m-hold")).json())["owner"]["channels"]["email"]
        assert email == {"state": "not_requested", "held": outcomes.HOLD_ACTIONS["held_no_address"]}
    on_mongo(scenario)


@pytest.mark.parametrize("who,mid,status", [
    ("sender", "m-access", 200),
    ("manager", "m-access", 200),
    ("groom", "m-access", 404),          # a recipient, not the sender or management
    ("owner", "m-access", 404),
    ("far-manager", "m-access", 404),    # management of another barn
    ("sender", "missing", 404),
], ids=["sender", "barn-management", "recipient-staff", "recipient-owner", "other-barn-management", "missing"])
def test_only_the_sender_and_the_barns_management_read_outcomes(on_mongo, who, mid, status):
    async def scenario(db, get):
        await send(db, "m-access", to_user_id="owner", participant_user_ids=["owner", "groom"])
        users = {"sender": TRAINER, "manager": MANAGER, "far-manager": FAR_MANAGER,
                 "groom": {"id": "groom", "role": "groom", "barn_id": BARN}, "owner": {"id": "owner", "role": "horse_owner", "barn_id": BARN}}
        r = await get(users[who], mid)
        assert r.status_code == status, r.text
        if status == 404:
            assert r.json() == {"detail": outcomes.UNAVAILABLE} and r.headers["cache-control"] == "no-store, private"
            assert "Owner" not in r.text
    on_mongo(scenario)


def test_a_message_sent_before_outcomes_were_recorded_says_so(on_mongo):
    async def scenario(db, get):
        await db.messages.insert_one({"id": "m-old", "barn_id": BARN, "from_user_id": TRAINER["id"], "to_user_id": "owner",
                                      "subject": "Old", "body": BODY, "created_at": "2026-10-01T00:00:00+00:00", "read_by": []})
        view = (await get(TRAINER, "m-old")).json()
        assert view["recorded"] is False and view["recipients"] == []
    on_mongo(scenario)

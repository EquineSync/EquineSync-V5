"""FF-29-R001: All / Unread / Action needed use an independent read marker
and domain action state.

Real MongoDB, private database, through the notifications router. Action
needed is read from each record's own domain when the list is read: a read
notification whose record still waits stays in Action needed, an unread one
whose record is settled leaves it, and a type with no resolver never appears.
"""
import asyncio
import uuid

import httpx
import pytest
from fastapi import FastAPI

import notifications as N
from core import notification_actions as actions
from core.mongo import mongo_client_kwargs

OWNER = {"id": "own1", "role": "horse_owner", "barn_id": "barn-a"}
STAFF = {"id": "staff1", "role": "barn_manager", "barn_id": "barn-a"}
TRAINER = {"id": "tr1", "role": "trainer", "barn_id": "barn-a"}
OPERATOR = {"id": "op1", "role": "admin", "barn_id": "barn-a", "platform_role": "super_admin"}


def note(nid, user, event_type, event_id, read=False, created="2026-11-01T08:00:00+00:00"):
    return {"id": nid, "user_id": user["id"], "event_type": event_type, "event_id": event_id, "summary": nid,
            "read_at": "2026-11-01T09:00:00+00:00" if read else None, "created_at": created}


@pytest.fixture
def on_mongo(mongo_url, _require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_notification_actions_" + uuid.uuid4().hex]
            acting = {"user": OWNER}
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


async def ids(api, view):
    r = await api.get(f"/api/notifications?view={view}")
    assert r.status_code == 200, r.text
    return [n["id"] for n in r.json()["items"]]


def test_a_document_request_needs_action_until_fulfilled_read_or_not(on_mongo):
    async def scenario(db, as_):
        await db.horses.insert_one({"id": "h1", "barn_id": "barn-a", "name": "Halo", "owner_id": "own1"})
        await db.horse_document_requests.insert_many([
            {"id": "req-open", "horse_id": "h1", "status": "open"},
            {"id": "req-done", "horse_id": "h1", "status": "fulfilled"}])
        await db.notifications.insert_many([
            note("n-open-read", OWNER, "document.requested", "req-open", read=True),
            note("n-done-unread", OWNER, "document.requested", "req-done"),
            note("n-plain", OWNER, "owner_request.updated", "x")])
        api = as_(OWNER)
        assert await ids(api, "action") == ["n-open-read"]               # read, but the request still waits
        assert sorted(await ids(api, "unread")) == ["n-done-unread", "n-plain"]
        listed = {n["id"]: n for n in (await api.get("/api/notifications")).json()["items"]}
        assert listed["n-open-read"]["action_needed"] is True and listed["n-done-unread"]["action_needed"] is False
        assert "action_needed" not in listed["n-plain"]                   # not tracked: never claimed
    on_mongo(scenario)


def test_a_former_owner_is_not_asked_to_upload(on_mongo):
    async def scenario(db, as_):
        await db.horses.insert_one({"id": "h1", "barn_id": "barn-a", "name": "Halo", "owner_id": "someone-else"})
        await db.horse_document_requests.insert_one({"id": "req-open", "horse_id": "h1", "status": "open"})
        await db.notifications.insert_one(note("n1", OWNER, "document.requested", "req-open"))
        assert await ids(as_(OWNER), "action") == []
    on_mongo(scenario)


def test_a_help_request_needs_action_until_anyone_takes_it(on_mongo):
    async def scenario(db, as_):
        await db.care_help_requests.insert_many([
            {"_id": "c1", "id": "c1", "recipients": [{"user_id": "staff1"}], "acknowledged_at": None,
             "responsibility": None, "closure": None},
            {"_id": "c2", "id": "c2", "recipients": [{"user_id": "staff1"}], "acknowledged_at": "2026-11-01T08:05:00+00:00",
             "responsibility": None, "closure": None},
            {"_id": "c3", "id": "c3", "recipients": [{"user_id": "staff1"}], "acknowledged_at": None,
             "responsibility": {"user_id": "staff2"}, "closure": None}])
        await db.notifications.insert_many([note(f"n-{c}", STAFF, "care.help_requested", c) for c in ("c1", "c2", "c3")])
        assert await ids(as_(STAFF), "action") == ["n-c1"]
    on_mongo(scenario)


def test_expired_credits_to_return_need_action_while_due(on_mongo):
    async def scenario(db, as_):
        await db.trainer_package_purchases.insert_one({"id": "p1", "trainer_user_id": "tr1", "refund_due": [
            {"id": "e-due", "state": "due"}, {"id": "e-done", "state": "returned"}]})
        await db.notifications.insert_many([note("n-due", TRAINER, "trainer_package.expiry_refund_due", "e-due"),
                                            note("n-done", TRAINER, "trainer_package.expiry_refund_due", "e-done")])
        assert await ids(as_(TRAINER), "action") == ["n-due"]
    on_mongo(scenario)


def test_an_overdue_review_needs_action_only_for_a_current_operator(on_mongo):
    async def scenario(db, as_):
        await db.break_glass_grants.insert_many([{"id": "g1", "review_status": "pending"},
                                                 {"id": "g2", "review_status": "reviewed"}])
        await db.notifications.insert_many([note("n-g1", OPERATOR, "break_glass_review_overdue", "g1"),
                                            note("n-g2", OPERATOR, "break_glass_review_overdue", "g2")])
        assert await ids(as_(OPERATOR), "action") == ["n-g1"]
        assert await ids(as_({**OPERATOR, "platform_role": None}), "action") == []   # demoted since
    on_mongo(scenario)


def test_a_handover_needs_action_while_one_of_this_owners_horses_is_pending(on_mongo):
    async def scenario(db, as_):
        await db.provider_succession_requests.insert_many([
            {"id": "r1", "succession_id": "s1", "owner_user_id": "own1", "status": "accepted"},
            {"id": "r2", "succession_id": "s1", "owner_user_id": "own1", "status": "pending"},
            {"id": "r3", "succession_id": "s2", "owner_user_id": "own1", "status": "declined"},
            {"id": "r4", "succession_id": "s2", "owner_user_id": "own2", "status": "pending"}])
        await db.notifications.insert_many([note("n-s1", OWNER, "provider_succession.requested", "s1"),
                                            note("n-s2", OWNER, "provider_succession.requested", "s2")])
        assert await ids(as_(OWNER), "action") == ["n-s1"]               # another owner's pending row does not count
    on_mongo(scenario)


def test_only_the_readers_own_notifications_and_an_unknown_view_is_refused(on_mongo):
    async def scenario(db, as_):
        await db.horses.insert_one({"id": "h1", "barn_id": "barn-a", "name": "Halo", "owner_id": "own1"})
        await db.horse_document_requests.insert_one({"id": "req-open", "horse_id": "h1", "status": "open"})
        await db.notifications.insert_one(note("theirs", STAFF, "document.requested", "req-open"))
        api = as_(OWNER)
        assert await ids(api, "action") == [] and await ids(api, "all") == []
        assert (await api.get("/api/notifications?view=everything")).status_code == 422
    on_mongo(scenario)


def test_an_unreadable_record_never_claims_an_action(on_mongo, monkeypatch):
    async def broken(db, n, user):
        raise RuntimeError("store unavailable")
    monkeypatch.setitem(actions.RESOLVERS, "document.requested", broken)

    async def scenario(db, as_):
        await db.notifications.insert_one(note("n1", OWNER, "document.requested", "req"))
        api = as_(OWNER)
        assert await ids(api, "action") == []
        [item] = (await api.get("/api/notifications")).json()["items"]
        assert item["action_needed"] is False
    on_mongo(scenario)

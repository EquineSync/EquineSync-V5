"""FF-28-R001 PR 2: the staff Messaging page opens one conversation.

GET /messages/{id}/conversation returns the message and the replies in it,
each under the staff inbox's own rule (barn_scope.message_visibility_clause,
the same clause GET /messages uses), oldest first. A reply opens its
conversation. Staff only; anything not shown is one 404 that says nothing
about why. Real MongoDB, private database, through the operations router.
"""
import asyncio
import uuid

import httpx
import pytest
from fastapi import FastAPI

from core.mongo import mongo_client_kwargs
from core.notification_links import with_link

BARN = "conv-barn"
USERS = {
    "manager": {"id": "manager", "role": "barn_manager", "barn_id": BARN, "full_name": "Mia Manager"},
    "groom": {"id": "groom", "role": "groom", "barn_id": BARN, "full_name": "Gus Groom"},
    "trainer": {"id": "trainer", "role": "trainer", "barn_id": BARN, "full_name": "Tess Trainer"},
    "owner": {"id": "owner", "role": "horse_owner", "barn_id": BARN, "full_name": "Olive Owner"},
    "elsewhere": {"id": "elsewhere", "role": "barn_manager", "barn_id": "other-barn", "full_name": "Eli Elsewhere"},
}


def msg(mid, at, **extra):
    return {"id": mid, "barn_id": BARN, "subject": "Farrier Friday", "body": f"Body of {mid}", "visibility": "direct",
            "created_at": f"2026-11-01T0{at}:00:00+00:00", "read": False, "read_by": [], "attachments": [], **extra}


ROWS = [
    # A conversation the trainer started with the owner and the groom.
    msg("root", 1, from_user_id="trainer", from_name="Tess Trainer", to_user_id="owner", participant_user_ids=["owner", "groom"],
        minor_recipient_policy={"held_from_user_ids": ["kid"]}, guardian_user_ids=[]),
    # The owner's reply to the trainer (participant reply), and one to the manager only.
    msg("reply-1", 2, from_user_id="owner", from_name="Olive Owner", to_user_id="trainer", participant_user_ids=["owner", "trainer"],
        participant_reply_v1=True, inbox_root_id="root", inbox_parent_id="root"),
    msg("reply-2", 3, from_user_id="owner", from_name="Olive Owner", to_user_id="manager", participant_user_ids=["owner", "manager"],
        participant_reply_v1=True, inbox_root_id="root", inbox_parent_id="reply-1"),
    # Unrelated rows that must never join the conversation.
    msg("private", 4, from_user_id="trainer", to_user_id="owner", participant_user_ids=["owner"]),
    {**msg("far", 5, from_user_id="elsewhere", to_user_id="elsewhere"), "barn_id": "other-barn"},
    msg("look-alike", 6, from_user_id="owner", to_user_id="trainer", inbox_root_id="other-root"),
    # Another barn's row that names the same root: never part of this barn's conversation.
    {**msg("far-reply", 7, from_user_id="elsewhere", to_user_id="manager", inbox_root_id="root"), "barn_id": "other-barn"},
    # A conversation whose first message the groom cannot read, with a reply to the groom.
    msg("hidden-root", 8, from_user_id="trainer", to_user_id="owner", participant_user_ids=["owner"]),
    msg("hidden-reply", 9, from_user_id="owner", to_user_id="groom", participant_user_ids=["owner", "groom"],
        participant_reply_v1=True, inbox_root_id="hidden-root", inbox_parent_id="hidden-root"),
]


@pytest.fixture
def on_mongo(mongo_url, _require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_staff_conversation_" + uuid.uuid4().hex]
            acting = {"user": None}
            try:
                await db.messages.insert_many([dict(r) for r in ROWS])
                from routes.operations import build_router

                async def list_collection(coll, query=None, sort_field=None, limit=500):
                    return await db[coll].find(query or {}, {"_id": 0}).sort(sort_field or "created_at", -1).to_list(limit)
                app = FastAPI()
                app.include_router(build_router(
                    db=db, get_current_user=lambda: dict(acting["user"]), list_collection=list_collection,
                    clean=lambda d: {k: v for k, v in d.items() if k != "_id"}, new_id=lambda: uuid.uuid4().hex), prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    async def get(uid, mid):
                        acting["user"] = USERS[uid]
                        return await api.get(f"/api/messages/{mid}/conversation")

                    async def inbox(uid):
                        acting["user"] = USERS[uid]
                        return {m["id"] for m in (await api.get("/api/messages")).json()}
                    await scenario(get, inbox)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


def ids(response):
    assert response.status_code == 200, response.text
    return [m["id"] for m in response.json()["messages"]]


def test_management_opens_the_message_and_every_reply_oldest_first(on_mongo):
    async def scenario(get, inbox):
        r = await get("manager", "root")
        assert ids(r) == ["root", "reply-1", "reply-2"]
        assert r.json()["conversation_id"] == "root"
        assert r.headers["cache-control"] == "no-store, private"
        # Private recipient fields stay private, as on the inbox list.
        assert all("minor_recipient_policy" not in m and "participant_user_ids" not in m for m in r.json()["messages"])
    on_mongo(scenario)


def test_another_barns_row_naming_the_same_root_never_joins(on_mongo):
    async def scenario(get, inbox):
        assert "far-reply" not in ids(await get("manager", "root"))
    on_mongo(scenario)


def test_a_readable_reply_opens_its_conversation_showing_only_what_the_reader_can_read(on_mongo):
    async def scenario(get, inbox):
        r = await get("groom", "hidden-reply")
        assert r.json()["conversation_id"] == "hidden-root" and ids(r) == ["hidden-reply"]
        assert (await get("groom", "hidden-root")).status_code == 404
    on_mongo(scenario)


def test_a_reply_opens_its_conversation(on_mongo):
    async def scenario(get, inbox):
        r = await get("manager", "reply-2")
        assert r.json()["conversation_id"] == "root" and ids(r) == ["root", "reply-1", "reply-2"]
    on_mongo(scenario)


def test_each_message_in_it_is_shown_only_where_the_staff_inbox_shows_it(on_mongo):
    async def scenario(get, inbox):
        conversation = {"root", "reply-1", "reply-2"}
        for uid in ("groom", "trainer"):
            # Exactly the conversation's rows that this person's inbox lists.
            assert set(ids(await get(uid, "root"))) == conversation & await inbox(uid), uid
        assert ids(await get("groom", "root")) == ["root"]               # named on the message, not on the replies
        assert ids(await get("trainer", "root")) == ["root", "reply-1"]   # the reply to the manager is not theirs
    on_mongo(scenario)


@pytest.mark.parametrize("uid,mid", [
    ("groom", "private"),      # staff, not named on a direct message
    ("groom", "reply-2"),      # a reply they cannot read does not open the conversation
    ("manager", "far"),        # another barn's message
    ("elsewhere", "root"),     # management of another barn
    ("owner", "root"),         # a participant reads through the participant inbox
    ("manager", "missing"),
], ids=["not-named", "unreadable-reply", "other-barn", "other-barn-manager", "participant", "missing"])
def test_anything_not_shown_is_one_404_that_says_nothing_about_why(on_mongo, uid, mid):
    async def scenario(get, inbox):
        r = await get(uid, mid)
        assert r.status_code == 404
        assert r.json() == {"detail": "This conversation is not available here."}
        assert r.headers["cache-control"] == "no-store, private"
        assert "Body of" not in r.text
    on_mongo(scenario)


def test_a_staff_bell_notice_opens_the_conversation():
    note = {"event_type": "message.received", "conversation_id": "root"}
    for role in ("barn_manager", "groom", "trainer", "horse_owner"):
        linked = with_link(note, {"role": role})
        assert linked["link"] == "/messaging?conversation=root" and linked["link_label"] == "Open conversation", role
    assert with_link(note, {"role": "veterinarian"})["link"] == "/dashboard/service-provider"
    assert with_link({"event_type": "message.received"}, {"role": "groom"})["link"] == "/messaging"

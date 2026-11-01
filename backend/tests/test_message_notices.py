"""FF-28-R001: a new message shows in its readers' bell and opens the exact
conversation.

Real MongoDB, private database. The people told are checked against the
participant inbox's own read route (who lists the message), not only a list
written here: anyone the inbox would not show the message to is never told,
the sender never is, a minor the rules held the message from never is, a
retried send or dispatch adds nothing, and the notice carries the subject
but never the body. Bell only: no email is asked for.
"""
import asyncio
import uuid

import httpx
import pytest
from fastapi import APIRouter, FastAPI

import notifications as N
from core import message_notices as notices
from core import participant_inbox as inbox
from core.mongo import mongo_client_kwargs
from core.notification_links import with_link

BARN = "msgn-barn"
OTHER = "msgn-other"
TRAINER = {"id": "trainer", "role": "trainer", "barn_id": BARN, "full_name": "Tess Trainer", "email": "t@example.invalid"}
PEOPLE = [
    # id, role, home barn, extra
    ("owner", "horse_owner", BARN, {}),
    ("peer", "horse_owner", BARN, {}),
    ("teen", "rider", BARN, {"minor_status": "minor_13_to_17"}),
    ("kid", "rider", BARN, {"minor_status": "under_13"}),
    ("mom", "parent", BARN, {}),
    ("far", "horse_owner", OTHER, {}),
    ("pending", "horse_owner", BARN, {"role_status": "pending_review"}),
    ("groom", "groom", BARN, {}),
    ("vet", "veterinarian", OTHER, {}),
]
PARTICIPANTS = {"owner", "peer", "teen", "kid", "mom", "far", "pending"}
BODY = "Private body text that must never reach a notification"


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch):
    async def record(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", record)


async def seed(db):
    await db.barns.insert_many([{"id": BARN, "name": "Notice barn", "status": "active"},
                                {"id": OTHER, "name": "Other barn", "status": "active"}])
    users = [{**TRAINER}] + [{"id": uid, "role": role, "barn_id": home, "full_name": uid.title()} for uid, role, home, _ in PEOPLE]
    extras = {uid: extra for uid, _, _, extra in PEOPLE}
    for user in users:
        await db.users.insert_one({"email": user["id"] + "@example.invalid", "email_verified": True,
                                   "account_status": "active", "role_status": "active", "minor_status": "adult",
                                   **user, **extras.get(user["id"], {})})
        await db.account_memberships.insert_one({
            "id": f"member-{user['id']}", "user_id": user["id"], "account_id": user["barn_id"], "barn_id": user["barn_id"],
            "account_type": "facility", "role": user["role"], "role_status": "active", "membership_status": "active"})
    await db.student_profiles.insert_one({"id": "sp-kid", "barn_id": BARN, "user_id": "kid", "minor_status": "under_13"})
    await db.guardian_links.insert_one({"id": "gl-kid", "barn_id": BARN, "student_profile_id": "sp-kid", "guardian_user_id": "mom",
                                        "status": "active", "authority_scopes": ["COMMUNICATION"], "version": 1})


def message(mid, **extra):
    return {"id": mid, "barn_id": BARN, "from_user_id": TRAINER["id"], "from_name": TRAINER["full_name"],
            "subject": "Saddle fitting Friday", "body": BODY, "created_at": "2026-11-01T08:00:00+00:00",
            "read": False, "read_by": [], **extra}


@pytest.fixture
def on_mongo(mongo_url, _require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_message_notices_" + uuid.uuid4().hex]
            acting = {}
            try:
                await seed(db)
                router = APIRouter()
                inbox.register_read_routes(router, db, lambda: acting["user"])
                app = FastAPI()
                app.include_router(router, prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    async def inbox_lists(uid, mid):
                        """Whether the participant inbox shows this message to them."""
                        acting["user"] = await db.users.find_one({"id": uid}, {"_id": 0, "password_hash": 0})
                        r = await api.get("/api/messages/inbox")
                        if r.status_code != 200:
                            return False
                        return mid in {item["conversation_id"] for item in r.json()["items"]}
                    await scenario(db, inbox_lists)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


async def event_for(db, mid):
    return await db.task_events.find_one({"id": notices.event_id(mid)}, {"_id": 0})


async def bell(db, uid):
    return await db.notifications.find({"user_id": uid}, {"_id": 0}).to_list(None)


def test_told_are_exactly_those_the_read_paths_admit_never_the_sender(on_mongo):
    async def scenario(db, inbox_lists):
        named = ["owner", "mom", "far", "pending", "groom", "vet", TRAINER["id"]]
        row = message("m-all", to_user_id="owner", participant_user_ids=named)
        await db.messages.insert_one(dict(row))
        await notices.emit(db, row, TRAINER)
        told = set((await event_for(db, "m-all"))["recipient_user_ids"])
        # Participants: exactly those the inbox lists it for. The named adults
        # in the barn yes; the one in another barn, the pending account and
        # the one never named (peer) no.
        for uid in sorted(PARTICIPANTS):
            assert (uid in told) == await inbox_lists(uid, "m-all"), uid
        assert told & PARTICIPANTS == {"owner", "mom"}
        # Staff named in their own barn read it on Messaging; a provider reads by id.
        assert {"groom", "vet"} <= told
        assert TRAINER["id"] not in told
    on_mongo(scenario)


def test_a_provider_visibility_message_is_not_in_the_participant_inbox_so_tells_no_participant(on_mongo):
    async def scenario(db, inbox_lists):
        row = message("m-prov", to_user_id="owner", participant_user_ids=["owner", "vet"], visibility="provider")
        await db.messages.insert_one(dict(row))
        await notices.emit(db, row, TRAINER)
        told = set((await event_for(db, "m-prov"))["recipient_user_ids"])
        assert not await inbox_lists("owner", "m-prov")
        assert told == {"vet"}
    on_mongo(scenario)


def test_a_message_held_from_an_under_13_tells_the_child_nothing(on_mongo):
    async def scenario(db, inbox_lists):
        from core.provider_messaging import compose_message
        sent = await compose_message(db, TRAINER, {
            "to_user_id": "kid", "subject": "Saddle fitting Friday", "body": BODY,
            "participant_user_ids": ["kid", "mom"], "guardian_user_ids": ["mom"], "student_profile_id": "sp-kid",
        }, None, new_id=lambda: "m-held")
        stored = await db.messages.find_one({"id": "m-held"}, {"_id": 0})
        assert stored["minor_recipient_policy"]["held_from_user_ids"] == ["kid"]
        event = await event_for(db, "m-held")
        told = set((event or {}).get("recipient_user_ids") or [])
        assert "kid" not in told and TRAINER["id"] not in told
        # The guardian copy tells the guardian, whose inbox shows it.
        assert told == {"mom"} and await inbox_lists("mom", "m-held")
        await N.drain_once(db)
        assert await bell(db, "kid") == [] and await bell(db, TRAINER["id"]) == []
        assert [n["summary"] for n in await bell(db, "mom")] == ["Saddle fitting Friday"]
        assert sent["id"] == "m-held"
    on_mongo(scenario)


def test_a_message_only_a_minor_could_be_named_on_queues_nothing(on_mongo):
    async def scenario(db, inbox_lists):
        row = message("m-teen", to_user_id="teen", participant_user_ids=["teen"])
        await db.messages.insert_one(dict(row))
        assert await notices.emit(db, row, TRAINER) is None
        assert await event_for(db, "m-teen") is None
        assert not await inbox_lists("teen", "m-teen")
    on_mongo(scenario)


def test_a_conversation_the_inbox_refuses_everyone_tells_no_participant(on_mongo):
    """Naming a minor with no student profile makes the inbox refuse the
    whole conversation (it fails closed); the notice follows it."""
    async def scenario(db, inbox_lists):
        row = message("m-mixed", to_user_id="owner", participant_user_ids=["owner", "teen", "groom"])
        await db.messages.insert_one(dict(row))
        await notices.emit(db, row, TRAINER)
        told = set((await event_for(db, "m-mixed"))["recipient_user_ids"])
        assert not await inbox_lists("owner", "m-mixed") and not await inbox_lists("teen", "m-mixed")
        assert told == {"groom"}
    on_mongo(scenario)


def test_a_retry_adds_nothing_and_the_notice_is_title_and_subject_never_the_body(on_mongo, monkeypatch):
    async def scenario(db, inbox_lists):
        row = message("m-retry", to_user_id="owner", participant_user_ids=["owner", "groom", "vet"])
        await db.messages.insert_one(dict(row))
        await notices.emit(db, row, TRAINER)
        await notices.emit(db, row, TRAINER)            # a retried send
        assert await db.task_events.count_documents({"event_type": notices.EVENT_TYPE}) == 1
        await N.drain_once(db)
        await N.drain_once(db)                          # a second pass
        monkeypatch.setattr(N, "_ledger_on", lambda: True)
        event = await db.task_events.find_one({"id": notices.event_id("m-retry")}, {"_id": 0})
        await N._dispatch_event(db, {**event, "inbox_delivered_at": None}, None)   # a re-dispatch with the ledger
        await N._dispatch_event(db, {**event, "inbox_delivered_at": None}, None)
        links = {}
        for uid in ("owner", "groom", "vet"):
            rows = await bell(db, uid)
            ledgered = [r for r in rows if r["id"].startswith("ntf_")]
            assert len(rows) - len(ledgered) == 1 and len(ledgered) <= 1, (uid, rows)
            for note in rows:
                assert note["title"] == "New message from Tess Trainer"
                assert note["summary"] == "Saddle fitting Friday"
                assert note["conversation_id"] == "m-retry"
                assert BODY not in str(note)
            links[uid] = with_link(rows[0], await db.users.find_one({"id": uid}, {"_id": 0}))
        assert links["owner"]["link"] == "/messaging?conversation=m-retry"
        assert links["owner"]["link_label"] == "Open conversation"
        assert links["groom"]["link"] == "/messaging"
        assert links["vet"]["link"] == "/dashboard/service-provider"
        assert await bell(db, TRAINER["id"]) == []
        # Bell only: no email was asked for or recorded.
        assert await db[N.DELIVERY_COLLECTION].count_documents({}) == 0
        dispatched = await db.task_events.find_one({"id": notices.event_id("m-retry")}, {"_id": 0})
        assert "email" not in (dispatched.get("dispatched_channels") or [])
    on_mongo(scenario)


def test_inbox_off_or_access_lost_before_dispatch_writes_no_notice(on_mongo):
    async def scenario(db, inbox_lists):
        row = message("m-later", to_user_id="owner", participant_user_ids=["owner", "groom", "mom"])
        await db.messages.insert_one(dict(row))
        await notices.emit(db, row, TRAINER)
        assert {"owner", "groom"} <= set((await event_for(db, "m-later"))["recipient_user_ids"])
        await db.notification_preferences.insert_one({"user_id": "owner", "inbox_enabled": False})
        await db.account_memberships.update_one({"user_id": "groom"}, {"$set": {"membership_status": "revoked"}})
        await db.users.update_one({"id": "groom"}, {"$set": {"barn_id": OTHER}})
        await N.drain_once(db)
        assert await bell(db, "owner") == []
        assert await bell(db, "groom") == []
    on_mongo(scenario)


def test_a_reader_who_opted_this_event_out_of_the_bell_is_not_told(on_mongo):
    async def scenario(db, inbox_lists):
        row = message("m-rule", to_user_id="owner", participant_user_ids=["owner"])
        await db.messages.insert_one(dict(row))
        await notices.emit(db, row, TRAINER)
        await db.notification_preferences.insert_one({"user_id": "owner", "inbox_enabled": True,
                                                      "inbox_rules": {notices.EVENT_TYPE: []}})
        await N.drain_once(db)
        assert await bell(db, "owner") == []
    on_mongo(scenario)


def test_the_send_succeeds_when_the_notice_cannot_be_queued(on_mongo, monkeypatch):
    async def scenario(db, inbox_lists):
        from core.provider_messaging import compose_message

        async def broken(*args, **kwargs):
            raise RuntimeError("notice store down")
        monkeypatch.setattr(notices, "emit", broken)
        sent = await compose_message(db, TRAINER, {"to_user_id": "owner", "subject": "Board", "body": BODY,
                                                   "participant_user_ids": ["owner"]}, None, new_id=lambda: "m-ok")
        assert sent["id"] == "m-ok"
        assert await db.messages.count_documents({"id": "m-ok"}) == 1
    on_mongo(scenario)

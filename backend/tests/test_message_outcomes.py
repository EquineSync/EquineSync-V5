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


NAMES = {"owner": "Owner", "groom": "Groom", "far": "Far", "pending": "Pending", "kid": "Kid", "mom": "Mom", "dad": "Dad"}


def by_user(view):
    """Rows by the seeded person (rows carry a display name and an opaque key, never a user id)."""
    by_name = {r["name"]: r for r in view["recipients"]}
    assert all("user_id" not in r for r in view["recipients"])
    assert [r["key"] for r in view["recipients"]] == [str(i) for i in range(len(view["recipients"]))]   # positional, never derived from a person
    return {uid: by_name[name] for uid, name in NAMES.items() if name in by_name}


def test_each_person_named_has_their_own_states_and_the_sender_none(on_mongo):
    async def scenario(db, get):
        await send(db, "m-mixed", to_user_id="owner", participant_user_ids=["owner", "groom", "far", "pending"])
        r = await get(TRAINER, "m-mixed")
        assert r.status_code == 200, r.text
        assert r.headers["cache-control"] == "no-store, private"
        rows = by_user(r.json())
        assert set(rows) == {"owner", "groom", "far", "pending"} and len(r.json()["recipients"]) == 4   # never the sender
        assert r.json()["scope"] == "addressed" and "channels" not in str(r.json()["recipients"])
        assert rows["owner"]["in_app"] == rows["groom"]["in_app"] == "available"
        assert rows["far"]["in_app"] == rows["pending"]["in_app"] == "not_available"
        assert rows["far"]["actions"] == [outcomes.ACTIONS["not_available"]]
        assert rows["owner"]["notice"] == rows["groom"]["notice"] == "notified"
        assert rows["far"]["notice"] is None                               # never a reader, never notified
        stored = await db[outcomes.COLLECTION].find({"message_id": "m-mixed"}, {"_id": 0}).to_list(None)
        assert {c["state"] for row in stored for c in row["channels"].values()} == {"not_requested"}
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


def test_a_contact_hold_is_kept_for_later_but_not_shown_to_the_sender(on_mongo):
    async def scenario(db, get):
        await db.users.update_one({"id": "owner"}, {"$unset": {"email": ""}})
        await send(db, "m-hold", to_user_id="owner", participant_user_ids=["owner"])
        stored = await db[outcomes.COLLECTION].find_one({"_id": outcomes.outcome_key("m-hold", "owner")})
        assert stored["channels"]["email"] == {"state": "not_requested", "held_reason": "held_no_address"}
        view = (await get(TRAINER, "m-hold")).json()
        assert "channels" not in view["recipients"][0] and "held_no_address" not in str(view)   # contact details stay private
    on_mongo(scenario)


@pytest.mark.parametrize("doc,scope", [
    ({}, "barn_wide"),
    ({"to_role": "groom"}, "role"),
], ids=["barn-wide", "role"])
def test_a_message_with_no_named_recipients_says_what_it_was(on_mongo, doc, scope):
    async def scenario(db, get):
        # Stored before 2 Nov 2026 (only barn management posts one now, and
        # compose_message refuses it for anyone else): the view still says what it was.
        await db.messages.insert_one({"id": "m-scope", "barn_id": BARN, "from_user_id": TRAINER["id"], "subject": "Farrier Friday",
                                      "body": BODY, "read_by": [], **doc})
        view = (await get(TRAINER, "m-scope")).json()
        assert view["recorded"] is False and view["scope"] == scope
        assert view["scope_note"] == outcomes.SCOPE_NOTES[scope] and "before" not in view["scope_note"]
    on_mongo(scenario)


def test_a_reply_says_it_is_a_reply(on_mongo):
    async def scenario(db, get):
        await db.messages.insert_one({"id": "m-reply", "barn_id": BARN, "from_user_id": TRAINER["id"], "to_user_id": "owner",
                                      "participant_reply_v1": True, "inbox_root_id": "root", "body": BODY, "read_by": []})
        view = (await get(TRAINER, "m-reply")).json()
        assert view["scope"] == "reply"
    on_mongo(scenario)


def test_a_guardian_the_rules_copied_in_is_named_to_the_sender_and_management(on_mongo):
    """Founder, 2 Nov 2026 ~13:05Z: "Show the name"."""
    async def scenario(db, get):
        await db.users.insert_one({"id": "dad", "role": "parent", "barn_id": BARN, "full_name": "Dad", "email": "dad@example.invalid",
                                   "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult"})
        await db.account_memberships.insert_one({"id": "member-dad", "user_id": "dad", "account_id": BARN, "barn_id": BARN,
                                                 "account_type": "facility", "role": "parent", "role_status": "active",
                                                 "membership_status": "active"})
        await db.guardian_links.insert_one({"id": "gl-kid-dad", "barn_id": BARN, "student_profile_id": "sp-kid", "guardian_user_id": "dad",
                                            "status": "active", "authority_scopes": ["COMMUNICATION"], "version": 1})
        await send(db, "m-copy", to_user_id="kid", participant_user_ids=["kid", "mom"], guardian_user_ids=["mom"],
                   student_profile_id="sp-kid")
        stored = await db[outcomes.COLLECTION].find_one({"_id": outcomes.outcome_key("m-copy", "dad")})
        assert stored and stored["guardian_copy"] is True
        sender_names = [r["name"] for r in (await get(TRAINER, "m-copy")).json()["recipients"]]
        manager_names = [r["name"] for r in (await get(MANAGER, "m-copy")).json()["recipients"]]
        assert "Dad" in sender_names and "A guardian" not in sender_names
        assert "Dad" in manager_names
    on_mongo(scenario)


def test_a_sender_who_left_the_barn_no_longer_reads_outcomes_and_a_provider_still_does(on_mongo):
    async def scenario(db, get):
        await send(db, "m-left", to_user_id="owner", participant_user_ids=["owner"])
        assert (await get({**TRAINER, "barn_id": OTHER}, "m-left")).status_code == 404
        from core.provider_messaging import compose_message
        vet = await db.users.find_one({"id": "vet"}, {"_id": 0})
        await compose_message(db, vet, {"subject": "Hoof check", "body": BODY, "to_user_id": "owner",
                                        "participant_user_ids": ["owner"]}, None, new_id=lambda: "m-vet", barn_id=BARN)
        r = await get(vet, "m-vet")                                         # the vet's own barn is another
        assert r.status_code == 200 and by_user(r.json())["owner"]["in_app"] == "available"
        assert (await get(MANAGER, "m-vet")).status_code == 200            # the horse's barn's management
    on_mongo(scenario)


def test_a_deleted_message_has_no_outcomes(on_mongo):
    async def scenario(db, get):
        await send(db, "m-gone", to_user_id="owner", participant_user_ids=["owner"])
        await db.messages.update_one({"id": "m-gone"}, {"$set": {"deleted_at": "2026-11-02T00:00:00+00:00"}})
        assert (await get(TRAINER, "m-gone")).status_code == 404
    on_mongo(scenario)


def test_a_failure_recording_a_notice_never_stops_or_repeats_the_bells(on_mongo, monkeypatch):
    async def scenario(db, get):
        async def broken(*args, **kwargs):
            raise RuntimeError("outcome store down")
        monkeypatch.setattr(outcomes, "record_notice", broken)
        await send(db, "m-bells", to_user_id="owner", participant_user_ids=["owner", "groom"])
        bells = await db.notifications.find({}, {"_id": 0, "user_id": 1}).to_list(None)
        assert sorted(b["user_id"] for b in bells) == ["groom", "owner"]
        import notifications as N
        await N.drain_once(db)
        assert await db.notifications.count_documents({}) == 2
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


async def add_dad(db):
    await db.users.insert_one({"id": "dad", "role": "parent", "barn_id": BARN, "full_name": "Dad", "email": "dad@example.invalid",
                               "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult"})
    await db.account_memberships.insert_one({"id": "member-dad", "user_id": "dad", "account_id": BARN, "barn_id": BARN,
                                             "account_type": "facility", "role": "parent", "role_status": "active",
                                             "membership_status": "active"})


def test_a_guardian_withheld_by_an_open_protected_report_gets_no_outcome_even_as_addressee(on_mongo):
    """HLF-115: an open report about Dad naming the teen withholds him from the
    teen's messages. Even while the message still names him as addressee (the
    source fix is its own PR), he gets no record, so management's view cannot
    hint at the report."""
    async def scenario(db, get):
        from core.safeguarding import REPORT_OPEN, REPORTS_COLLECTION
        await add_dad(db)
        await db.student_profiles.insert_one({"id": "sp-teen", "barn_id": BARN, "user_id": "teen", "minor_status": "minor_13_to_17"})
        for gid in ("mom", "dad"):
            await db.guardian_links.insert_one({"id": f"gl-teen-{gid}", "barn_id": BARN, "student_profile_id": "sp-teen",
                                                "guardian_user_id": gid, "status": "active", "authority_scopes": ["COMMUNICATION"],
                                                "version": 1})
        await db[REPORTS_COLLECTION].insert_one({"id": "rep-1", "barn_id": BARN, "student_profile_id": "sp-teen", "about_user_id": "dad",
                                                 "status": REPORT_OPEN, "guardian_notice_exception": True})
        await send(db, "m-withheld", to_user_id="dad", participant_user_ids=["teen", "mom", "dad"], guardian_user_ids=["mom", "dad"],
                   student_profile_id="sp-teen")
        stored = await db.messages.find_one({"id": "m-withheld"}, {"_id": 0})
        assert stored["minor_recipient_policy"]["guardian_notice_exceptions"] == ["dad"]
        assert await db[outcomes.COLLECTION].find_one({"_id": outcomes.outcome_key("m-withheld", "dad")}) is None
        names = [r["name"] for r in (await get(MANAGER, "m-withheld")).json()["recipients"]]
        assert "Dad" not in names and "Mom" in names
    on_mongo(scenario)


def test_the_send_and_its_bells_survive_when_outcomes_cannot_be_recorded(on_mongo, monkeypatch):
    async def scenario(db, get):
        async def broken(*args, **kwargs):
            raise RuntimeError("outcome store down")
        monkeypatch.setattr(outcomes, "record_send", broken)
        sent = await send(db, "m-survive", to_user_id="owner", participant_user_ids=["owner", "groom"])
        assert sent["id"] == "m-survive" and await db.messages.count_documents({"id": "m-survive"}) == 1
        bells = await db.notifications.find({}, {"_id": 0, "user_id": 1}).to_list(None)
        assert sorted(b["user_id"] for b in bells) == ["groom", "owner"]
        view = (await get(TRAINER, "m-survive")).json()
        assert view["recorded"] is False                                  # truthfully: nothing was recorded
    on_mongo(scenario)


def test_a_re_dispatch_after_the_bells_went_out_records_no_notice(on_mongo):
    async def scenario(db, get):
        import notifications as N
        from core import message_notices
        await send(db, "m-again", to_user_id="owner", participant_user_ids=["owner"])
        key = outcomes.outcome_key("m-again", "owner")
        await db[outcomes.COLLECTION].update_one({"_id": key}, {"$unset": {"notice": ""}})
        event = await db.task_events.find_one({"id": message_notices.event_id("m-again")}, {"_id": 0})
        assert event.get("inbox_delivered_at") or event.get("dispatched_at")
        await N._dispatch_event(db, {**event, "inbox_delivered_at": event.get("inbox_delivered_at") or event["dispatched_at"]}, None)
        assert "notice" not in await db[outcomes.COLLECTION].find_one({"_id": key})   # no bell written in that pass, nothing claimed
        assert await db.notifications.count_documents({"user_id": "owner"}) == 1
    on_mongo(scenario)


def test_a_message_sent_before_outcomes_were_recorded_says_so(on_mongo):
    async def scenario(db, get):
        await db.messages.insert_one({"id": "m-old", "barn_id": BARN, "from_user_id": TRAINER["id"], "to_user_id": "owner",
                                      "subject": "Old", "body": BODY, "created_at": "2026-10-01T00:00:00+00:00", "read_by": []})
        view = (await get(TRAINER, "m-old")).json()
        assert view["recorded"] is False and view["recipients"] == [] and view["scope"] == "not_recorded"
    on_mongo(scenario)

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
    ("vet", "veterinarian", OTHER, {"subscription_plan_code": "service_provider_premium", "subscription_status": "active"}),
    ("basicvet", "veterinarian", OTHER, {}),
    # Several barns, one sign-in (core/active_barn): asked with the role
    # their membership in the message's barn gives.
    ("dual", "horse_owner", OTHER, {}),            # a trainer in BARN
    ("flip", "trainer", OTHER, {}),                # an owner in BARN
    ("private", "horse_owner", "ws-private", {"workspace": "private"}),  # an owner in BARN
]
IN_BARN = {"dual": "trainer", "flip": "horse_owner", "private": "horse_owner"}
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
    for uid, role in IN_BARN.items():
        await db.account_memberships.insert_one({
            "id": f"member-{uid}-{BARN}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
            "account_type": "facility", "role": role, "role_status": "active", "membership_status": "active"})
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
                        """Whether the participant inbox shows this message to them,
                        signed in and in the message's barn (as get_current_user
                        puts them there from X-Active-Barn)."""
                        from fastapi import HTTPException
                        from core.active_barn import apply_active_barn
                        user = await db.users.find_one({"id": uid}, {"_id": 0, "password_hash": 0})
                        try:
                            await apply_active_barn(db, user, BARN)
                        except HTTPException:
                            return False
                        if user["role"] not in inbox.PARTICIPANT_ROLES:
                            return False
                        acting["user"] = user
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
        # Staff named in their own barn read it on Messaging; a Premium
        # provider reads by id.
        assert {"groom", "vet"} <= told
        assert TRAINER["id"] not in told
    on_mongo(scenario)


def test_a_provider_without_premium_messaging_cannot_read_it_so_is_not_told(on_mongo):
    async def scenario(db, inbox_lists):
        row = message("m-basic", to_user_id="vet", participant_user_ids=["vet", "basicvet"])
        await db.messages.insert_one(dict(row))
        await notices.emit(db, row, TRAINER)
        assert (await event_for(db, "m-basic"))["recipient_user_ids"] == ["vet"]
    on_mongo(scenario)


def test_a_legacy_account_with_no_barn_is_told_in_primary(on_mongo):
    async def scenario(db, inbox_lists):
        # get_current_user puts a row with no barn_id in "primary"; with no
        # membership rows the staff Messaging page there lists what names them.
        await db.users.insert_one({"id": "oldgroom", "role": "groom", "full_name": "Old Groom", "email": "og@example.invalid",
                                   "email_verified": True, "account_status": "active", "role_status": "active"})
        row = message("m-legacy", barn_id="primary", to_user_id="oldgroom", participant_user_ids=["oldgroom"])
        await db.messages.insert_one(dict(row))
        await notices.emit(db, row, TRAINER)
        assert (await event_for(db, "m-legacy"))["recipient_user_ids"] == ["oldgroom"]
    on_mongo(scenario)


def test_a_provider_who_is_also_an_owner_in_the_barn_is_told_through_the_owner_inbox(on_mongo):
    async def scenario(db, inbox_lists):
        await db.account_memberships.insert_one({
            "id": f"member-basicvet-{BARN}", "user_id": "basicvet", "account_id": BARN, "barn_id": BARN,
            "account_type": "facility", "role": "horse_owner", "role_status": "active", "membership_status": "active"})
        row = message("m-vet-owner", to_user_id="basicvet", participant_user_ids=["basicvet"])
        await db.messages.insert_one(dict(row))
        await notices.emit(db, row, TRAINER)
        assert await inbox_lists("basicvet", "m-vet-owner")
        assert (await event_for(db, "m-vet-owner"))["recipient_user_ids"] == ["basicvet"]
    on_mongo(scenario)


def test_someone_in_several_barns_is_asked_with_their_role_in_the_messages_barn(on_mongo):
    async def scenario(db, inbox_lists):
        # An owner at home and a trainer in BARN reads it on the staff page there.
        # An owner whose home is a private workspace reads it in BARN's inbox.
        row = message("m-multi", to_user_id="dual", participant_user_ids=["dual", "flip", "private"])
        await db.messages.insert_one(dict(row))
        await notices.emit(db, row, TRAINER)
        told = set((await event_for(db, "m-multi"))["recipient_user_ids"])
        assert told == {"dual", "flip", "private"}
        assert await inbox_lists("flip", "m-multi") and await inbox_lists("private", "m-multi")
        # A trainer at home who is an owner in BARN is asked as an owner: a
        # provider-visibility message that names them lists in the participant
        # inbox there (G-096), so they are told, as the trainer here is.
        vet = {"id": "vet", "role": "veterinarian", "barn_id": OTHER, "full_name": "Vet", "email": "vet@example.invalid"}
        named = message("m-multi-prov", from_user_id="vet", from_name="Vet", to_user_id="flip",
                        participant_user_ids=["flip", "dual", "vet"], visibility="provider", horse_id="h-prov",
                        horse_name="Comet", provider_user_id="vet", provider_message=True)
        await db.messages.insert_one(dict(named))
        await notices.emit(db, named, vet)
        assert await inbox_lists("flip", "m-multi-prov")
        assert set((await event_for(db, "m-multi-prov"))["recipient_user_ids"]) == {"dual", "flip"}
    on_mongo(scenario)


def test_a_provider_visibility_message_is_in_the_inbox_of_the_participant_it_names_only(on_mongo):
    """G-096: a provider's message to an owner (core/provider_messaging.send_provider_message) lists in that owner's
    inbox, so they are told. It once listed for nobody, and so told nobody, while the provider's record said it was
    sent. Another owner in the barn, never named, still neither reads it nor is told."""
    async def scenario(db, inbox_lists):
        vet = {"id": "vet", "role": "veterinarian", "barn_id": OTHER, "full_name": "Vet", "email": "vet@example.invalid"}
        row = message("m-prov", from_user_id="vet", from_name="Vet", to_user_id="owner", participant_user_ids=["owner", "vet"],
                      visibility="provider", horse_id="h-prov", horse_name="Comet", provider_user_id="vet", provider_message=True)
        await db.messages.insert_one(dict(row))
        await notices.emit(db, row, vet)
        assert await inbox_lists("owner", "m-prov") and not await inbox_lists("peer", "m-prov")
        event = await event_for(db, "m-prov")
        assert event is not None and set(event["recipient_user_ids"]) == {"owner"}
        # Visibility "provider" chosen by another sender makes no provider's message: it reads as before.
        marked = message("m-prov-marked", to_user_id="owner", participant_user_ids=["owner"], visibility="provider")
        await db.messages.insert_one(dict(marked))
        assert await notices.emit(db, marked, TRAINER) is None
        assert not await inbox_lists("owner", "m-prov-marked")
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


@pytest.fixture
def no_email(monkeypatch):
    """Every way the dispatcher could email, recorded."""
    sent = []

    async def deliver(*args, **kwargs):
        sent.append(args)
        return "accepted"
    monkeypatch.setattr(N, "_deliver_email", deliver)
    monkeypatch.setattr(N, "_ledgered_email", deliver)
    return sent


async def wants_this_by_email(db, uid):
    """A reader whose own rules ask for this event type by email too."""
    await db.notification_preferences.insert_one({"user_id": uid, "inbox_enabled": True, "email_enabled": True,
                                                  "email_rules": {notices.EVENT_TYPE: "*"}})


@pytest.mark.parametrize("ledger", [False, True], ids=["plain", "ledger"])
def test_a_retry_adds_nothing_and_the_notice_is_title_and_subject_never_the_body(on_mongo, monkeypatch, no_email, ledger):
    async def scenario(db, inbox_lists):
        monkeypatch.setattr(N, "_ledger_on", lambda: ledger)
        await wants_this_by_email(db, "owner")
        row = message("m-retry", to_user_id="owner", participant_user_ids=["owner", "groom", "vet"])
        await db.messages.insert_one(dict(row))
        await notices.emit(db, row, TRAINER)
        await notices.emit(db, row, TRAINER)            # a retried send
        assert await db.task_events.count_documents({"event_type": notices.EVENT_TYPE}) == 1
        await N.drain_once(db)
        await N.drain_once(db)                          # a second pass
        if ledger:
            # A pass that delivered and then failed before recording it runs again.
            event = await event_for(db, "m-retry")
            await N._dispatch_event(db, {**event, "inbox_delivered_at": None}, None)
        links = {}
        for uid in ("owner", "groom", "vet"):
            rows = await bell(db, uid)
            assert len(rows) == 1, (uid, rows)
            note = rows[0]
            assert note["title"] == "New message from Tess Trainer"
            assert note["summary"] == "Saddle fitting Friday"
            assert note["conversation_id"] == "m-retry"
            assert BODY not in str(note)
            links[uid] = with_link(note, await db.users.find_one({"id": uid}, {"_id": 0}))
        assert links["owner"]["link"] == "/messaging?conversation=m-retry"
        assert links["owner"]["link_label"] == "Open conversation"
        assert links["groom"]["link"] == "/messaging?conversation=m-retry"   # the staff page opens it too (PR 2)
        assert links["vet"]["link"] == "/dashboard/service-provider"
        assert await bell(db, TRAINER["id"]) == []
        # Bell only: not emailed, even to a reader whose rules ask for it.
        assert no_email == []
        assert await db[N.DELIVERY_COLLECTION].count_documents({}) == 0
        dispatched = await event_for(db, "m-retry")
        assert dispatched["dispatched_channels"] == ["inbox"]
    on_mongo(scenario)


def test_the_subject_is_shown_as_the_inbox_shows_it(on_mongo):
    async def scenario(db, inbox_lists):
        secret = "cus_" + "A1b2C3d4E5f6G7h8"
        row = message("m-redact", to_user_id="owner", participant_user_ids=["owner"], subject=f"Key {secret}")
        await db.messages.insert_one(dict(row))
        await notices.emit(db, row, TRAINER)
        subject = (await event_for(db, "m-redact"))["payload_snapshot"]["subject"]
        assert secret not in subject and subject == inbox.text(f"Key {secret}")
    on_mongo(scenario)


def test_inbox_off_or_access_lost_before_dispatch_writes_no_notice(on_mongo, monkeypatch):
    async def scenario(db, inbox_lists):
        # A drain pass stuck on the event outlasts the send's wait, so the event
        # goes out later and the read paths are asked again then.
        async def held(db, event_id, mailer=None):
            return False
        monkeypatch.setattr(N, "dispatch_now", held)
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


async def queued(db, mid):
    """A sent message whose notice event is queued, as a drain pass finds it."""
    row = message(mid, to_user_id="owner", participant_user_ids=["owner"])
    await db.messages.insert_one(dict(row))
    real = N.dispatch_now
    async def not_yet(db, event_id, mailer=None):
        return False
    N.dispatch_now = not_yet
    try:
        await notices.emit(db, row, TRAINER)
    finally:
        N.dispatch_now = real
    return notices.event_id(mid)


def held_by_a_drain(monkeypatch, test_db, fail=False):
    """Hold a drain pass inside its dispatch until released, as if the send
    lost the race for the event's claim."""
    started, release, real = asyncio.Event(), asyncio.Event(), N._dispatch_event
    async def held(db, event, mailer):
        if db is not test_db:                               # the app's own dispatcher, in a full run
            return await real(db, event, mailer)
        monkeypatch.setattr(N, "_dispatch_event", real)     # only this pass is held
        started.set()
        await release.wait()
        if fail:
            raise RuntimeError("the pass failed")
        await real(db, event, mailer)
    monkeypatch.setattr(N, "_dispatch_event", held)
    return started, release


def test_a_send_that_lost_the_claim_to_a_drain_returns_only_when_the_notice_exists(on_mongo, monkeypatch):
    async def scenario(db, inbox_lists):
        eid = await queued(db, "m-race")
        started, release = held_by_a_drain(monkeypatch, db)
        drain = asyncio.create_task(N.drain_once(db))
        await asyncio.wait_for(started.wait(), 10)
        send = asyncio.create_task(N.dispatch_now(db, eid))
        await asyncio.sleep(0.2)
        assert not send.done() and await bell(db, "owner") == []
        release.set()
        assert await send is True
        assert [row["event_type"] for row in await bell(db, "owner")] == [notices.EVENT_TYPE]
        await drain
    on_mongo(scenario)


def test_a_send_takes_over_when_the_drain_holding_its_event_fails(on_mongo, monkeypatch):
    async def scenario(db, inbox_lists):
        eid = await queued(db, "m-failed")
        started, release = held_by_a_drain(monkeypatch, db, fail=True)
        drain = asyncio.create_task(N.drain_once(db))
        await asyncio.wait_for(started.wait(), 10)
        send = asyncio.create_task(N.dispatch_now(db, eid))
        await asyncio.sleep(0.1)
        release.set()
        assert await send is True
        assert len(await bell(db, "owner")) == 1
        await drain
    on_mongo(scenario)


def test_a_stuck_drain_costs_the_send_a_bounded_wait_and_the_lease_still_frees_the_event(on_mongo, monkeypatch):
    async def scenario(db, inbox_lists):
        eid = await queued(db, "m-stuck")
        monkeypatch.setattr(N, "DISPATCH_WAIT_SECONDS", 0.2)
        await db.task_events.update_one({"id": eid}, {"$set": {"dispatch_claim": {"token": "stuck", "until": "2999-01-01T00:00:00+00:00"}}})
        assert await asyncio.wait_for(N.dispatch_now(db, eid), 3) is False
        assert await bell(db, "owner") == []
        await db.task_events.update_one({"id": eid}, {"$set": {"dispatch_claim.until": "2000-01-01T00:00:00+00:00"}})
        await N.drain_once(db)
        assert len(await bell(db, "owner")) == 1
    on_mongo(scenario)


def test_a_send_does_not_wait_for_an_event_nothing_is_working_on(on_mongo, monkeypatch):
    async def scenario(db, inbox_lists):
        monkeypatch.setattr(N, "DISPATCH_WAIT_SECONDS", 30)
        assert await asyncio.wait_for(N.dispatch_now(db, "no-such-event"), 3) is False
        held = await queued(db, "m-held")
        await db.task_events.update_one({"id": held}, {"$set": {"hold_until": "2999-01-01T00:00:00+00:00"}})
        assert await asyncio.wait_for(N.dispatch_now(db, held), 3) is False
        sent = await queued(db, "m-sent")
        assert await N.dispatch_now(db, sent) is True
        assert await asyncio.wait_for(N.dispatch_now(db, sent), 3) is True
        assert len(await bell(db, "owner")) == 1      # the sent one, once; the held one is still held
    on_mongo(scenario)


def test_a_reader_who_opted_this_event_out_of_the_bell_is_not_told(on_mongo):
    async def scenario(db, inbox_lists):
        await db.notification_preferences.insert_one({"user_id": "owner", "inbox_enabled": True,
                                                      "inbox_rules": {notices.EVENT_TYPE: []}})
        row = message("m-rule", to_user_id="owner", participant_user_ids=["owner"])
        await db.messages.insert_one(dict(row))
        await notices.emit(db, row, TRAINER)
        await N.drain_once(db)
        assert await bell(db, "owner") == []
    on_mongo(scenario)


def test_the_notices_exist_when_the_send_returns_and_nothing_lands_later(on_mongo):
    """A snapshot taken right after a send sees every notice it makes: the
    dispatcher's later passes add nothing (the race that failed #907's gate)."""
    async def scenario(db, inbox_lists):
        from core.provider_messaging import compose_message
        await compose_message(db, TRAINER, {"to_user_id": "owner", "subject": "Board", "body": BODY,
                                            "participant_user_ids": ["owner", "groom"]}, None, new_id=lambda: "m-now")
        after_send = await db.notifications.find({}, {"_id": 0}).sort("id", 1).to_list(None)
        assert sorted(n["user_id"] for n in after_send) == ["groom", "owner"]
        event = await event_for(db, "m-now")
        assert event.get("dispatched_at") and "dispatch_claim" not in event
        assert await N.drain_once(db) == 0                  # nothing left for a pass to take
        assert await db.notifications.find({}, {"_id": 0}).sort("id", 1).to_list(None) == after_send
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

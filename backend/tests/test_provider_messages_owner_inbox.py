"""G-096: a service provider's message reads in the inbox of the person it names.

A provider writes about a horse to one person it offers them (core/provider_messaging.recipients_for_horse: every
owner, the trainer, the barn's staff, a minor's guardians in the minor's place), stored with visibility "provider".
Staff read it on the Messaging page; an owner, rider or parent reads Messages through the participant inbox. That
inbox listed only its own visibilities, so the owner never saw the message and, since the bell asks the inbox who
can read (core/message_notices.admissions), was never told either, while the provider's record said it was sent.

Real MongoDB, private database, the real send paths. Here:

* the named owner and a named guardian each list and open the message, and are told once;
* nobody it doesn't name reads it: a co-owner of the same horse, another owner in the barn, someone in another barn;
* staff read it on Messaging as before;
* an owner's own question to a visit's provider, and the provider's answer, both list for that owner;
* only a provider's own send or an owner's question to a visit's provider is one: a sender choosing visibility
  "provider" for another message makes no provider's message;
* it can't be replied to here;
* Block is offered on it, and blocks the provider as any member (decided 25 Dec 2026): the provider's next message to
  the blocker is refused with the words every refused send gets, and their messages to anyone else, the barn's manager
  included, still go, and their visit and invoice notices still reach the blocker's bell. A minor owner's guardian,
  who reads for them, may block too. A provider who is also a trainer assigned to the blocker's horse can't be
  blocked, as any such trainer;
* a listing the provider shares in it (FF-27 D5, core/directory_shares) shows its card, as the directory shows it now,
  to the owner it names, and an owner it doesn't name reads nothing of it.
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

BARN = "pmo-barn"
OTHER = "pmo-other"
SUBJECT = "Dental float follow-up"
BODY = "The float went well; recheck the upper left molar in six months."
VET = {"id": "vet", "role": "veterinarian", "barn_id": OTHER, "full_name": "Val Vet", "email": "vet@example.invalid",
       "subscription_plan_code": "service_provider_premium", "subscription_status": "active"}
PEOPLE = [
    # id, role, home barn, extra
    ("owner", "horse_owner", BARN, {}),
    ("coowner", "horse_owner", BARN, {}),      # owns the same horse, not written to
    ("peer", "horse_owner", BARN, {}),         # another owner in the barn
    ("kid", "rider", BARN, {"minor_status": "under_13"}),
    ("mom", "parent", BARN, {}),               # the kid's guardian
    ("far", "horse_owner", OTHER, {}),         # an owner in another barn
    ("manager", "barn_manager", BARN, {}),
    ("groom", "groom", BARN, {}),
]
# What recipients_for_horse offers for the horse: its adult owners, the barn's staff, and the minor co-owner's
# guardian in the minor's place (founder C47). Its grant check is core/provider_access's, tested there.
OFFERED = ["owner", "coowner", "mom", "manager", "groom"]


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch):
    async def record(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", record)


@pytest.fixture(autouse=True)
def _offered(monkeypatch):
    from core import provider_messaging as pm

    async def recipients_for_horse(db, user, horse_id):
        assert user["id"] == VET["id"] and horse_id == "h1"
        return {"horse": {"id": "h1", "name": "Comet", "barn_id": BARN}, "recipients": [], "recipient_ids": list(OFFERED)}
    monkeypatch.setattr(pm, "recipients_for_horse", recipients_for_horse)


async def seed(db):
    await db.barns.insert_many([{"id": BARN, "name": "Provider barn", "status": "active"},
                                {"id": OTHER, "name": "Other barn", "status": "active"}])
    users = [{**VET}] + [{"id": uid, "role": role, "barn_id": home, "full_name": uid.title()} for uid, role, home, _ in PEOPLE]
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
    await db.horses.insert_one({"id": "h1", "barn_id": BARN, "name": "Comet", "owner_id": "owner",
                                "secondary_owner_ids": ["coowner", "kid"]})


@pytest.fixture
def on_mongo(mongo_url, _require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import contact_block_routes

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_provider_owner_inbox_" + uuid.uuid4().hex]
            acting = {}
            try:
                await seed(db)
                router = APIRouter()
                inbox.register_read_routes(router, db, lambda: acting["user"])
                app = FastAPI()
                app.include_router(router, prefix="/api")
                app.include_router(contact_block_routes.build_router(db=db, get_current_user=lambda: acting["user"]),
                                   prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    async def signed_in(uid, barn=BARN):
                        """The participant, signed in and in ``barn`` (as get_current_user puts them there from
                        X-Active-Barn); None for someone who can't be there or doesn't read the participant inbox."""
                        from fastapi import HTTPException
                        from core.active_barn import apply_active_barn
                        user = await db.users.find_one({"id": uid}, {"_id": 0, "password_hash": 0})
                        try:
                            await apply_active_barn(db, user, barn)
                        except HTTPException:
                            return None
                        if user["role"] not in inbox.PARTICIPANT_ROLES:
                            return None
                        acting["user"] = user
                        return user

                    async def call(uid, method, path, barn=BARN, **kwargs):
                        if not await signed_in(uid, barn):
                            return None
                        return await api.request(method, path, **kwargs)

                    async def lists(uid, mid, barn=BARN):
                        r = await call(uid, "GET", "/api/messages/inbox", barn)
                        return bool(r is not None and r.status_code == 200
                                    and mid in {item["conversation_id"] for item in r.json()["items"]})

                    async def opens(uid, mid):
                        r = await call(uid, "GET", "/api/messages/conversation", params={"conversation_id": mid})
                        return r.json() if r is not None and r.status_code == 200 else None

                    await scenario(db, {"lists": lists, "opens": opens, "call": call, "signed_in": signed_in})
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


async def from_vet(db, mid, to, **share):
    from core.provider_messaging import send_provider_message
    sent = await send_provider_message(db, VET, horse_id="h1", to_user_id=to, subject=SUBJECT, body=BODY,
                                       request=None, new_id=lambda: mid, **share)
    stored = await db.messages.find_one({"id": mid}, {"_id": 0})
    assert sent["id"] == mid and stored["visibility"] == "provider" and stored["to_user_id"] == to
    return stored


async def told(db, mid):
    event = await db.task_events.find_one({"id": notices.event_id(mid)}, {"_id": 0})
    return sorted((event or {}).get("recipient_user_ids") or [])


async def bell(db, uid):
    return [n.get("summary") for n in await db.notifications.find({"user_id": uid}, {"_id": 0}).to_list(None)]


def test_the_owner_and_the_guardian_a_provider_writes_to_each_read_it_and_are_told_once(on_mongo):
    async def scenario(db, app):
        await from_vet(db, "m-owner", "owner")
        await from_vet(db, "m-mom", "mom")
        # Each lists and opens the message the provider wrote to them, with the provider named.
        for uid, mid in (("owner", "m-owner"), ("mom", "m-mom")):
            assert await app["lists"](uid, mid), uid
            opened = await app["opens"](uid, mid)
            assert opened and [m["body"] for m in opened["messages"]] == [BODY]
            assert {p["name"] for p in opened["participants"]} == {uid.title(), "Val Vet"}
            # And is told, once: the bell asks the inbox, so the two now agree.
            assert await told(db, mid) == [uid]
        await N.drain_once(db)
        await N.drain_once(db)
        assert await bell(db, "owner") == [SUBJECT] and await bell(db, "mom") == [SUBJECT]
        assert await bell(db, "vet") == []
        # What the provider's record says is now true: the owner can read it in the app.
        outcome = await db.message_recipient_outcomes.find_one({"message_id": "m-owner", "recipient_user_id": "owner"})
        assert outcome["in_app"] == "available"
    on_mongo(scenario)


def test_a_provider_message_is_listed_for_the_reader_it_names_and_hidden_from_everyone_else(on_mongo):
    async def scenario(db, app):
        await from_vet(db, "m-fence", "owner")
        assert await app["lists"]("owner", "m-fence")
        # Never by barn, horse or role: a co-owner of the same horse, another owner here, a guardian it doesn't
        # name, and an owner in another barn neither list nor open it, and none is told.
        for uid in ("coowner", "peer", "mom", "far"):
            assert not await app["lists"](uid, "m-fence"), uid
            assert await app["opens"](uid, "m-fence") is None, uid
        assert not await app["lists"]("far", "m-fence", OTHER)    # in their own barn's inbox either
        assert await told(db, "m-fence") == ["owner"]
        # A sender choosing visibility "provider" (POST /messages takes it from the client) makes no provider's
        # message: only the provider send path marks one. Such a row reads as it did before.
        from core.provider_messaging import compose_message
        groom = {**await db.users.find_one({"id": "groom"}, {"_id": 0}), "barn_id": BARN}
        await compose_message(db, groom, {"to_user_id": "owner", "subject": SUBJECT, "body": BODY, "visibility": "provider",
                                          "participant_user_ids": ["owner", "groom"]}, None, new_id=lambda: "m-marked")
        marked = await db.messages.find_one({"id": "m-marked"}, {"_id": 0})
        assert marked["visibility"] == "provider"
        assert not inbox.provider_row(marked) and not inbox.provider_sent(marked)
        assert not await app["lists"]("owner", "m-marked")
    on_mongo(scenario)


def test_staff_read_provider_messages_on_messaging_as_before(on_mongo):
    async def scenario(db, app):
        from core import barn_scope
        to_manager = await from_vet(db, "m-manager", "manager")
        to_owner = await from_vet(db, "m-to-owner", "owner")
        manager = {**await db.users.find_one({"id": "manager"}, {"_id": 0}), "barn_id": BARN}
        groom = {**await db.users.find_one({"id": "groom"}, {"_id": 0}), "barn_id": BARN}
        # Management reads the barn's whole inbox; other staff read what names them.
        assert barn_scope.message_visible_to(manager, to_manager) and barn_scope.message_visible_to(manager, to_owner)
        assert not barn_scope.message_visible_to(groom, to_manager) and not barn_scope.message_visible_to(groom, to_owner)
        assert await told(db, "m-manager") == ["manager"]
        # The staff page lists nothing for a participant it didn't before; the owner reads theirs in the inbox.
        assert not await app["lists"]("owner", "m-manager")
        assert await app["lists"]("owner", "m-to-owner")
    on_mongo(scenario)


def test_an_owners_question_to_a_visit_provider_and_the_providers_answer_both_list_for_that_owner(on_mongo, monkeypatch):
    async def scenario(db, app):
        from core import provider_service_closure as closure
        await db.provider_visits.insert_one({"id": "visit-1", "horse_ids": ["h1"], "provider_user_id": "vet",
                                             "service": "Dental float", "barn_id": BARN})

        async def decider(db_, user, visit, horse_id):
            # Who decides for the horse is core/provider_dormancy's (tested there): here, its adult owner.
            assert user["id"] == "owner" and horse_id in visit["horse_ids"]
            return await db_.horses.find_one({"id": horse_id}, {"_id": 0}), None
        monkeypatch.setattr(closure, "_decider_horse", decider)
        owner = await app["signed_in"]("owner")
        asked = await closure.ask_question(db, owner, "visit-1", "h1", "Is a recheck due in spring?")
        question = await db.messages.find_one({"id": asked["message_id"]}, {"_id": 0})
        assert question["visibility"] == "provider" and question["from_user_id"] == "owner"
        await from_vet(db, "m-answer", "owner")
        assert await app["lists"]("owner", question["id"]) and await app["lists"]("owner", "m-answer")
        assert await told(db, question["id"]) == ["vet"] and await told(db, "m-answer") == ["owner"]
        for uid in ("coowner", "peer"):
            assert not await app["lists"](uid, question["id"]) and not await app["lists"](uid, "m-answer"), uid
    on_mongo(scenario)


def test_no_reply_is_offered_on_a_provider_message(on_mongo):
    async def scenario(db, app):
        await from_vet(db, "m-read-only", "owner")
        # A message from the barn's manager to the same owner offers a reply here, so the inbox's replies are on.
        await db.messages.insert_one({"id": "m-from-manager", "barn_id": BARN, "from_user_id": "manager",
                                      "to_user_id": "owner", "subject": "Turnout", "body": "Paddock 3 from Monday.",
                                      "visibility": "staff_only", "created_at": "2026-12-01T08:00:00+00:00",
                                      "read": False, "read_by": []})
        assert (await app["opens"]("owner", "m-from-manager"))["capabilities"]["reply"] is True
        opened = await app["opens"]("owner", "m-read-only")
        assert opened and opened["capabilities"]["reply"] is False
    on_mongo(scenario)


# A blocked provider's refusal (approved 27 Dec 2026): the same code as any blocked send, naming the barn's managers.
REFUSED = {"code": "NO_ELIGIBLE_RECIPIENT",
           "message": "No one you chose can receive this message. You can still write to the barn's managers."}


@pytest.fixture
def blocks_on(monkeypatch):
    from core import contact_blocks
    monkeypatch.setattr(contact_blocks, "enabled", lambda *a, **k: True)
    return contact_blocks


async def refused(db, mid, to):
    """The provider's send to ``to``, refused with the words every refused send gets, and nothing stored for it."""
    from fastapi import HTTPException
    try:
        await from_vet(db, mid, to)
    except HTTPException as caught:
        refusal = (caught.status_code, caught.detail)
    else:
        refusal = "sent"
    assert refusal == (422, REFUSED)
    assert await db.messages.count_documents({"id": mid}) == 0


async def goes(db, mid, to):
    """The provider's send to ``to`` goes: stored, not refused. Returns the stored message."""
    from fastapi import HTTPException
    try:
        stored = await from_vet(db, mid, to)
    except HTTPException as caught:
        stored = None
        refusal = (caught.status_code, caught.detail)
    else:
        refusal = None
    assert refusal is None
    return stored


async def blocks(app, uid, mid):
    r = await app["call"](uid, "POST", "/api/contact-blocks", json={"conversation_id": mid, "message_id": mid})
    assert r.status_code == 200, r.text
    return r.json()


def test_an_owner_blocks_a_provider_from_the_providers_message(on_mongo, blocks_on):
    async def scenario(db, app):
        await from_vet(db, "m-block", "owner")
        opened = await app["opens"]("owner", "m-block")
        assert opened and opened["capabilities"].get("block") is True
        assert all("blocked" not in m["author"] for m in opened["messages"])
        made = await blocks(app, "owner", "m-block")
        # The answer says it was a provider, so the screen adds that their visit and invoice updates still come.
        assert made.get("provider") is True
        assert made["block"]["name"] == "Val Vet" and made["block"]["in_effect"] is True
        rows = await db[blocks_on.BLOCKS].find({}, {"_id": 0}).to_list(None)
        assert [(r["barn_id"], r["blocker_user_id"], r["blocked_user_id"]) for r in rows] == [(BARN, "owner", "vet")]
        again = await app["opens"]("owner", "m-block")
        assert [m["author"].get("blocked") for m in again["messages"]] == [True]
        listed = await app["call"]("owner", "GET", "/api/contact-blocks")
        assert [(b["name"], b["in_effect"]) for b in listed.json()["blocks"]] == [("Val Vet", True)]
    on_mongo(scenario)


def test_a_blocked_providers_send_to_the_owner_is_refused_and_everyone_else_still_gets_theirs(on_mongo, blocks_on):
    async def scenario(db, app):
        await from_vet(db, "m-before", "owner")
        await blocks(app, "owner", "m-before")
        await refused(db, "m-after", "owner")
        # One pair in one barn: the barn's manager, and a co-owner of the same horse, still hear from the provider.
        from core import barn_scope
        to_manager = await goes(db, "m-to-manager", "manager")
        await goes(db, "m-to-coowner", "coowner")
        # What was sent before the block still reads.
        assert (await app["opens"]("owner", "m-before"))["messages"][0]["body"] == BODY
        assert await app["lists"]("coowner", "m-to-coowner")
        # The manager reads theirs on Messaging (management reads the barn's whole inbox) and is told of it.
        manager = {**await db.users.find_one({"id": "manager"}, {"_id": 0}), "barn_id": BARN}
        assert barn_scope.message_visible_to(manager, to_manager)
        assert await told(db, "m-to-manager") == ["manager"]
    on_mongo(scenario)


def test_a_minor_owners_guardian_blocks_a_provider_and_still_reaches_everyone_else(on_mongo, blocks_on):
    """A minor owner's guardian reads the provider's messages about the horse for them: the provider is offered the
    guardian, never the minor (OFFERED). The guardian may block the provider like any owner. An outside provider's
    message never names the minor: with the minor sender rule off, the guardian guard refuses it (it reads guardian
    links in the sender's barn); with it on, only a trainer or barn management may name a minor."""
    async def scenario(db, app):
        await from_vet(db, "m-to-mom", "mom")
        made = await blocks(app, "mom", "m-to-mom")
        assert made.get("provider") is True and made["block"]["name"] == "Val Vet"
        await refused(db, "m-to-mom-2", "mom")
        for mid, to in (("m-to-owner", "owner"), ("m-to-manager", "manager")):
            await from_vet(db, mid, to)
    on_mongo(scenario)


def test_unblocking_a_provider_lets_them_write_again(on_mongo, blocks_on):
    async def scenario(db, app):
        await from_vet(db, "m-first", "owner")
        made = await blocks(app, "owner", "m-first")
        await refused(db, "m-held", "owner")
        r = await app["call"]("owner", "DELETE", f"/api/contact-blocks/{made['block']['id']}")
        assert r.status_code == 200, r.text
        listed = await app["call"]("owner", "GET", "/api/contact-blocks")
        assert listed.json()["blocks"] == [], listed.text
        await from_vet(db, "m-again", "owner")
        assert await app["lists"]("owner", "m-again")
    on_mongo(scenario)


def test_a_blocked_providers_visit_and_invoice_notices_still_reach_the_owners_bell(on_mongo, blocks_on):
    """The block's confirmation says the provider's visit and invoice updates still come. They are bell notices, not
    messages: each is written by core/in_app_notices, the one writer of a bell row (held to it by
    tests/test_in_app_notice_chokepoint.py), and no block is read on that path. Here the provider's group-visit notice
    (core/provider_visit_requests.tell_owner_side) and an invoice notice shaped as routes/service_provider_payments
    writes it both reach the owner who blocked the provider, while the provider's next message to them is refused."""
    async def scenario(db, app):
        from core import in_app_notices
        from core.provider_visit_requests import tell_owner_side
        await from_vet(db, "m-block", "owner")
        await blocks(app, "owner", "m-block")
        await refused(db, "m-held", "owner")
        visit = {"id": "pvr-1", "source": {"kind": "care_group_visit"}, "provider_user_id": "vet",
                 "provider_name": "Val Vet", "category": "dental", "horse_ids": ["h1"], "requested_by": "manager"}
        await tell_owner_side(db, visit, "rescheduled")
        await in_app_notices.insert_one(db, {
            "id": "pi-1-notice", "user_id": "owner", "event_id": "pi-1", "event_type": "provider_invoice.issued",
            "category": "billing", "title": "Invoice from Val Vet", "summary": "Val Vet sent an invoice for Comet.",
            "link": "/billing/provider-invoices/pi-1", "link_label": "View invoice", "task_id": None,
            "subject_horse_ids": ["h1"], "occurred_at": "2026-12-26T09:00:00+00:00", "read_at": None,
            "created_at": "2026-12-26T09:00:00+00:00"})
        shown = await bell(db, "owner")
        assert "Val Vet changed when the visit happens. Open the horse to see the new time." in shown, shown
        assert "Val Vet sent an invoice for Comet." in shown, shown
    on_mongo(scenario)


def test_a_provider_who_is_a_trainer_assigned_to_the_horse_cannot_be_blocked(on_mongo, blocks_on):
    async def scenario(db, app):
        # The provider is also a current trainer here, and the horse's trainer: the trainer rule protects them.
        await db.account_memberships.insert_one({
            "id": "member-vet-trainer", "user_id": "vet", "account_id": BARN, "barn_id": BARN, "account_type": "facility",
            "role": "trainer", "role_status": "active", "membership_status": "active"})
        await db.horses.update_one({"id": "h1"}, {"$set": {"trainer_id": "vet"}})
        await from_vet(db, "m-trainer", "owner")
        r = await app["call"]("owner", "POST", "/api/contact-blocks",
                              json={"conversation_id": "m-trainer", "message_id": "m-trainer"})
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == "CONTACT_BLOCK_NOT_ALLOWED"
        assert await db[blocks_on.BLOCKS].count_documents({}) == 0
        await from_vet(db, "m-trainer-2", "owner")
    on_mongo(scenario)


def test_a_listing_a_provider_shares_shows_its_card_to_the_owner_it_names_and_nothing_to_another(on_mongo, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "directory,directory_shares")

    async def scenario(db, app):
        from test_ff27_d5_directory_shares import published
        lid = await published(db, uid="vet", name="Val Vet")
        stored = await from_vet(db, "m-share", "owner", shared_listing_id=lid)
        assert stored["shared_listing_id"] == lid
        # The owner it names lists it and reads the listing's card as the directory shows it now, never its stored id.
        assert await app["lists"]("owner", "m-share")
        opened = await app["opens"]("owner", "m-share")
        assert opened, "the owner it names opens it"
        assert [m["id"] for m in opened["messages"]] == ["m-share"], opened
        message = opened["messages"][0]
        card = message.get("shared_listing") or {}
        shown = (card.get("state"), card.get("listing_id"), card.get("display_name"))
        assert shown == ("shown", lid, "Val Vet"), message
        assert "shared_listing_id" not in message
        # A co-owner of the same horse and another owner here read nothing of it: not the message, not the listing.
        for uid in ("coowner", "peer"):
            assert not await app["lists"](uid, "m-share"), uid
            assert await app["opens"](uid, "m-share") is None, uid
            listed = await app["call"](uid, "GET", "/api/messages/inbox")
            assert listed.status_code == 200 and lid not in listed.text and "m-share" not in listed.text, uid
    on_mongo(scenario)

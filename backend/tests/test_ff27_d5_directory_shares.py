"""FF-27 D5: a directory listing shared in a message (core/directory_shares), behind
PROVIDER_FEATURES=directory_shares, which also needs ``directory``.

The ruling these tests hold it to: a share is an ordinary message through ``compose_message`` that carries only
``shared_listing_id`` and the sender's own words.
1. At send, the id names a listing the directory shows now; a hidden or missing one is refused with a sentence and
   nothing is stored.
2. When read, the listing is looked up again under the directory's own rule; once it leaves the directory the card is
   one sentence.
3. Nothing about the listing is copied into the body, a notice, an email or the audit trail: the message keeps the id.
4. Repeats use the existing request ids and send receipts.
5. Old app copies: an empty field is dropped before the request-id fingerprint.
6. A minor recipient goes through the guardian gates; a blocked sender is refused; no code or credit anywhere.

Real MongoDB and the real message routes. Listings are published through the directory's own draft, submit and
decide steps, so only states the app can reach are read.
"""
import pytest

from test_message_corrections import ABOUT_TEEN, BARN, on_mongo  # noqa: F401

ON = "directory,directory_shares"
COMMS = "message_corrections,minor_sender_policy,owner_conversations"
NAME = "Bluegrass Equine Vet"
PRIVATE_PHONE = "555-0100"


@pytest.fixture
def on(on_mongo, monkeypatch):  # noqa: F811
    monkeypatch.setenv("PROVIDER_FEATURES", ON)
    monkeypatch.setenv("COMMS_FEATURES", COMMS)
    return on_mongo


async def adults(db, *uids):
    await db.users.update_many({"id": {"$in": list(uids or ["owner-1", "owner-2", "trainer-1", "mgr", "aunt-1"])}},
                               {"$set": {"minor_status": "adult", "birthdate": "1980-01-01"}})


async def published(db, uid="vet-1", name=NAME):
    """The provider's listing, published the way the directory publishes one: their draft, their submit, a reviewer's
    decision. Its phone is kept private."""
    from core import provider_directory as pd
    provider = await db.users.find_one({"id": uid}, {"_id": 0})
    fields = {"display_name": {"value": name, "public": True}, "services": {"value": ["Lameness exams"], "public": True},
              "phone": {"value": PRIVATE_PHONE, "public": False}}
    draft = await pd.save_draft(db, provider, fields)
    await pd.submit(db, provider)
    await pd.decide(db, {"id": "reviewer-1"}, draft["id"], decision="publish", reason="Meets the listing rules")
    return (await db.provider_listings.find_one({"provider_user_id": uid}, {"_id": 0}))["id"]


def shown(listing_id, name=NAME):
    return {"state": "shown", "listing_id": listing_id, "category": "vet", "display_name": name,
            "services": ["Lameness exams"]}


HIDDEN = {"state": "hidden", "message": "This listing is no longer in the directory."}


async def send(api, **doc):
    return await api.post("/api/messages", json={"subject": "A vet for Halo", "body": "This is who we use.", **doc})


async def stored(db):
    return await db.messages.find({}, {"_id": 0}).sort("created_at", 1).to_list(50)


async def staff_row(api, mid):
    response = await api.get("/api/messages")
    assert response.status_code == 200, response.text
    return next(row for row in response.json() if row["id"] == mid)


async def read_as(api, path, **params):
    response = await api.get(path, params=params)
    assert response.status_code == 200, (path, response.text)
    return response.json()


# --- sending and reading ---------------------------------------------------------------------------------------------

def test_staff_share_a_listing_and_each_reader_sees_it_as_the_directory_shows_it_now(on):
    async def scenario(db, as_, seed, audits):
        await adults(db)
        lid = await published(db)
        api = as_("trainer-1")
        sent = await send(api, request_id="share-0001", to_user_id="owner-1", participant_user_ids=["owner-1"],
                          visibility="owner_visible", shared_listing_id=lid)
        assert sent.status_code == 200, sent.text
        assert "shared_listing_id" not in sent.json()
        [row] = await stored(db)
        assert row["shared_listing_id"] == lid
        assert (row["subject"], row["body"]) == ("A vet for Halo", "This is who we use.")   # the sender's words only
        mid = row["id"]
        # The staff list, the staff conversation, and the owner's own inbox: the card, never the stored id.
        listed = await staff_row(as_("trainer-1"), mid)
        assert listed["shared_listing"] == shown(lid) and "shared_listing_id" not in listed
        thread = await read_as(as_("trainer-1"), f"/api/messages/{mid}/conversation")
        assert [m.get("shared_listing") for m in thread["messages"]] == [shown(lid)]
        owner = await read_as(as_("owner-1"), "/api/messages/conversation", conversation_id=mid)
        assert owner["messages"][0]["shared_listing"] == shown(lid) and "shared_listing_id" not in owner["messages"][0]
        ordinary = await read_as(as_("trainer-1"), "/api/messages/staff-conversation", conversation_id=mid)
        assert ordinary["messages"][0]["shared_listing"] == shown(lid)
        assert PRIVATE_PHONE not in str([listed, thread, owner, ordinary])   # only what the directory shows
        # The same send again is answered from what is stored, even once the listing has left the directory.
        from core import provider_directory as pd
        await pd.withdraw(db, await db.users.find_one({"id": "vet-1"}, {"_id": 0}))
        again = await send(api, request_id="share-0001", to_user_id="owner-1", participant_user_ids=["owner-1"],
                           visibility="owner_visible", shared_listing_id=lid)
        assert again.status_code == 200 and again.json()["id"] == mid, again.text
        assert len(await stored(db)) == 1
        # Read after it left: one sentence, wherever it is read.
        assert (await staff_row(as_("trainer-1"), mid))["shared_listing"] == HIDDEN
        thread = await read_as(as_("trainer-1"), f"/api/messages/{mid}/conversation")
        assert thread["messages"][0]["shared_listing"] == HIDDEN
        owner = await read_as(as_("owner-1"), "/api/messages/conversation", conversation_id=mid)
        assert owner["messages"][0]["shared_listing"] == HIDDEN
        ordinary = await read_as(as_("trainer-1"), "/api/messages/staff-conversation", conversation_id=mid)
        assert ordinary["messages"][0]["shared_listing"] == HIDDEN
        assert NAME not in str([thread, owner, ordinary])
    on(scenario)


def test_a_provider_reads_a_listing_shared_with_them_as_shown_now(on):
    async def scenario(db, as_, seed, audits):
        await adults(db)
        lid = await published(db)
        sent = await send(as_("mgr"), to_user_id="vet-1", shared_listing_id=lid)
        assert sent.status_code == 200, sent.text
        from core.provider_messaging import list_provider_messages
        vet = await db.users.find_one({"id": "vet-1"}, {"_id": 0})
        [item] = await list_provider_messages(db, vet)
        assert item["shared_listing"] == shown(lid) and "shared_listing_id" not in item
        from core import provider_directory as pd
        await pd.withdraw(db, vet)
        [item] = await list_provider_messages(db, vet)
        assert item["shared_listing"] == HIDDEN
    on(scenario)


def test_a_listing_the_directory_does_not_show_is_refused_and_nothing_is_stored(on):
    async def scenario(db, as_, seed, audits):
        await adults(db)
        lid = await published(db)
        api = as_("trainer-1")
        refusal = {"detail": "That listing isn't in the directory now, so it can't be shared."}
        # Not an id a listing can have: refused before any send command is made.
        for bad in ("pls_x", "plv_" + "0" * 24, "<b>", ["pls_" + "0" * 24]):
            r = await send(api, request_id="share-bad-1", to_user_id="owner-1", shared_listing_id=bad)
            assert r.status_code == 422, (bad, r.text)
        assert await db.message_send_commands.count_documents({}) == 0
        # A listing id the directory has never shown.
        r = await send(api, request_id="share-0002", to_user_id="owner-1", shared_listing_id="pls_" + "0" * 24)
        assert (r.status_code, r.json()) == (422, refusal), r.text
        # A provider no longer current: the directory stops showing their listing at once.
        await db.users.update_one({"id": "vet-1"}, {"$set": {"account_status": "suspended"}})
        r = await send(api, request_id="share-0003", to_user_id="owner-1", shared_listing_id=lid)
        assert (r.status_code, r.json()) == (422, refusal), r.text
        await db.users.update_one({"id": "vet-1"}, {"$unset": {"account_status": ""}})
        # Withdrawn from the directory by its provider.
        from core import provider_directory as pd
        await pd.withdraw(db, await db.users.find_one({"id": "vet-1"}, {"_id": 0}))
        r = await send(api, request_id="share-0004", to_user_id="owner-1", shared_listing_id=lid)
        assert (r.status_code, r.json()) == (422, refusal), r.text
        assert await stored(db) == []
        # Each refused send command is marked so (its receipt says it wasn't sent); a new one without the listing goes.
        commands = await db.message_send_commands.find({}, {"_id": 0, "state": 1}).to_list(10)
        assert [c["state"] for c in commands] == ["rejected"] * 3
        r = await send(api, request_id="share-0005", to_user_id="owner-1")
        assert r.status_code == 200, r.text
        assert "shared_listing_id" not in (await stored(db))[0]
    on(scenario)


# --- the switch and old app copies -----------------------------------------------------------------------------------

def test_with_the_switch_off_a_share_is_refused_and_a_stored_one_reads_the_sentence(on, monkeypatch):
    async def scenario(db, as_, seed, audits):
        await adults(db)
        lid = await published(db)
        api = as_("trainer-1")
        sent = await send(api, to_user_id="owner-1", shared_listing_id=lid)
        assert sent.status_code == 200, sent.text
        mid = sent.json()["id"]
        from core import directory_shares
        assert await directory_shares.may_share(db, await db.users.find_one({"id": "trainer-1"}, {"_id": 0}))
        for switches in ("directory", "directory_shares", ""):   # sharing off, or the directory itself off
            monkeypatch.setenv("PROVIDER_FEATURES", switches)
            r = await send(api, request_id="share-off-1", to_user_id="owner-1", shared_listing_id=lid)
            assert (r.status_code, r.json()) == (422, {"detail": "Sharing a directory listing isn't available."}), switches
            assert await db.message_send_commands.count_documents({}) == 0
            assert (await staff_row(api, mid))["shared_listing"] == HIDDEN, switches
            assert not await directory_shares.may_share(db, await db.users.find_one({"id": "trainer-1"}, {"_id": 0}))
        assert len(await stored(db)) == 1
    on(scenario)


def test_an_empty_field_changes_nothing_an_older_app_sends(on):
    async def scenario(db, as_, seed, audits):
        await adults(db)
        api = as_("trainer-1")
        for rid, extra in (("old-app-0001", {}), ("new-app-0001", {"shared_listing_id": None}),
                           ("new-app-0002", {"shared_listing_id": "  "})):
            r = await send(api, request_id=rid, to_user_id="owner-1", **extra)
            assert r.status_code == 200, (rid, r.text)
        assert all("shared_listing_id" not in row for row in await stored(db))
        # The request-id fingerprint is the same as an older app's send, so a retry spanning a deploy still matches.
        prints = {c["fingerprint"] for c in await db.message_send_commands.find({}, {"_id": 0}).to_list(10)}
        assert len(prints) == 1
        owner = as_("owner-1")
        start = {"horse_id": "h-1", "selected_recipient_ids": ["trainer-1"], "subject": "Saturday", "body": "Can Halo's lesson move?"}
        for rid, extra in (("own-old-0001", {}), ("own-new-0001", {"shared_listing_id": None})):
            version = (await read_as(owner, "/api/messages/owner-conversations/recipients", horse_id="h-1"))["context_version"]
            r = await owner.post("/api/messages/owner-conversations",
                                 json={"request_id": rid, "recipient_context_version": version, **start, **extra})
            assert r.status_code == 200, (rid, r.text)
        commands = await db.message_send_commands.find({"actor_id": "owner-1"}, {"_id": 0}).to_list(10)
        assert len({c["fingerprint"] for c in commands}) == 1 and len(commands) == 2
    on(scenario)


# --- an adult owner ----------------------------------------------------------------------------------------------------

def test_an_adult_owner_shares_from_their_new_conversation_box(on):
    async def scenario(db, as_, seed, audits):
        await adults(db)
        lid = await published(db)
        owner = as_("owner-1")
        version = (await read_as(owner, "/api/messages/owner-conversations/recipients", horse_id="h-1"))["context_version"]
        r = await owner.post("/api/messages/owner-conversations", json={
            "request_id": "own-share-0001", "horse_id": "h-1", "selected_recipient_ids": ["trainer-1"],
            "recipient_context_version": version, "subject": "Saturday", "body": "Could we try this vet?",
            "shared_listing_id": lid})
        assert r.status_code == 200, r.text
        assert "shared_listing_id" not in r.json()
        [row] = await stored(db)
        assert row["shared_listing_id"] == lid and row["body"] == "Could we try this vet?"
        assert (await staff_row(as_("trainer-1"), row["id"]))["shared_listing"] == shown(lid)
        mine = await read_as(owner, "/api/messages/conversation", conversation_id=row["id"])
        assert mine["messages"][0]["shared_listing"] == shown(lid)
        # Who is offered Share: barn staff and an adult owner; a rider, a guardian, a provider and a minor owner are not.
        from core import directory_shares
        everyone = ("mgr", "groom-1", "owner-1", "teen-1", "aunt-1", "vet-1", "owner-2")
        people = {uid: await db.users.find_one({"id": uid}, {"_id": 0}) for uid in everyone}
        await db.users.update_one({"id": "owner-2"}, {"$set": {"minor_status": "minor_13_to_17", "birthdate": "2011-05-01"}})
        people["owner-2"] = await db.users.find_one({"id": "owner-2"}, {"_id": 0})
        offered = {uid for uid, person in people.items() if await directory_shares.may_share(db, person)}
        assert offered == {"mgr", "groom-1", "owner-1"}
    on(scenario)


# --- the gates any message passes --------------------------------------------------------------------------------------

def test_a_share_to_a_minor_goes_through_the_guardian_gates(on):
    async def scenario(db, as_, seed, audits):
        await adults(db)
        lid = await published(db)
        api = as_("trainer-1")
        sent = await send(api, shared_listing_id=lid, **ABOUT_TEEN)
        assert sent.status_code == 200, sent.text
        row = (await stored(db))[-1]
        assert row["shared_listing_id"] == lid and "aunt-1" in row["guardian_user_ids"]
        # With the teen's only guardian link revoked, the same share is blocked as any message would be.
        await db.guardian_links.update_one({"id": "gl-1"}, {"$set": {"status": "revoked"}})
        blocked = await send(api, shared_listing_id=lid, **ABOUT_TEEN)
        assert blocked.status_code == 403 and blocked.json()["detail"]["code"] == "COMMUNICATION_BLOCKED", blocked.text
        assert len(await stored(db)) == 1
        assert any(a["action"] == "minor_communication.blocked" for a in audits)
    on(scenario)


def test_a_sender_the_recipient_has_blocked_is_refused(on, monkeypatch):
    async def scenario(db, as_, seed, audits):
        await adults(db)
        lid = await published(db)
        monkeypatch.setenv("COMMS_FEATURES", f"{COMMS},contact_blocks")
        from core import contact_blocks
        from core.provider_messaging import NO_ELIGIBLE_RECIPIENT
        await contact_blocks.ensure_indexes(db)   # as the app's startup makes them
        await contact_blocks.record_block(db, barn_id=BARN, blocker_user_id="owner-1", blocked_user_id="trainer-1")
        r = await send(as_("trainer-1"), request_id="share-0006", to_user_id="owner-1", shared_listing_id=lid)
        assert (r.status_code, r.json()["detail"]) == (422, dict(NO_ELIGIBLE_RECIPIENT)), r.text
        assert await stored(db) == []
    on(scenario)


# --- nothing copied, no code or credit ---------------------------------------------------------------------------------

def test_nothing_about_the_listing_is_copied_and_no_code_or_credit_is_made(on):
    async def scenario(db, as_, seed, audits):
        await adults(db)
        lid = await published(db)
        before = set(await db.list_collection_names())
        sent = await send(as_("trainer-1"), request_id="share-0007", to_user_id="owner-1",
                          participant_user_ids=["owner-1"], visibility="owner_visible", shared_listing_id=lid)
        assert sent.status_code == 200, sent.text
        listing_collections = {"provider_listings", "provider_listing_versions", "users"}
        for name in sorted(await db.list_collection_names()):
            if name in listing_collections:
                continue
            text = str(await db[name].find({}, {"_id": 0}).to_list(500))
            assert NAME not in text and PRIVATE_PHONE not in text, name
            if name != "messages":
                assert lid not in text, name   # the message keeps the id; nothing else does
        assert lid not in str(audits) and NAME not in str(audits)
        # The owner's bell notice was made (its event and its delivery are among the collections read above).
        assert await db.task_events.count_documents({"payload_snapshot.message_id": sent.json()["id"]}) == 1
        made = set(await db.list_collection_names()) - before
        assert not {name for name in made if "referral" in name or "credit" in name}, made
        from pathlib import Path
        source = (Path(__file__).resolve().parents[1] / "core" / "directory_shares.py").read_text(encoding="utf-8")
        code = source.split('"""', 2)[2].lower()   # the module's code, past its docstring
        assert not any(word in code for word in ("referral", "credit", "reward", "promo")), "no code or credit"
    on(scenario)

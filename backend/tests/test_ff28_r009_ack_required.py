"""FF-28-R009 PR 2 (#1701 item 11), switched behind COMMS_FEATURES=message_ack_required: staff ask the people a message
names to acknowledge it; participants can acknowledge it; outcomes count who was asked against who has.

With the switch on:
* barn staff writing to named people may set ``acknowledgment_required``. A barn-wide or role-addressed send can't (no
  recipient record to count against), nor can anyone who isn't barn staff, in words;
* ``GET /messages/recipients`` says so (``can_require_acknowledgment``), and the staff list shows the flag;
* a participant's inbox offers Acknowledge on such a message (today only on a corrected one), through the existing
  ``POST /messages/{id}/read`` and its version check; acknowledging never strands a reply in progress;
* the outcomes count, of the people who can read it in the app, who has acknowledged and who hasn't.

With it off nothing changes: the field is refused if sent, nothing is offered, and a row stored with the flag shows
and counts nothing extra. When the box isn't ticked the field is never stored or fingerprinted.
"""
import json
import os
from pathlib import Path

import pytest

from test_message_corrections import compose, on_mongo  # noqa: F401

# The screens' test data is saved from these real routes, so a route that changes shape fails here and the Jest tests
# move with it. To regenerate after a deliberate change:
#   UPDATE_ACK_REQUIRED_FIXTURE=1 python -m pytest backend/tests/test_ff28_r009_ack_required.py
FIXTURE = Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "__fixtures__" / "ack_required_routes.json"

SWITCH = "message_ack_required"
BASE = "message_corrections,minor_sender_policy"
ON = f"{BASE},{SWITCH}"


@pytest.fixture
def on(on_mongo, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", ON)
    return on_mongo


@pytest.fixture
def off(on_mongo, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", BASE)
    return on_mongo


async def adults(db, *uids):
    await db.users.update_many({"id": {"$in": list(uids or ["owner-1", "owner-2", "trainer-1", "mgr"])}},
                               {"$set": {"minor_status": "adult", "birthdate": "1980-01-01"}})


async def send(api, **doc):
    return await api.post("/api/messages", json={"subject": "Farrier Friday", "body": "Please read before Friday.", **doc})


async def recipients(api, horse="h-1"):
    response = await api.get("/api/messages/recipients", params={"horse_id": horse})
    assert response.status_code == 200, response.text
    return response.json()


async def to_horse_people(api, *people, **doc):
    version = (await recipients(api))["context_version"]
    return await send(api, horse_id="h-1", selected_recipient_ids=list(people), recipient_context_version=version, **doc)


async def stored(db):
    return await db.messages.find({}, {"_id": 0}).sort("created_at", 1).to_list(50)


async def outcomes(api, mid):
    response = await api.get(f"/api/messages/{mid}/outcomes")
    assert response.status_code == 200, response.text
    return response.json()


async def conversation(api, mid):
    response = await api.get("/api/messages/conversation", params={"conversation_id": mid})
    assert response.status_code == 200, response.text
    return response.json()


async def staff_row(api, mid):
    response = await api.get("/api/messages")
    assert response.status_code == 200, response.text
    return next(row for row in response.json() if row["id"] == mid)


# --- with the switch on ---------------------------------------------------------------------------------------------

def test_staff_ask_named_people_to_acknowledge_and_the_message_says_so(on):
    async def scenario(db, as_, seed, audits):
        await adults(db)
        for path, sender in (("named", "trainer-1"), ("horse", "mgr")):
            api = as_(sender)
            sent = (await send(api, to_user_id="owner-1", acknowledgment_required=True) if path == "named"
                    else await to_horse_people(api, "owner-1", acknowledgment_required=True))
            assert sent.status_code == 200, (path, sent.text)
            row = (await stored(db))[-1]
            assert row["acknowledgment_required"] is True, path
            assert (await staff_row(api, row["id"]))["acknowledgment_required"] is True, path
    on(scenario)


def test_the_composer_is_told_it_may_ask_and_only_barn_staff_are(on):
    async def scenario(db, as_, seed, audits):
        await adults(db)
        for staff in ("mgr", "trainer-1"):
            assert (await recipients(as_(staff)))["can_require_acknowledgment"] is True, staff
        # Nobody else reaches the staff composer's recipients at all.
        assert (await as_("owner-1").get("/api/messages/recipients", params={"horse_id": "h-1"})).status_code == 403
    on(scenario)


@pytest.mark.parametrize("doc", [{}, {"to_role": "horse_owner"}, {"to_role": "horse_owner", "to_user_id": "owner-1"}],
                         ids=["barn-wide", "role", "role-and-addressee"])
def test_a_send_to_no_named_person_cannot_ask(on, doc):
    async def scenario(db, as_, seed, audits):
        await adults(db)
        refused = await send(as_("mgr"), acknowledgment_required=True, **doc)
        assert refused.status_code == 422, refused.text
        assert "Choose the people" in refused.json()["detail"]
        assert await stored(db) == []
    on(scenario)


def test_someone_who_is_not_barn_staff_cannot_ask(on):
    async def scenario(db, as_, seed, audits):
        await adults(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        refused = await send(as_("owner-1"), to_user_id="trainer-1", acknowledgment_required=True)
        assert refused.status_code == 403, refused.text
        assert "staff" in refused.json()["detail"]
        assert [row["id"] for row in await stored(db)] == [mid]
    on(scenario)


def test_a_participant_is_offered_acknowledge_on_a_message_that_asks_and_it_counts(on):
    async def scenario(db, as_, seed, audits):
        await adults(db)
        sent = await send(as_("trainer-1"), to_user_id="owner-1", participant_user_ids=["owner-1"],
                          acknowledgment_required=True)
        assert sent.status_code == 200, sent.text
        mid = sent.json()["id"]
        before = await conversation(as_("owner-1"), mid)
        assert before["capabilities"]["acknowledge"] is True
        assert before["messages"][0]["acknowledgment"] == {"requested": True, "acknowledged": False}
        counted = await outcomes(as_("trainer-1"), mid)
        assert counted["acknowledgment"] == {"requested": 1, "acknowledged": 0, "outstanding": 1}
        assert [r["acknowledgment"] for r in counted["recipients"]] == ["outstanding"]
        done = await as_("owner-1").post(f"/api/messages/{mid}/read", json={"expected_version": 1})
        assert done.status_code == 200, done.text
        after = await conversation(as_("owner-1"), mid)
        assert after["messages"][0]["acknowledgment"] == {"requested": True, "acknowledged": True}
        # Acknowledging never strands a reply in progress: what a reply is bound to doesn't move.
        assert after["context_version"] == before["context_version"]
        counted = await outcomes(as_("trainer-1"), mid)
        assert counted["acknowledgment"] == {"requested": 1, "acknowledged": 1, "outstanding": 0}
        assert [r["acknowledgment"] for r in counted["recipients"]] == ["acknowledged"]
    on(scenario)


def test_an_ordinary_message_is_not_offered_acknowledge_and_counts_nothing_asked(on):
    async def scenario(db, as_, seed, audits):
        await adults(db)
        sent = await send(as_("trainer-1"), to_user_id="owner-1", participant_user_ids=["owner-1"])
        assert sent.status_code == 200, sent.text
        mid = sent.json()["id"]
        assert "acknowledgment_required" not in (await stored(db))[0]
        # Its outcome records are as they were before this switch.
        records = await db.message_recipient_outcomes.find({"message_id": mid}, {"_id": 0}).to_list(None)
        assert records and all("acknowledge_offered" not in record for record in records)
        seen = await conversation(as_("owner-1"), mid)
        assert seen["capabilities"]["acknowledge"] is False
        assert "acknowledgment" not in seen["messages"][0]
        counted = await outcomes(as_("trainer-1"), mid)
        assert "acknowledgment" not in counted
        assert all("acknowledgment" not in r for r in counted["recipients"])
        assert "acknowledgment_required" not in await staff_row(as_("trainer-1"), mid)
    on(scenario)


def test_the_sender_is_never_offered_acknowledge_on_their_own_message(on):
    async def scenario(db, as_, seed, audits):
        await adults(db)
        sent = await send(as_("trainer-1"), to_user_id="owner-1", participant_user_ids=["owner-1"],
                          acknowledgment_required=True)
        mid = sent.json()["id"]
        refused = await as_("trainer-1").post(f"/api/messages/{mid}/read", json={"expected_version": 1})
        assert refused.status_code == 409, refused.text
    on(scenario)


def test_only_people_who_can_read_it_in_the_app_are_counted_as_asked(on):
    async def scenario(db, as_, seed, audits):
        await adults(db)
        # owner-2 is a barn member here as a farrier without provider messaging: they can't read it in the app.
        await provider(db, "owner-2", premium=False)
        sent = await send(as_("trainer-1"), to_user_id="owner-1", participant_user_ids=["owner-1", "owner-2"],
                          acknowledgment_required=True)
        assert sent.status_code == 200, sent.text
        mid = sent.json()["id"]
        counted = await outcomes(as_("trainer-1"), mid)
        assert sorted((r["name"], r["in_app"]) for r in counted["recipients"]) == [("Owner-1", "available"),
                                                                                    ("Owner-2", "not_available")]
        assert counted["acknowledgment"] == {"requested": 1, "acknowledged": 0, "outstanding": 1}
        states = sorted(r["acknowledgment"] for r in counted["recipients"])
        assert states == ["not_counted", "outstanding"]
        # Someone outside the count who acknowledges anyway doesn't move it: who was asked is fixed by who can read it.
        await db.messages.update_one({"id": mid}, {"$push": {"read_by": {"user_id": "owner-2", "name": "Owner-2",
                                                                          "at": "2026-12-12T09:00:00+00:00"}}})
        counted = await outcomes(as_("trainer-1"), mid)
        assert counted["acknowledgment"] == {"requested": 1, "acknowledged": 0, "outstanding": 1}
    on(scenario)


# --- with the switch off --------------------------------------------------------------------------------------------

def test_switched_off_the_field_is_refused_and_nothing_is_offered(off):
    async def scenario(db, as_, seed, audits):
        await adults(db)
        refused = await send(as_("trainer-1"), to_user_id="owner-1", acknowledgment_required=True)
        assert refused.status_code == 422, refused.text
        assert await stored(db) == []
        assert "can_require_acknowledgment" not in await recipients(as_("mgr"))
        sent = await send(as_("trainer-1"), to_user_id="owner-1", participant_user_ids=["owner-1"])
        assert sent.status_code == 200, sent.text
        assert (await conversation(as_("owner-1"), sent.json()["id"]))["capabilities"]["acknowledge"] is False
    off(scenario)


def test_switched_off_a_row_stored_asking_shows_and_counts_nothing_extra(on, monkeypatch):
    async def scenario(db, as_, seed, audits):
        await adults(db)
        sent = await send(as_("trainer-1"), to_user_id="owner-1", participant_user_ids=["owner-1"],
                          acknowledgment_required=True)
        mid = sent.json()["id"]
        monkeypatch.setenv("COMMS_FEATURES", BASE)
        seen = await conversation(as_("owner-1"), mid)
        assert seen["capabilities"]["acknowledge"] is False
        assert "acknowledgment" not in seen["messages"][0]
        counted = await outcomes(as_("trainer-1"), mid)
        assert "acknowledgment" not in counted and all("acknowledgment" not in r for r in counted["recipients"])
        assert "acknowledgment_required" not in await staff_row(as_("trainer-1"), mid)
    on(scenario)


@pytest.mark.parametrize("value", [False, None])
def test_an_unticked_box_adds_nothing_to_the_message_or_its_fingerprint(on, value):
    """The same request id sent again without the field is the same request (one message, no "different input"), so
    an unticked box leaves every receipt's fingerprint as it was before this switch."""
    async def scenario(db, as_, seed, audits):
        await adults(db)
        api = as_("trainer-1")
        first = await send(api, to_user_id="owner-1", request_id="ack-unticked-1", acknowledgment_required=value)
        assert first.status_code == 200, first.text
        again = await send(api, to_user_id="owner-1", request_id="ack-unticked-1")
        assert again.status_code == 200, again.text
        assert again.json()["id"] == first.json()["id"]
        rows = await stored(db)
        assert len(rows) == 1 and "acknowledgment_required" not in rows[0]
        # Ticked, it is different input for the same request id.
        ticked = await send(api, to_user_id="owner-1", request_id="ack-unticked-1", acknowledgment_required=True)
        assert ticked.status_code == 409, ticked.text
    on(scenario)


def _shape(value):
    if isinstance(value, dict):
        return {key: _shape(item) for key, item in sorted(value.items())}
    if isinstance(value, list):
        return [_shape(value[0])] if value else []
    return type(value).__name__ if value is not None else "null"


def test_the_screens_fixture_is_what_the_routes_return(on):
    captured = {}

    async def scenario(db, as_, seed, audits):
        await adults(db)
        captured["recipients"] = await recipients(as_("trainer-1"))
        sent = await send(as_("trainer-1"), to_user_id="owner-1", participant_user_ids=["owner-1", "owner-2"],
                          acknowledgment_required=True)
        mid = sent.json()["id"]
        captured["staff_row"] = await staff_row(as_("trainer-1"), mid)
        captured["conversation_asked"] = await conversation(as_("owner-1"), mid)
        captured["outcomes_outstanding"] = await outcomes(as_("trainer-1"), mid)
        assert (await as_("owner-1").post(f"/api/messages/{mid}/read", json={"expected_version": 1})).status_code == 200
        captured["conversation_acknowledged"] = await conversation(as_("owner-1"), mid)
        captured["outcomes_partly"] = await outcomes(as_("trainer-1"), mid)
    on(scenario)
    if os.environ.get("UPDATE_ACK_REQUIRED_FIXTURE"):
        FIXTURE.write_text(json.dumps(captured, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    recorded = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert set(recorded) == set(captured)
    for name, response in captured.items():
        assert _shape(response) == _shape(recorded[name]), name
        # The values the screens act on too, not only their types: a renamed state fails here (the lead, #1701 comment
        # 7667143793).
        assert _states(name, response) == _states(name, recorded[name]), name


def _states(name, view):
    if name.startswith("outcomes"):
        return {"acknowledgment": view["acknowledgment"], "counts": view["counts"], "scope": view["scope"],
                "recipients": sorted((r["name"], r["acknowledgment"], r["in_app"], r["notice"]) for r in view["recipients"])}
    if name.startswith("conversation"):
        return {"acknowledgment": view["messages"][0].get("acknowledgment"), "capabilities": view["capabilities"]}
    if name == "staff_row":
        return {"acknowledgment_required": view.get("acknowledgment_required")}
    return {"can_require_acknowledgment": view.get("can_require_acknowledgment")}


def test_a_send_that_names_nobody_as_its_addressee_cannot_ask(on):
    """Participants alone, with no addressee, is stored as a notice every member reads: there is nobody to count."""
    async def scenario(db, as_, seed, audits):
        await adults(db)
        refused = await send(as_("mgr"), participant_user_ids=["owner-1"], acknowledgment_required=True)
        assert refused.status_code == 422, refused.text
        assert await stored(db) == []
        self_only = await send(as_("mgr"), to_user_id="mgr", acknowledgment_required=True)
        assert self_only.status_code == 422, self_only.text
    on(scenario)


def test_a_minor_held_from_it_is_not_counted_and_their_guardian_is_asked(on):
    async def scenario(db, as_, seed, audits):
        await adults(db, "owner-1", "trainer-1", "mgr", "mom-1")
        sent = await send(as_("trainer-1"), to_user_id="kid-1", participant_user_ids=["kid-1", "mom-1"],
                          guardian_user_ids=["mom-1"], student_profile_id="sp-kid", visibility="owner_visible",
                          acknowledgment_required=True)
        assert sent.status_code == 200, sent.text
        mid = sent.json()["id"]
        counted = await outcomes(as_("trainer-1"), mid)
        assert sorted((r["name"], r["in_app"], r["acknowledgment"]) for r in counted["recipients"]) == [
            ("Kid-1", "guardian_instead", "not_counted"), ("Mom-1", "available", "outstanding")]
        assert counted["acknowledgment"] == {"requested": 1, "acknowledged": 0, "outstanding": 1}
        guardian = await conversation(as_("mom-1"), mid)
        assert guardian["capabilities"]["acknowledge"] is True
        assert guardian["messages"][0]["acknowledgment"] == {"requested": True, "acknowledged": False}
    on(scenario)


def test_a_corrected_message_that_asks_counts_the_current_wording(on):
    async def scenario(db, as_, seed, audits):
        await adults(db)
        from test_message_corrections import correct
        sent = await send(as_("trainer-1"), to_user_id="owner-1", participant_user_ids=["owner-1"],
                          acknowledgment_required=True)
        mid = sent.json()["id"]
        assert (await as_("owner-1").post(f"/api/messages/{mid}/read", json={"expected_version": 1})).status_code == 200
        assert (await outcomes(as_("trainer-1"), mid))["acknowledgment"]["acknowledged"] == 1
        assert (await correct(as_("trainer-1"), mid, body="Farrier moves to Saturday.")).status_code == 200
        # The earlier acknowledgment was of the earlier wording: outstanding again, and the correction is what's offered.
        assert (await outcomes(as_("trainer-1"), mid))["acknowledgment"] == {"requested": 1, "acknowledged": 0,
                                                                             "outstanding": 1}
        seen = await conversation(as_("owner-1"), mid)
        assert seen["capabilities"]["acknowledge"] is True and seen["messages"][0]["correction"]["acknowledged"] is False
    on(scenario)


def test_switched_off_no_response_carries_the_flag(on, monkeypatch):
    """Every message response is projected without it; the staff list and the staff conversation add it back only while
    the switch is on."""
    async def scenario(db, as_, seed, audits):
        await adults(db)
        from test_message_corrections import correct
        sent = await send(as_("trainer-1"), to_user_id="owner-1", participant_user_ids=["owner-1"],
                          acknowledgment_required=True, request_id="ack-off-0001")
        mid = sent.json()["id"]
        staff = await as_("trainer-1").get(f"/api/messages/{mid}/conversation")
        assert staff.status_code == 200 and staff.json()["messages"][0]["acknowledgment_required"] is True
        # A receipt replay returns the message projected like every other response, switch on or off.
        replay = await send(as_("trainer-1"), to_user_id="owner-1", participant_user_ids=["owner-1"],
                            acknowledgment_required=True, request_id="ack-off-0001")
        assert replay.status_code == 200 and replay.json()["id"] == mid, replay.text
        assert "acknowledgment_required" not in replay.json()
        monkeypatch.setenv("COMMS_FEATURES", BASE)
        staff = await as_("trainer-1").get(f"/api/messages/{mid}/conversation")
        assert staff.status_code == 200 and "acknowledgment_required" not in staff.json()["messages"][0]
        read = await as_("owner-1").post(f"/api/messages/{mid}/read", json={"expected_version": 1})
        assert read.status_code == 200 and "acknowledgment_required" not in read.json()
        corrected = await correct(as_("trainer-1"), mid, body="Farrier moves to Saturday.")
        assert corrected.status_code == 200 and "acknowledgment_required" not in corrected.json()
        # Switched off, a replay can't reach it: ticked, it is refused before the receipt is read; unticked, it is
        # different input for that request id.
        replay = await send(as_("trainer-1"), to_user_id="owner-1", participant_user_ids=["owner-1"],
                            acknowledgment_required=True, request_id="ack-off-0001")
        assert replay.status_code == 422 and "acknowledgment_required" not in replay.text, replay.text
        bare = await send(as_("trainer-1"), to_user_id="owner-1", participant_user_ids=["owner-1"],
                          request_id="ack-off-0001")
        assert bare.status_code == 409 and "acknowledgment_required" not in bare.text, bare.text
    on(scenario)


def test_a_private_draft_keeps_the_tick():
    """The staff composer's private draft registers the box (core/recovery_communications), so a recovered draft keeps
    it; the send still decides whether it may ask."""
    from core import input_recovery
    form = {"subject": "Farrier Friday", "body": "Please read before Friday.", "visibility": "staff_only"}
    input_recovery.validate_payload("message_composer", {"form": {**form, "acknowledgment_required": True}})
    input_recovery.validate_payload("message_composer", {"form": {**form, "acknowledgment_required": False}})


PREMIUM = {"subscription_plan_code": "service_provider_premium", "subscription_status": "active"}


async def counted(api, mid):
    view = await outcomes(api, mid)
    return view["acknowledgment"], {r["name"]: (r["in_app"], r["acknowledgment"]) for r in view["recipients"]}


async def provider(db, uid, role="farrier", premium=True):
    """A barn member whose role here is a provider's. On Premium they read messages in their provider session."""
    await db.users.update_one({"id": uid}, {"$set": {"role": role, **(PREMIUM if premium else {})}})
    await db.account_memberships.update_many({"user_id": uid}, {"$set": {"role": role}})


def test_a_provider_is_not_counted_however_the_message_reaches_them(on):
    """A provider reads messages in their own session, which offers no Acknowledge, so they are never counted as asked,
    though they can read it: named, chosen as a horse's co-owner, a guardian the minor rules copy in, or a minor owner's
    required guardian. Who is counted is decided as it is sent, so no send is refused for it."""
    async def scenario(db, as_, seed, audits):
        await adults(db, "owner-1", "trainer-1", "mgr", "vet-1", "aunt-1", "dad-1")
        await provider(db, "vet-1", "veterinarian")
        api = as_("trainer-1")
        sent = await send(api, to_user_id="vet-1", acknowledgment_required=True)
        assert sent.status_code == 200, sent.text
        assert await counted(api, sent.json()["id"]) == ({"requested": 0, "acknowledged": 0, "outstanding": 0},
                                                         {"Vet-1": ("available", "not_counted")})
        await db.horses.update_one({"id": "h-1"}, {"$set": {"owner_user_ids": ["owner-1", "vet-1"]}})
        sent = await to_horse_people(api, "owner-1", "vet-1", acknowledgment_required=True)
        assert sent.status_code == 200, sent.text
        assert await counted(api, sent.json()["id"]) == (
            {"requested": 1, "acknowledged": 0, "outstanding": 1},
            {"Owner-1": ("available", "outstanding"), "Vet-1": ("available", "not_counted")})
        # The minor rules copy in the teen's second guardian, a farrier the sender never named.
        await db.guardian_links.insert_one({"id": "gl-3", "barn_id": "barn-a", "student_profile_id": "sp-teen",
                                            "guardian_user_id": "dad-1", "status": "active",
                                            "authority_scopes": ["COMMUNICATION"], "version": 1})
        await provider(db, "dad-1")
        sent = await send(api, to_user_id="teen-1", participant_user_ids=["teen-1", "aunt-1"],
                          guardian_user_ids=["aunt-1"], acknowledgment_required=True)
        assert sent.status_code == 200, sent.text
        assert "dad-1" in (await stored(db))[-1]["guardian_user_ids"]
        tally, people = await counted(api, sent.json()["id"])
        assert people["Aunt-1"] == ("available", "outstanding") and people["Dad-1"] == ("available", "not_counted")
        assert tally == {"requested": 1, "acknowledged": 0, "outstanding": 1}
        # A minor owner chosen on the care-contact path: their required guardians are farriers now.
        await provider(db, "aunt-1")
        await db.horses.update_one({"id": "h-1"}, {"$set": {"owner_user_ids": ["owner-1", "teen-1"]}})
        sent = await to_horse_people(api, "teen-1", acknowledgment_required=True)
        assert sent.status_code == 200, sent.text
        tally, people = await counted(api, sent.json()["id"])
        assert people["Aunt-1"] == ("available", "not_counted"), people
        assert tally == {"requested": 0, "acknowledged": 0, "outstanding": 0}, people
    on(scenario)


async def vet_at_home_owner_here(db, premium=False):
    """vet-x: a veterinarian in barn-b, and a horse owner member of this barn (barn-a)."""
    since = "2026-01-01T00:00:00+00:00"
    await db.users.insert_one({"id": "vet-x", "role": "veterinarian", "barn_id": "barn-b", "full_name": "Vet-X",
                               "minor_status": "adult", "birthdate": "1980-01-01", **(PREMIUM if premium else {})})
    await db.account_memberships.insert_many([
        {"id": "m-vet-x-b", "user_id": "vet-x", "account_type": "facility", "barn_id": "barn-b", "account_id": "barn-b",
         "role": "veterinarian", "role_status": "active", "membership_status": "active", "created_at": since},
        {"id": "m-vet-x-a", "user_id": "vet-x", "account_type": "facility", "barn_id": "barn-a", "account_id": "barn-a",
         "role": "horse_owner", "role_status": "active", "membership_status": "active",
         "created_at": "2026-01-02T00:00:00+00:00"}])


def test_who_is_counted_follows_their_role_in_this_barn(on):
    """Counted by the role their membership in the message's barn gives (the role the app runs their session here
    with), not the role on their account: a horse owner elsewhere who is a vet here isn't counted; a vet elsewhere who
    is a horse owner here reads it in the inbox, and is. Barn staff read it on the staff messages page, and are."""
    async def scenario(db, as_, seed, audits):
        await adults(db, "owner-1", "trainer-1", "mgr", "far-owner", "groom-1")
        since = "2026-01-01T00:00:00+00:00"
        await db.users.update_one({"id": "far-owner"}, {"$set": PREMIUM})
        await db.account_memberships.insert_one(
            {"id": "m-far-owner-a", "user_id": "far-owner", "account_type": "facility", "barn_id": "barn-a",
             "account_id": "barn-a", "role": "veterinarian", "role_status": "active", "membership_status": "active",
             "created_at": since})
        await vet_at_home_owner_here(db)
        api = as_("trainer-1")
        for person, name, state, tally in (("far-owner", "Far-Owner", "not_counted", 0), ("vet-x", "Vet-X", "outstanding", 1),
                                           ("groom-1", "Groom-1", "outstanding", 1)):
            sent = await send(api, to_user_id=person, acknowledgment_required=True)
            assert sent.status_code == 200, (person, sent.text)
            asked, people = await counted(api, sent.json()["id"])
            assert people == {name: ("available", state)}, person
            assert asked == {"requested": tally, "acknowledged": 0, "outstanding": tally}, person
        # On Premium, vet-x also reads in their provider session. An ordinary message they still read in the inbox here,
        # where Acknowledge is: counted. A staff-internal one reaches them only in their provider session: the inbox here
        # refuses it, so there is nowhere to acknowledge it, and they aren't.
        await db.users.update_one({"id": "vet-x"}, {"$set": PREMIUM})
        sent = await send(api, to_user_id="vet-x", acknowledgment_required=True)
        assert sent.status_code == 200, sent.text
        assert await counted(api, sent.json()["id"]) == ({"requested": 1, "acknowledged": 0, "outstanding": 1},
                                                         {"Vet-X": ("available", "outstanding")})
        sent = await send(api, to_user_id="vet-x", visibility="internal", acknowledgment_required=True)
        assert sent.status_code == 200, sent.text
        assert await counted(api, sent.json()["id"]) == ({"requested": 0, "acknowledged": 0, "outstanding": 0},
                                                         {"Vet-X": ("available", "not_counted")})
    on(scenario)


def test_asking_works_out_who_reads_it_in_the_same_pass(on, monkeypatch):
    """Who can read it, and who reads it where Acknowledge is offered, come from one pass over the people it names. Asking
    adds one lookup, and only for someone let in through their own provider session: whether they also read it here."""
    async def scenario(db, as_, seed, audits):
        await adults(db, "owner-1", "trainer-1", "mgr", "vet-1")
        await provider(db, "vet-1", "veterinarian")
        from core import message_notices
        calls = []
        real = message_notices._session

        async def counting(*args, **kwargs):
            calls.append(args[1].get("id"))
            return await real(*args, **kwargs)
        monkeypatch.setattr(message_notices, "_session", counting)
        lookups = []
        for asked in (None, True):
            calls.clear()
            sent = await send(as_("trainer-1"), to_user_id="owner-1", participant_user_ids=["owner-1", "vet-1"],
                              acknowledgment_required=asked)
            assert sent.status_code == 200, sent.text
            lookups.append(sorted(calls))
        assert "vet-1" not in lookups[0] and lookups[0], lookups
        assert lookups[1] == sorted(lookups[0] + ["vet-1"]), lookups
    on(scenario)


def test_a_record_of_a_message_that_asks_never_counts_nobody_by_mistake(on):
    """``record_send`` takes who can read it from the send's own pass, each with whether Acknowledge is offered. Given
    only their ids, for a message that asks, it works that out itself rather than recording nobody as offered."""
    async def scenario(db, as_, seed, audits):
        await adults(db)
        # A Premium vet elsewhere who owns a horse here: let in by their own session, yet offered Acknowledge here.
        await vet_at_home_owner_here(db, premium=True)
        sent = await send(as_("trainer-1"), to_user_id="vet-x", participant_user_ids=["vet-x", "owner-1"],
                          acknowledgment_required=True)
        assert sent.status_code == 200, sent.text
        mid = sent.json()["id"]
        await db.message_recipient_outcomes.delete_many({"message_id": mid})
        from core import message_outcomes
        row = await db.messages.find_one({"id": mid}, {"_id": 0})
        assert await message_outcomes.record_send(db, row, ["owner-1", "vet-x"]) == 2
        records = await db.message_recipient_outcomes.find({"message_id": mid}, {"_id": 0}).to_list(None)
        assert {r["recipient_user_id"]: r["acknowledge_offered"] for r in records} == {"owner-1": True, "vet-x": True}
        assert (await outcomes(as_("trainer-1"), mid))["acknowledgment"] == {"requested": 2, "acknowledged": 0,
                                                                             "outstanding": 2}
    on(scenario)


# --- section 2 (the lead, #1701 comment 7667143793) ------------------------------------------------------------------

@pytest.mark.parametrize("chosen", [[], ["mgr"]], ids=["no-one", "only-the-sender"])
def test_a_horse_send_that_chooses_no_one_else_cannot_ask(on, chosen):
    """Pins take's horse branch, which this PR doesn't change: it passes without this PR's fixes too (the lead, #1992
    comment 7697677758), and it isn't one of the tests that fail on main."""
    async def scenario(db, as_, seed, audits):
        await adults(db)
        refused = await to_horse_people(as_("mgr"), *chosen, acknowledgment_required=True)
        assert refused.status_code == 422, refused.text
        assert "Choose the people" in refused.json()["detail"]
        assert await stored(db) == []
    on(scenario)


async def as_participant(db, seed, uid, role="horse_owner"):
    """Their role here becomes a participant's after the send, for the session too. The test writes it directly. A route
    does reach this state (the lead, #1992 comment 7697677758): ending a staff membership (routes/staff_offboarding ->
    core/barn_staff_end, behind IDENTITY_FEATURES=barn_staff_end) ends only the staff rows, and rows of other kinds at
    that barn stay, so for someone whose home barn is elsewhere a remaining owner row becomes their role there
    (core/active_barn)."""
    await db.users.update_one({"id": uid}, {"$set": {"role": role}})
    await db.account_memberships.update_many({"user_id": uid}, {"$set": {"role": role}})
    next(u for u in seed["users"] if u["id"] == uid)["role"] = role


def test_the_author_is_never_asked_to_acknowledge_their_own_message(on):
    async def scenario(db, as_, seed, audits):
        await adults(db)
        sent = await send(as_("trainer-1"), to_user_id="owner-1", participant_user_ids=["owner-1"],
                          acknowledgment_required=True)
        assert sent.status_code == 200, sent.text
        mid = sent.json()["id"]
        await as_participant(db, seed, "trainer-1")
        # Even with a record saying the author was asked (none is ever written for the sender: record_send skips them).
        from core.message_outcomes import COLLECTION, outcome_key
        await db[COLLECTION].insert_one({"_id": outcome_key(mid, "trainer-1"), "message_id": mid, "barn_id": "barn-1",
                                         "recipient_user_id": "trainer-1", "acknowledge_offered": True})
        own = await conversation(as_("trainer-1"), mid)
        assert own["capabilities"]["acknowledge"] is False
        assert "acknowledgment" not in own["messages"][0]
    on(scenario)


def test_someone_not_counted_when_it_was_sent_is_never_asked_later(on):
    """Who was asked is fixed as it is sent (acknowledge_offered). Someone named who couldn't read it in the inbox then,
    and can now, reads it as a plain message: no prompt and no Acknowledge for it, so they are never asked by a message
    whose count leaves them out (the lead, #1701 comment 7694284433). The role change is written directly
    (as_participant); ending a staff membership while an owner row there stays reaches the same state."""
    async def scenario(db, as_, seed, audits):
        await adults(db)
        await provider(db, "owner-2", premium=False)   # at send: a farrier member without provider messaging
        sent = await send(as_("trainer-1"), to_user_id="owner-1", participant_user_ids=["owner-1", "owner-2"],
                          acknowledgment_required=True)
        assert sent.status_code == 200, sent.text
        mid = sent.json()["id"]
        await as_participant(db, seed, "owner-2")
        later = await conversation(as_("owner-2"), mid)
        assert later["capabilities"]["acknowledge"] is False
        assert "acknowledgment" not in later["messages"][0]
        asked = await conversation(as_("owner-1"), mid)
        assert asked["capabilities"]["acknowledge"] is True
        assert asked["messages"][0]["acknowledgment"] == {"requested": True, "acknowledged": False}
        counted = await outcomes(as_("trainer-1"), mid)
        assert sorted((r["name"], r["acknowledgment"]) for r in counted["recipients"]) == [
            ("Owner-1", "outstanding"), ("Owner-2", "not_counted")]
    on(scenario)

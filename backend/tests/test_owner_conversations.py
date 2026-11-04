"""An adult horse owner starts a conversation about their own horse (founder, 4 Nov 2026).

Real MongoDB and the real routes, behind COMMS_FEATURES=owner_conversations. The screen's test data is saved from these
routes, so a route that changes shape fails here and the Jest tests move with it. To regenerate after a deliberate change:
  UPDATE_OWNER_START_FIXTURE=1 python -m pytest backend/tests/test_owner_conversations.py
"""
import json
import os
from pathlib import Path

import pytest

from test_broadcast_audiences import BARN, membership, user
from test_message_corrections import on_mongo  # noqa: F401
from test_participant_acknowledge import shape

FIXTURE = Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "__fixtures__" / "owner_conversation_routes.json"
ROOT = "/api/messages/owner-conversations"
VERSION = "0" * 64


@pytest.fixture
def on(on_mongo, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", "owner_conversations")
    return on_mongo


async def adult(db, *uids):
    await db.users.update_many({"id": {"$in": list(uids or ["owner-1"])}}, {"$set": {"minor_status": "adult", "birthdate": "1980-01-01"}})


async def recipients(api, horse="h-1"):
    response = await api.get(f"{ROOT}/recipients", params={"horse_id": horse})
    assert response.status_code == 200, response.text
    return response.json()


async def start(api, *to, horse="h-1", version=None, request_id="start-0001", **extra):
    version = version or (await recipients(api, horse))["context_version"]
    return await api.post(ROOT, json={"request_id": request_id, "horse_id": horse, "selected_recipient_ids": list(to),
                                      "recipient_context_version": version, "subject": "Saturday", "body": "Can Halo's lesson move?", **extra})


async def stored(db):
    return await db.messages.find({}, {"_id": 0}).to_list(50)


def test_the_screens_fixture_is_what_the_routes_return(on):
    captured = {}

    async def scenario(db, as_, seed, audits):
        await adult(db)
        api = as_("owner-1")
        captured["horses"] = (await api.get(f"{ROOT}/horses")).json()
        captured["recipients"] = await recipients(api)
        sent = await start(api, "trainer-1")
        assert sent.status_code == 200, sent.text
        captured["sent"] = sent.json()
        captured["inbox"] = (await api.get("/api/messages/inbox")).json()
    on(scenario)
    if os.environ.get("UPDATE_OWNER_START_FIXTURE"):
        FIXTURE.write_text(json.dumps(captured, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    recorded = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert set(recorded) == set(captured)
    for name, response in captured.items():
        assert shape(response) == shape(recorded[name]), name


def test_with_the_switch_off_nothing_is_offered_or_sent(on_mongo, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COMMS_FEATURES", "message_corrections,minor_sender_policy")

    async def scenario(db, as_, seed, audits):
        await adult(db)
        api = as_("owner-1")
        assert (await api.get(f"{ROOT}/horses")).status_code == 404
        assert (await api.get(f"{ROOT}/recipients", params={"horse_id": "h-1"})).status_code == 404
        assert (await start(api, "trainer-1", version=VERSION)).status_code == 404
        assert await stored(db) == [] and await db.message_send_commands.count_documents({}) == 0
    on_mongo(scenario)


def test_an_owner_is_offered_their_horses_people_and_not_other_owners(on):
    async def scenario(db, as_, seed, audits):
        await adult(db)
        await db.horses.update_one({"id": "h-1"}, {"$set": {"secondary_owner_ids": ["owner-2"]}})
        await db.tasks.insert_one({"id": "t-1", "barn_id": BARN, "status": "due", "linked_horse_ids": ["h-1"], "assignee_user_id": "groom-1"})
        api = as_("owner-1")
        listed = (await api.get(f"{ROOT}/horses")).json()
        assert listed == {"horses": [{"id": "h-1", "name": "Halo"}], "truncated": False}
        scope = await recipients(api)
        assert {(c["user_id"], c["relation"]) for c in scope["contacts"]} == {
            ("trainer-1", "trainer"), ("mgr", "barn_management"), ("groom-1", "assigned_care_staff")}
        assert not any(key in c for c in scope["contacts"] for key in ("recipient_ids", "guardian_user_ids", "student_profile_ids"))
    on(scenario)


def test_a_co_owner_who_manages_the_barn_is_offered_as_management(on):
    async def scenario(db, as_, seed, audits):
        await adult(db)
        await db.horses.update_one({"id": "h-1"}, {"$set": {"secondary_owner_ids": ["mgr"]}})
        scope = await recipients(as_("owner-1"))
        assert ("mgr", "barn_management") in {(c["user_id"], c["relation"]) for c in scope["contacts"]}
    on(scenario)


@pytest.mark.parametrize("policy", ["", ",minor_sender_policy"])
def test_a_minor_on_the_horses_staff_is_neither_named_nor_reached(on, monkeypatch, policy):
    monkeypatch.setenv("COMMS_FEATURES", "owner_conversations" + policy)

    async def scenario(db, as_, seed, audits):
        await adult(db)
        seed["users"].append(user("ws-teen", "working_student"))
        await db.users.insert_one(user("ws-teen", "working_student"))
        await db.account_memberships.insert_one(membership("ws-teen", "working_student"))
        await db.student_profiles.insert_one({"id": "sp-ws", "barn_id": BARN, "user_id": "ws-teen", "minor_status": "minor_13_to_17"})
        await db.guardian_links.insert_one({"id": "gl-ws", "barn_id": BARN, "student_profile_id": "sp-ws", "guardian_user_id": "aunt-1",
                                            "status": "active", "authority_scopes": ["COMMUNICATION"], "version": 1})
        await db.tasks.insert_one({"id": "t-1", "barn_id": BARN, "status": "due", "linked_horse_ids": ["h-1"], "assignee_user_id": "ws-teen"})
        api = as_("owner-1")
        scope = await recipients(api)
        assert {c["user_id"] for c in scope["contacts"]} == {"trainer-1", "mgr"}
        assert (await start(api, "ws-teen", version=scope["context_version"])).status_code == 409
        assert await stored(db) == []
    on(scenario)


def test_the_message_reaches_the_person_chosen_and_both_can_read_it(on):
    async def scenario(db, as_, seed, audits):
        await adult(db)
        sent = await start(as_("owner-1"), "trainer-1")
        assert sent.status_code == 200, sent.text
        assert sent.headers["cache-control"] == "no-store, private"
        rows = await stored(db)
        assert len(rows) == 1
        row = rows[0]
        assert (row["from_user_id"], row["to_user_id"], row["horse_id"], row["horse_name"]) == ("owner-1", "trainer-1", "h-1", "Halo")
        assert sorted(row["participant_user_ids"]) == ["owner-1", "trainer-1"]
        assert row["guardian_user_ids"] == [] and row["visibility"] == "owner_visible" and row["barn_id"] == BARN

        items = (await as_("owner-1").get("/api/messages/inbox")).json()["items"]
        assert [item["conversation_id"] for item in items] == [row["id"]]
        assert (await as_("trainer-1").get("/api/messages")).json()[0]["id"] == row["id"]
        assert (await as_("mgr").get("/api/messages")).json()[0]["id"] == row["id"]    # management reads the barn's inbox
        assert (await as_("groom-1").get("/api/messages")).json() == []
        assert (await as_("owner-2").get("/api/messages/inbox")).json()["items"] == []
        notices = await db.notifications.find({"user_id": "trainer-1"}, {"_id": 0}).to_list(5)
        assert len(notices) == 1 and notices[0]["conversation_id"] == row["id"] and row["body"] not in str(notices[0])
        assert await db.notifications.count_documents({"user_id": "owner-1"}) == 0
    on(scenario)


def test_a_lost_answer_never_sends_twice_and_the_receipt_says_what_happened(on):
    async def scenario(db, as_, seed, audits):
        await adult(db)
        api = as_("owner-1")
        version = (await recipients(api))["context_version"]
        first = await start(api, "trainer-1", version=version)
        again = await start(api, "trainer-1", version=version)
        assert first.status_code == again.status_code == 200 and first.json()["id"] == again.json()["id"]
        assert len(await stored(db)) == 1
        receipt = await api.get("/api/messages/send-receipts/start-0001")
        assert receipt.json() == {"state": "completed", "result": {"id": first.json()["id"]}}
    on(scenario)


def test_a_conversation_is_only_about_a_horse_the_owner_owns_now(on):
    async def scenario(db, as_, seed, audits):
        await adult(db)
        api = as_("owner-1")
        assert (await api.get(f"{ROOT}/recipients", params={"horse_id": "h-2"})).status_code == 404
        assert (await start(api, "mgr", horse="h-2", version=VERSION)).status_code == 404
        for number, change in enumerate(({"lifecycle_state": "merged"}, {"archived_at": "2026-11-01"}, {"deleted_at": "2026-11-01"}, {"owner_id": "owner-2"})):
            await db.horses.update_one({"id": "h-1"}, {"$set": change})
            assert (await api.get(f"{ROOT}/horses")).json()["horses"] == [], change
            assert (await start(api, "mgr", version=VERSION, request_id=f"gone-{number:04}")).status_code == 404, change
            await db.horses.update_one({"id": "h-1"}, {"$set": {"owner_id": "owner-1"}, "$unset": {k: "" for k in change if k != "owner_id"}})
        assert await stored(db) == []
    on(scenario)


def test_a_changed_contact_refuses_the_send_and_leaves_nothing(on):
    async def scenario(db, as_, seed, audits):
        await adult(db)
        api = as_("owner-1")
        version = (await recipients(api))["context_version"]
        await db.horses.update_one({"id": "h-1"}, {"$set": {"trainer_id": None}})
        assert (await start(api, "trainer-1", version=version)).status_code == 409
        assert (await start(api, "owner-2", request_id="start-0002")).status_code == 409    # never a horse's contact
        assert await stored(db) == []
    on(scenario)


def test_only_a_current_adult_owner_starts_one(on):
    async def scenario(db, as_, seed, audits):
        await adult(db, "owner-1", "owner-2", "owner-3", "trainer-1", "aunt-1", "mgr")
        for uid in ("trainer-1", "mgr", "aunt-1", "teen-1"):
            assert (await as_(uid).get(f"{ROOT}/horses")).status_code == 403, uid
            assert (await start(as_(uid), "mgr", version=VERSION)).status_code == 403, uid
        assert (await as_("owner-3").get(f"{ROOT}/horses")).status_code == 403          # suspended
        await db.users.update_one({"id": "owner-1"}, {"$set": {"workspace": "private"}, "$unset": {"barn_id": ""}})
        seed["users"][[u["id"] for u in seed["users"]].index("owner-1")] = {**user("owner-1"), "workspace": "private"}
        assert (await as_("owner-1").get(f"{ROOT}/horses")).status_code == 403          # no barn chosen
        assert await stored(db) == []
    on(scenario)


@pytest.mark.parametrize("record", [
    {"minor_status": "minor_13_to_17"}, {"birthdate": "2012-05-01"}, {"minor_status": "under_13"},
    {}, {"minor_status": "unknown"}, {"minor_status": "adult", "birthdate": "2012-05-01"}])
def test_a_minor_or_someone_with_no_adult_age_on_file_starts_nothing_alone(on, record):
    async def scenario(db, as_, seed, audits):
        await db.users.update_one({"id": "owner-1"}, {"$set": record})
        api = as_("owner-1")
        assert (await api.get(f"{ROOT}/horses")).status_code in (403, 404)
        assert (await api.get(f"{ROOT}/recipients", params={"horse_id": "h-1"})).status_code in (403, 404)
        assert (await start(api, "mgr", version=VERSION)).status_code in (403, 404)
        assert await stored(db) == []
    on(scenario)


def test_an_owner_linked_to_a_minors_student_profile_starts_nothing(on):
    async def scenario(db, as_, seed, audits):
        await adult(db)
        await db.student_profiles.insert_one({"id": "sp-own", "barn_id": BARN, "user_id": "owner-1", "minor_status": "minor_13_to_17"})
        assert (await as_("owner-1").get(f"{ROOT}/horses")).status_code == 403
    on(scenario)


@pytest.mark.parametrize("field,value", [("to_role", "trainer"), ("visibility", "admin_only"), ("to_user_id", "owner-2"),
                                         ("participant_user_ids", ["owner-2"]), ("guardian_user_ids", ["aunt-1"]), ("attachment_ids", ["a"])])
def test_an_owner_sets_nothing_but_the_horse_the_people_and_the_words(on, field, value):
    async def scenario(db, as_, seed, audits):
        await adult(db)
        assert (await start(as_("owner-1"), "trainer-1", **{field: value})).status_code == 422
        assert await stored(db) == []
    on(scenario)


@pytest.mark.parametrize("words", [{"subject": "  "}, {"body": " \n"}, {"subject": ""}, {"body": "x" * 4001}])
def test_blank_or_overlong_words_are_refused(on, words):
    async def scenario(db, as_, seed, audits):
        await adult(db)
        assert (await start(as_("owner-1"), "trainer-1", **words)).status_code == 422
        assert await stored(db) == []
    on(scenario)


def test_only_this_barns_horses_are_theirs_here(on):
    async def scenario(db, as_, seed, audits):
        await adult(db)
        await db.horses.insert_one({"id": "h-far", "barn_id": "barn-b", "name": "Far", "owner_id": "owner-1", "trainer_id": "trainer-1"})
        api = as_("owner-1")
        assert [row["id"] for row in (await api.get(f"{ROOT}/horses")).json()["horses"]] == ["h-1"]
        assert (await api.get(f"{ROOT}/recipients", params={"horse_id": "h-far"})).status_code == 404
        assert (await start(api, "trainer-1", horse="h-far", version=VERSION)).status_code == 404
        assert await stored(db) == []
    on(scenario)


@pytest.mark.parametrize("change", [
    ("users", {"id": "owner-1"}, {"status": "suspended"}),
    ("users", {"id": "owner-1"}, {"role_status": "suspended"}),
    ("account_memberships", {"user_id": "owner-1"}, {"membership_status": "ended"}),
    ("barns", {}, {"status": "disabled"}),
])
def test_a_change_after_the_review_refuses_the_send(on, change):
    async def scenario(db, as_, seed, audits):
        await adult(db)
        api = as_("owner-1")
        version = (await recipients(api))["context_version"]
        collection, match, values = change
        await db[collection].update_many(match, {"$set": values})
        assert (await start(api, "trainer-1", version=version)).status_code in (403, 404)
        assert await stored(db) == []
    on(scenario)


def test_someone_the_owner_removed_from_the_horse_is_not_offered(on):
    async def scenario(db, as_, seed, audits):
        from core.horse_ledger_grants import REMOVED_FIELD
        await adult(db)
        await db.horses.update_one({"id": "h-1"}, {"$set": {REMOVED_FIELD: ["trainer-1"]}})
        assert {c["user_id"] for c in (await recipients(as_("owner-1")))["contacts"]} == {"mgr"}
    on(scenario)


def test_fifty_people_is_refused_so_the_owner_can_always_read_what_they_sent(on):
    async def scenario(db, as_, seed, audits):
        await adult(db)
        api = as_("owner-1")
        assert (await start(api, *[f"p-{n}" for n in range(50)], version=VERSION)).status_code == 422
    on(scenario)


def test_the_older_addressed_send_is_separate_and_this_switch_doesnt_govern_it(on_mongo, monkeypatch):  # noqa: F811
    # Recorded so nobody reads the rules above as covering it: POST /messages with no horse takes any current barn member
    # by id, from any role. A provider conversation depends on it. Whether to narrow it is a separate decision.
    monkeypatch.setenv("COMMS_FEATURES", "")

    async def scenario(db, as_, seed, audits):
        sent = await as_("owner-1").post("/api/messages", json={"subject": "s", "body": "b", "to_user_id": "trainer-1"})
        assert sent.status_code == 200, sent.text
    on_mongo(scenario)


def test_the_staff_ways_in_stay_closed_to_owners_and_staff_see_what_they_saw(on):
    async def scenario(db, as_, seed, audits):
        await adult(db)
        api = as_("owner-1")
        assert (await api.get("/api/messages/recipient-contexts")).status_code == 403
        assert (await api.get("/api/messages/recipients", params={"horse_id": "h-1"})).status_code == 403
        assert (await api.post("/api/messages", json={"subject": "s", "body": "b", "horse_id": "h-1", "selected_recipient_ids": ["trainer-1"],
                                                      "recipient_context_version": VERSION})).status_code == 403
        staff = await as_("mgr").get("/api/messages/recipients", params={"horse_id": "h-1"})
        assert staff.status_code == 200 and {"owner-1", "trainer-1"} <= {c["user_id"] for c in staff.json()["contacts"]}
    on(scenario)


def test_replies_on_a_horse_conversation_stay_held(on):
    async def scenario(db, as_, seed, audits):
        await adult(db, "owner-1", "trainer-1")
        sent = await start(as_("owner-1"), "trainer-1")
        opened = await as_("owner-1").get("/api/messages/conversation", params={"conversation_id": sent.json()["id"]})
        assert opened.status_code == 200 and opened.json()["capabilities"]["reply"] is False
    on(scenario)

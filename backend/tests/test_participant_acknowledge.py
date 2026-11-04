"""FF-28-R011: a participant acknowledges the corrected wording from their own Messages screen.

The screen's test data is saved from these real routes, so a route that changes shape fails here and the Jest tests move
with it. To regenerate after a deliberate change:
  UPDATE_ACK_FIXTURE=1 python -m pytest backend/tests/test_participant_acknowledge.py
"""
import json
import os
from pathlib import Path

from test_message_corrections import TEEN, compose, correct, on_mongo  # noqa: F401

FIXTURE = Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "__fixtures__" / "participant_acknowledge_routes.json"


def shape(value):
    if isinstance(value, dict):
        return {key: shape(item) for key, item in sorted(value.items())}
    if isinstance(value, list):
        return [shape(value[0])] if value else []
    return type(value).__name__ if value is not None else "null"


async def adults(db):
    """Replies are held for anyone with no adult age on file."""
    await db.users.update_many({"id": {"$in": ["owner-1", "trainer-1"]}}, {"$set": {"minor_status": "adult", "birthdate": "1980-01-01"}})


async def conversation(api, mid):
    response = await api.get("/api/messages/conversation", params={"conversation_id": mid})
    assert response.status_code == 200, response.text
    return response.json()


def test_the_screens_fixture_is_what_the_routes_return(on_mongo):  # noqa: F811
    captured = {}

    async def scenario(db, as_, seed, audits):
        await adults(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        assert (await correct(as_("trainer-1"), mid, reason="Wrong time")).status_code == 200
        captured["corrected"] = await conversation(as_("owner-1"), mid)
        posted = await as_("owner-1").post(f"/api/messages/{mid}/read")
        assert posted.status_code == 200, posted.text
        captured["acknowledged"] = await conversation(as_("owner-1"), mid)
        own = await compose(db, seed, "owner-1", to_user_id="trainer-1", participant_user_ids=["trainer-1"])
        assert (await correct(as_("owner-1"), own, request_id="cor-000009")).status_code == 200
        captured["author"] = await conversation(as_("owner-1"), own)
    on_mongo(scenario)
    if os.environ.get("UPDATE_ACK_FIXTURE"):
        FIXTURE.write_text(json.dumps(captured, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    recorded = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert set(recorded) == set(captured)
    for name, response in captured.items():
        assert shape(response) == shape(recorded[name]), name


def test_a_reader_may_acknowledge_a_correction_and_it_binds_to_that_wording(on_mongo):  # noqa: F811
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        plain = await conversation(as_("owner-1"), mid)
        assert plain["capabilities"]["acknowledge"] is False
        assert "correction" not in plain["messages"][0]

        assert (await correct(as_("trainer-1"), mid)).status_code == 200
        first = await conversation(as_("owner-1"), mid)
        assert first["capabilities"]["acknowledge"] is True
        assert first["messages"][0]["correction"]["acknowledged"] is False

        assert (await as_("owner-1").post(f"/api/messages/{mid}/read")).status_code == 200
        assert (await conversation(as_("owner-1"), mid))["messages"][0]["correction"]["acknowledged"] is True

        # A second correction needs a new acknowledgment.
        assert (await correct(as_("trainer-1"), mid, body="Lesson moves to noon.", expected=2, request_id="cor-000002")).status_code == 200
        again = await conversation(as_("owner-1"), mid)
        assert again["capabilities"]["acknowledge"] is True
        assert again["messages"][0]["correction"]["acknowledged"] is False
    on_mongo(scenario)


def test_the_author_is_not_offered_it(on_mongo):  # noqa: F811
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "owner-1", to_user_id="trainer-1", participant_user_ids=["trainer-1"])
        assert (await correct(as_("owner-1"), mid)).status_code == 200
        assert (await conversation(as_("owner-1"), mid))["capabilities"]["acknowledge"] is False
        assert (await as_("owner-1").post(f"/api/messages/{mid}/read")).status_code == 409
    on_mongo(scenario)


def test_acknowledging_a_correction_does_not_strand_a_reply_in_progress(on_mongo):  # noqa: F811
    async def scenario(db, as_, seed, audits):
        await adults(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        assert (await correct(as_("trainer-1"), mid)).status_code == 200
        before = await conversation(as_("owner-1"), mid)
        assert before["capabilities"]["reply"] is True
        assert (await as_("owner-1").post(f"/api/messages/{mid}/read")).status_code == 200
        after = await conversation(as_("owner-1"), mid)
        assert after["context_version"] == before["context_version"]
        assert after["capabilities"]["reply"] is True
        # A correction still does change it: a reply must be reviewed against the new wording.
        assert (await correct(as_("trainer-1"), mid, body="Noon.", expected=2, request_id="cor-000003")).status_code == 200
        assert (await conversation(as_("owner-1"), mid))["context_version"] != before["context_version"]
    on_mongo(scenario)


def test_a_message_never_corrected_keeps_its_version_as_before(on_mongo):  # noqa: F811
    """Saved replies hold these versions, so they must not move on deploy."""
    async def scenario(db, as_, seed, audits):
        from core import participant_inbox
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        row = await db.messages.find_one({"id": mid}, {"_id": 0})
        assert participant_inbox.version_source(row) is row
        before = await conversation(as_("owner-1"), mid)
        assert (await as_("owner-1").post(f"/api/messages/{mid}/read")).status_code == 200
        assert (await conversation(as_("owner-1"), mid))["context_version"] != before["context_version"]
    on_mongo(scenario)


def test_a_guardian_acknowledges_for_themselves_and_a_minor_has_no_such_screen(on_mongo):  # noqa: F811
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", **TEEN)
        assert (await correct(as_("trainer-1"), mid)).status_code == 200
        shown = await conversation(as_("aunt-1"), mid)
        assert shown["capabilities"]["acknowledge"] is True and shown["messages"][0]["correction"]["acknowledged"] is False
        assert (await as_("aunt-1").post(f"/api/messages/{mid}/read")).status_code == 200
        assert (await conversation(as_("aunt-1"), mid))["messages"][0]["correction"]["acknowledged"] is True
        row = await db.messages.find_one({"id": mid})
        assert [r["user_id"] for r in row["read_by"]] == ["aunt-1"]
        # No direct minor lane at launch: this stays closed.
        assert (await as_("teen-1").get("/api/messages/conversation", params={"conversation_id": mid})).status_code == 403
    on_mongo(scenario)


def test_a_screen_showing_old_wording_cannot_acknowledge_the_new_one(on_mongo):  # noqa: F811
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        assert (await correct(as_("trainer-1"), mid)).status_code == 200
        shown = (await conversation(as_("owner-1"), mid))["messages"][0]["correction"]["version"]
        assert (await correct(as_("trainer-1"), mid, body="Cancelled.", expected=2, request_id="cor-000002")).status_code == 200

        stale = await as_("owner-1").post(f"/api/messages/{mid}/read", json={"expected_version": shown})
        assert stale.status_code == 409, stale.text
        assert (await db.messages.find_one({"id": mid}))["read_by"] == []
        assert (await conversation(as_("owner-1"), mid))["messages"][0]["correction"]["acknowledged"] is False

        current = (await conversation(as_("owner-1"), mid))["messages"][0]["correction"]["version"]
        for _ in range(2):   # a retry of the same version adds nothing
            assert (await as_("owner-1").post(f"/api/messages/{mid}/read", json={"expected_version": current})).status_code == 200
        row = await db.messages.find_one({"id": mid})
        assert [(r["user_id"], r["version"]) for r in row["read_by"]] == [("owner-1", 3)]
    on_mongo(scenario)


def test_nobody_can_write_to_a_record_their_inbox_denies(on_mongo):  # noqa: F811
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", **TEEN)
        assert (await correct(as_("trainer-1"), mid)).status_code == 200
        # A minor has no such screen.
        assert (await as_("teen-1").post(f"/api/messages/{mid}/read")).status_code == 403
        # A guardian whose link ended.
        await db.guardian_links.update_many({"guardian_user_id": "aunt-1"}, {"$set": {"status": "revoked"}})
        assert (await as_("aunt-1").post(f"/api/messages/{mid}/read")).status_code == 404
        assert (await db.messages.find_one({"id": mid}))["read_by"] == []
    on_mongo(scenario)


def test_a_participant_not_on_the_message_cannot_acknowledge_it(on_mongo):  # noqa: F811
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        await db.messages.update_one({"id": mid}, {"$set": {"to_user_id": None, "participant_user_ids": ["owner-1"]}})
        assert (await as_("owner-2").post(f"/api/messages/{mid}/read")).status_code == 404
        assert (await db.messages.find_one({"id": mid}))["read_by"] == []
    on_mongo(scenario)


def test_staff_keep_their_path_with_and_without_a_version(on_mongo):  # noqa: F811
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="mgr", participant_user_ids=["mgr"])
        assert (await as_("mgr").post(f"/api/messages/{mid}/read")).status_code == 200   # no body, as before
        assert (await correct(as_("trainer-1"), mid)).status_code == 200
        assert (await as_("mgr").post(f"/api/messages/{mid}/read", json={"expected_version": 1})).status_code == 409
        assert (await as_("mgr").post(f"/api/messages/{mid}/read", json={"expected_version": 2})).status_code == 200
    on_mongo(scenario)

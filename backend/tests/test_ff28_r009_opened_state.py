"""FF-28-R009 PR 1 (`message_opened_state`): a person's first open of each wording of a message, behind
COMMS_FEATURES=opened_state.

Only an explicit open counts: the staff conversation view and the participant inbox's conversation view post
``/messages/{id}/opened`` for the messages they show. Every GET stays read-only. Opening is never acknowledging, and
the sender's own open isn't kept. Opens live in their own collection, so the message row, and with it the participant
inbox's reply binding, never moves when someone opens it.

Real MongoDB, through the real routes (routes.operations.build_router) and the real send path.
"""
import asyncio
import json
import os
from pathlib import Path

import pytest

from test_message_corrections import TEEN, compose, correct, on_mongo  # noqa: F401
from test_participant_acknowledge import adults, conversation, shape

# The screens' test data is saved from these real routes, so a route that changes shape fails here and the Jest tests
# move with it. To regenerate after a deliberate change:
#   UPDATE_OPENED_FIXTURE=1 python -m pytest backend/tests/test_ff28_r009_opened_state.py
FIXTURE = Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "__fixtures__" / "opened_state_routes.json"

ON = "message_corrections,minor_sender_policy,opened_state"
OFF = "message_corrections,minor_sender_policy"
CALLERS = ["trainer-1", "owner-1", "owner-2", "mgr", "groom-1", "vet-1", "teen-1", "aunt-1", "mom-1", "far-owner"]


@pytest.fixture
def harness(on_mongo, monkeypatch):  # noqa: F811
    """test_message_corrections' harness, with the opens route mounted beside the operations router as server.py
    mounts it."""
    import routes.operations as operations
    from core import message_opens
    build = operations.build_router

    def with_opens(**kwargs):
        router = build(**kwargs)
        router.include_router(message_opens.build_router(db=kwargs["db"], get_current_user=kwargs["get_current_user"]))
        return router
    monkeypatch.setattr(operations, "build_router", with_opens)
    return on_mongo


@pytest.fixture
def opened(harness, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)
    return harness


async def open_(api, mid, **body):
    return await api.post(f"/api/messages/{mid}/opened", json=body or None)


async def opens(db):
    return await db.message_opens.find({}, {"_id": 0}).sort([("at", 1)]).to_list(100)


async def staff_list(api):
    response = await api.get("/api/messages")
    assert response.status_code == 200, response.text
    return {row["id"]: row for row in response.json()}


async def staff_conversation(api, mid):
    response = await api.get(f"/api/messages/{mid}/conversation")
    assert response.status_code == 200, response.text
    return response.json()


def test_switched_off_the_route_answers_404_and_nothing_is_kept_or_shown(harness, monkeypatch):
    async def scenario(db, as_, seed, audits):
        monkeypatch.setenv("COMMS_FEATURES", OFF)
        await adults(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        before = await db.messages.find_one({"id": mid}, {"_id": 0})
        response = await open_(as_("owner-1"), mid)
        assert response.status_code == 404
        assert await db.messages.find_one({"id": mid}, {"_id": 0}) == before
        assert "message_opens" not in await db.list_collection_names()
        assert "opened_by" not in (await staff_list(as_("trainer-1")))[mid]
        assert "opened_by" not in (await staff_conversation(as_("trainer-1"), mid))["messages"][0]
        shown = await conversation(as_("owner-1"), mid)
        assert "record_open" not in shown["capabilities"] and "opened" not in shown["messages"][0]
    harness(scenario)


def test_a_readers_first_open_is_kept_once(opened):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        first = await open_(as_("owner-1"), mid)
        assert first.status_code == 200, first.text
        assert first.json() == {"message_id": mid, "version": 1, "recorded": True}
        assert first.headers["cache-control"] == "no-store, private"
        again = await open_(as_("owner-1"), mid)
        assert again.status_code == 200 and again.json() == {"message_id": mid, "version": 1, "recorded": False}
        kept = await opens(db)
        assert len(kept) == 1
        entry = kept[0]
        assert {k: entry[k] for k in ("barn_id", "message_id", "user_id", "name", "role", "version")} == {
            "barn_id": "barn-a", "message_id": mid, "user_id": "owner-1", "name": "Owner-1", "role": "horse_owner", "version": 1}
        assert isinstance(entry["at"], str) and entry["at"]
        shown = (await staff_list(as_("trainer-1")))[mid]["opened_by"]
        assert shown == [{"user_id": "owner-1", "name": "Owner-1", "role": "horse_owner", "at": entry["at"], "version": 1}]
    opened(scenario)


def test_the_senders_own_open_is_not_kept(opened):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        response = await open_(as_("trainer-1"), mid)
        assert response.status_code == 200, response.text
        assert response.json() == {"message_id": mid, "version": 1, "recorded": False}
        assert await opens(db) == []
        assert (await staff_list(as_("trainer-1")))[mid]["opened_by"] == []
    opened(scenario)


@pytest.mark.parametrize("sender, addressed", [
    ("trainer-1", {"to_user_id": "owner-1", "participant_user_ids": ["owner-1"]}),
    ("trainer-1", TEEN),
    ("mgr", {"visibility": "staff_only", "to_user_id": "groom-1"}),
    ("mgr", {"visibility": "owner_visible"}),
], ids=["owner", "teen", "staff_only", "barn_notice"])
def test_opening_answers_to_the_same_rule_as_acknowledging(opened, sender, addressed):
    async def scenario(db, as_, seed, audits):
        await adults(db)
        mid = await compose(db, seed, sender, **addressed)
        allowed = []
        for caller in [c for c in CALLERS if c != sender]:
            before = len(await opens(db))
            response = await open_(as_(caller), mid)
            acknowledged = await as_(caller).post(f"/api/messages/{mid}/read")
            assert response.status_code == acknowledged.status_code, (caller, response.text, acknowledged.text)
            assert len(await opens(db)) == before + (response.status_code == 200), caller
            if response.status_code == 200:
                allowed.append(caller)
            else:
                assert mid not in response.text and "Owner-1" not in response.text
        # The rule is doing work both ways: someone may open it and someone may not.
        assert allowed and set(allowed) != set(CALLERS) - {sender}
        assert sorted(r["user_id"] for r in await opens(db)) == sorted(allowed)
    opened(scenario)


def test_opening_is_not_acknowledging_and_acknowledging_is_not_opening(opened):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        before = await db.messages.find_one({"id": mid}, {"_id": 0})
        assert (await open_(as_("owner-1"), mid)).status_code == 200
        # The message itself never moves on an open: no read_by, no read flag, nothing else.
        assert await db.messages.find_one({"id": mid}, {"_id": 0}) == before
        listed = (await staff_list(as_("trainer-1")))[mid]
        assert listed["read_by"] == [] and listed["read"] is False

        other = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        assert (await as_("owner-1").post(f"/api/messages/{other}/read")).status_code == 200
        assert [r["message_id"] for r in await opens(db)] == [mid]
        assert (await staff_list(as_("trainer-1")))[other]["opened_by"] == []
    opened(scenario)


def test_an_open_never_moves_a_reply_in_progress(opened):
    """The participant inbox binds a reply to a hash of the whole message row. An acknowledgment of a message never
    corrected moves it (test_participant_acknowledge); an open must not."""
    async def scenario(db, as_, seed, audits):
        await adults(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        before = await conversation(as_("owner-1"), mid)
        assert before["capabilities"]["reply"] is True
        assert (await open_(as_("owner-1"), mid)).status_code == 200
        assert (await open_(as_("mgr"), mid)).status_code == 200
        after = await conversation(as_("owner-1"), mid)
        assert after["context_version"] == before["context_version"]
        assert after["capabilities"]["reply"] is True
    opened(scenario)


def test_reading_records_nothing(opened):
    async def scenario(db, as_, seed, audits):
        await adults(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        await staff_list(as_("mgr"))
        await staff_conversation(as_("mgr"), mid)
        await staff_list(as_("owner-1"))
        await conversation(as_("owner-1"), mid)
        listed = await as_("owner-1").get("/api/messages/inbox", params={"limit": 25})
        assert listed.status_code == 200, listed.text
        assert await opens(db) == []
    opened(scenario)


def test_each_wording_is_opened_once_and_an_old_screen_does_not_open_the_new_one(opened):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        assert (await open_(as_("owner-1"), mid, expected_version=1)).json()["recorded"] is True
        assert (await correct(as_("trainer-1"), mid)).status_code == 200
        stale = await open_(as_("owner-1"), mid, expected_version=1)
        assert stale.status_code == 409
        assert [r["version"] for r in await opens(db)] == [1]
        listed = (await staff_list(as_("trainer-1")))[mid]
        assert listed["correction_version"] == 2 and [r["version"] for r in listed["opened_by"]] == [1]
        fresh = await open_(as_("owner-1"), mid, expected_version=2)
        assert fresh.status_code == 200 and fresh.json() == {"message_id": mid, "version": 2, "recorded": True}
        assert (await open_(as_("owner-1"), mid)).json() == {"message_id": mid, "version": 2, "recorded": False}
        listed = (await staff_list(as_("trainer-1")))[mid]
        assert [(r["user_id"], r["version"]) for r in listed["opened_by"]] == [("owner-1", 1), ("owner-1", 2)]
    opened(scenario)


def test_the_opens_show_in_the_staff_views_and_never_in_the_participants(opened, monkeypatch):
    async def scenario(db, as_, seed, audits):
        await adults(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        assert (await open_(as_("owner-1"), mid)).status_code == 200
        assert (await open_(as_("mgr"), mid)).status_code == 200
        names = ["owner-1", "mgr"]
        assert [r["user_id"] for r in (await staff_list(as_("trainer-1")))[mid]["opened_by"]] == names
        assert [r["user_id"] for r in (await staff_conversation(as_("trainer-1"), mid))["messages"][0]["opened_by"]] == names
        participant = await as_("owner-1").get("/api/messages/conversation", params={"conversation_id": mid})
        assert participant.status_code == 200
        assert "opened_by" not in participant.text and "Mgr" not in participant.text
        assert participant.json()["capabilities"]["record_open"] is True
        # Switched off again, what was kept stays kept but nothing shows it.
        monkeypatch.setenv("COMMS_FEATURES", OFF)
        assert "opened_by" not in (await staff_list(as_("trainer-1")))[mid]
        assert "opened_by" not in (await staff_conversation(as_("trainer-1"), mid))["messages"][0]
        assert "record_open" not in (await conversation(as_("owner-1"), mid))["capabilities"]
        assert len(await opens(db)) == 2
    opened(scenario)


def test_an_open_kept_in_another_barn_is_not_shown_here(opened):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        await db.message_opens.insert_one({"_id": "elsewhere", "barn_id": "barn-b", "message_id": mid, "user_id": "far-owner",
                                           "name": "Far-Owner", "role": "horse_owner", "at": "2026-12-09T00:00:00+00:00",
                                           "version": 1})
        assert (await staff_list(as_("trainer-1")))[mid]["opened_by"] == []
    opened(scenario)


def test_two_opens_at_once_keep_one(opened):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        api = as_("owner-1")
        both = await asyncio.gather(open_(api, mid), open_(api, mid))
        assert sorted(r.json()["recorded"] for r in both) == [False, True]
        assert len(await opens(db)) == 1
    opened(scenario)


def test_the_store_is_indexed_for_the_views(opened):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        assert (await open_(as_("owner-1"), mid)).status_code == 200
        indexes = await db.message_opens.index_information()
        assert [tuple(part) for part in indexes["message_opens_by_message"]["key"]] == [("barn_id", 1), ("message_id", 1)]
    opened(scenario)


def test_the_screens_fixture_is_what_the_routes_return(opened):
    """One message, corrected once: owner-1 opened the first wording, mgr the second, trainer-1 sent it."""
    captured = {}

    async def scenario(db, as_, seed, audits):
        await adults(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        assert (await open_(as_("owner-1"), mid, expected_version=1)).status_code == 200
        assert (await correct(as_("trainer-1"), mid)).status_code == 200
        response = await open_(as_("mgr"), mid, expected_version=2)
        assert response.status_code == 200, response.text
        captured["opened"] = response.json()
        captured["staff_list"] = [(await staff_list(as_("trainer-1")))[mid]]
        captured["staff_conversation"] = await staff_conversation(as_("trainer-1"), mid)
        captured["participant"] = await conversation(as_("owner-1"), mid)
        assert [(r["user_id"], r["version"]) for r in captured["staff_list"][0]["opened_by"]] == [("owner-1", 1), ("mgr", 2)]
    opened(scenario)
    if os.environ.get("UPDATE_OPENED_FIXTURE"):
        FIXTURE.write_text(json.dumps(captured, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    recorded = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert set(recorded) == set(captured)
    for name, response in captured.items():
        assert shape(response) == shape(recorded[name]), name


def test_switched_off_even_an_anonymous_or_malformed_open_finds_no_route(client, isolated_app_database, monkeypatch):
    """The switch is read before sign-in and before the body, as for contact blocks, so nothing tells the route
    exists."""
    from test_participant_inbox_reads import headers, seed
    monkeypatch.setenv("COMMS_FEATURES", OFF)
    db = seed(isolated_app_database)
    owner = headers("owner", "horse_owner")
    assert client.post("/api/messages/m-1/opened").status_code == 404
    assert client.post("/api/messages/m-1/opened", json={"expected_version": 1}).status_code == 404
    assert client.post("/api/messages/m-1/opened", headers=owner, json={"expected_version": 0}).status_code == 404
    assert client.post("/api/messages/m-1/opened", headers=owner, json={"expected_version": "x"}).status_code == 404
    assert client.post("/api/messages/m-1/opened", headers={**owner, "Content-Type": "application/json"},
                       content=b"{not json").status_code == 404
    # The shared app database keeps its collections between tests, so count what's in it (CodeRabbit on #1913).
    assert db.message_opens.count_documents({}) == 0


def test_switched_on_a_malformed_open_is_refused_and_nothing_is_kept(opened):
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        api = as_("owner-1")
        for body in ({"expected_version": 0}, {"expected_version": "x"}, {"expected_version": True}, [1], "x"):
            assert (await api.post(f"/api/messages/{mid}/opened", json=body)).status_code == 422, body
        bad = await api.post(f"/api/messages/{mid}/opened", content=b"{not json", headers={"Content-Type": "application/json"})
        assert bad.status_code == 422
        assert await opens(db) == []
        assert (await api.post(f"/api/messages/{mid}/opened", json={})).json()["recorded"] is True
    opened(scenario)


def test_opens_that_cant_be_read_leave_the_views_working(opened, monkeypatch):
    """With the switch on, a store failure reading opens must not take the inbox down: the views carry no opened_by,
    so they show no line and post nothing, as with the switch off."""
    async def scenario(db, as_, seed, audits):
        from pymongo.errors import PyMongoError
        from core import message_opens
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        assert (await open_(as_("owner-1"), mid)).status_code == 200

        async def unreadable(*args, **kwargs):
            raise PyMongoError("store unavailable")
        monkeypatch.setattr(message_opens, "_kept", unreadable)
        assert "opened_by" not in (await staff_list(as_("trainer-1")))[mid]
        assert "opened_by" not in (await staff_conversation(as_("trainer-1"), mid))["messages"][0]
        shown = await conversation(as_("owner-1"), mid)
        assert shown["messages"][0]["opened"] is False and shown["capabilities"]["record_open"] is True
    opened(scenario)


def test_the_participant_view_says_whether_the_reader_opened_this_wording(opened, monkeypatch):
    """So a view posts only what it hasn't, and a second visit posts nothing."""
    async def scenario(db, as_, seed, audits):
        await adults(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        assert (await conversation(as_("owner-1"), mid))["messages"][0]["opened"] is False
        assert (await open_(as_("mgr"), mid)).status_code == 200      # someone else's open isn't the reader's
        assert (await conversation(as_("owner-1"), mid))["messages"][0]["opened"] is False
        assert (await open_(as_("owner-1"), mid)).status_code == 200
        before = await conversation(as_("owner-1"), mid)
        assert before["messages"][0]["opened"] is True
        assert (await correct(as_("trainer-1"), mid)).status_code == 200
        assert (await conversation(as_("owner-1"), mid))["messages"][0]["opened"] is False
        assert (await open_(as_("owner-1"), mid, expected_version=2)).status_code == 200
        assert (await conversation(as_("owner-1"), mid))["messages"][0]["opened"] is True
        monkeypatch.setenv("COMMS_FEATURES", OFF)
        assert "opened" not in (await conversation(as_("owner-1"), mid))["messages"][0]
    opened(scenario)


def test_the_server_mounts_the_route_switched_and_gated(client, isolated_app_database, monkeypatch):
    """Switched on, the real app reaches the route through the facility gate: a reader's open is kept, and an
    anonymous one is refused by sign-in."""
    from test_participant_inbox_reads import headers, row, seed
    monkeypatch.setenv("COMMS_FEATURES", ON)
    db = seed(isolated_app_database)
    db.messages.insert_one(row("m-open", "owner"))
    assert client.post("/api/messages/m-open/opened").status_code == 401
    answer = client.post("/api/messages/m-open/opened", headers=headers("owner", "horse_owner"), json={"expected_version": 1})
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"message_id": "m-open", "version": 1, "recorded": True}
    assert [r["user_id"] for r in db.message_opens.find({}, {"_id": 0})] == ["owner"]


def test_replies_in_the_participant_view_say_whether_the_reader_opened_them(client, isolated_app_database, monkeypatch):
    """The conversation view reads the reader's opens for every message it shows, its replies too, in one query."""
    from core import message_opens
    from test_participant_inbox_reads import BARN, headers, seed
    from test_participant_replies import payload, url
    monkeypatch.setenv("COMMS_FEATURES", ON)
    db = seed(isolated_app_database)
    owner = headers("owner", "horse_owner")
    sent = client.post(url() + "/replies", headers=owner, json=payload(client))
    assert sent.status_code == 201, sent.text
    child = sent.json()["result"]["id"]

    def shown():
        view = client.get(url(), headers=owner)
        assert view.status_code == 200, view.text
        return [(m["id"], m["opened"]) for m in view.json()["messages"]]
    assert shown() == [("incoming-owner", False), (child, False)]
    db.message_opens.insert_one({"_id": message_opens._key(BARN, child, "owner", 1), "barn_id": BARN, "message_id": child,
                                 "user_id": "owner", "name": "Owner", "role": "horse_owner", "at": "2026-12-09T00:00:00+00:00",
                                 "version": 1})
    assert shown() == [("incoming-owner", False), (child, True)]
    assert client.post("/api/messages/incoming-owner/opened", headers=owner, json={}).json()["recorded"] is True
    assert shown() == [("incoming-owner", True), (child, True)]
    # The list of conversations reads no opens and says nothing about them.
    listed = client.get("/api/messages/inbox", headers=owner).json()["items"][0]
    assert "record_open" not in listed["capabilities"] and all("opened" not in m for m in listed["messages"])


@pytest.mark.parametrize("on", [False, True], ids=["off", "on"])
def test_a_method_the_route_doesnt_take_is_not_found(client, isolated_app_database, monkeypatch, on):
    """No 405 naming POST, so a switched-off route says nothing about itself, as for contact blocks."""
    from test_participant_inbox_reads import headers, seed
    monkeypatch.setenv("COMMS_FEATURES", ON if on else OFF)
    seed(isolated_app_database)
    # Switched on, sign-in comes first, as everywhere behind the facility gate; switched off, nothing does.
    for method in ("GET", "PUT", "PATCH", "DELETE", "FOO"):
        for who in ([headers("owner", "horse_owner")] if on else [{}, headers("owner", "horse_owner")]):
            answer = client.request(method, "/api/messages/m-1/opened", headers=who)
            assert answer.status_code == 404, (method, who, answer.status_code, answer.headers.get("allow"))


def test_switched_off_a_trailing_slash_or_more_path_finds_nothing_either(client, isolated_app_database, monkeypatch):
    """No redirect to the route, and nothing beyond it is claimed: as for contact blocks."""
    from test_participant_inbox_reads import headers, seed
    monkeypatch.setenv("COMMS_FEATURES", OFF)
    seed(isolated_app_database)
    for path in ("/api/messages/m-1/opened/", "/api/messages/m-1/opened/x", "/api/messages/m-1/opened/x/y"):
        for method in ("GET", "POST", "DELETE"):
            for who in ({}, headers("owner", "horse_owner")):
                answer = client.request(method, path, headers=who, follow_redirects=False)
                assert answer.status_code == 404, (path, method, who, answer.status_code, answer.headers.get("location"))


def test_switched_off_the_answer_is_the_same_as_for_a_path_that_isnt_there(client, isolated_app_database, monkeypatch):
    from test_participant_inbox_reads import headers, seed
    monkeypatch.setenv("COMMS_FEATURES", OFF)
    seed(isolated_app_database)
    for who in ({}, headers("owner", "horse_owner")):
        dormant = client.post("/api/messages/m-1/opened", headers=who)
        absent = client.post("/api/messages/m-1/nothing-here", headers=who)
        assert (dormant.status_code, dormant.json()) == (absent.status_code, absent.json())
        assert [name for name in dormant.headers if name not in ("date", "x-request-id")] == \
            [name for name in absent.headers if name not in ("date", "x-request-id")]


def test_only_barn_staff_see_who_opened_in_the_message_list(opened):
    """A participant may call GET /messages directly. Opens are recorded just by reading, so who opened what is for barn
    staff, as the staff conversation view is, never for another reader (CodeRabbit on #1913)."""
    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1", participant_user_ids=["owner-1"])
        assert (await open_(as_("mgr"), mid)).status_code == 200
        assert [r["user_id"] for r in (await staff_list(as_("trainer-1")))[mid]["opened_by"]] == ["mgr"]
        for reader in ("owner-1", "aunt-1"):
            listed = await as_(reader).get("/api/messages")
            assert listed.status_code == 200, listed.text
            assert all("opened_by" not in row for row in listed.json()), reader
        assert [r["id"] for r in (await as_("owner-1").get("/api/messages")).json()] == [mid]
    opened(scenario)

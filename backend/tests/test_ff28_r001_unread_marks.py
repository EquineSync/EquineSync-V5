"""FF-28-R001 Unread, section 2 of #1701 comment 7667143793, before Unread is switched on anywhere with message history.

* Mark all as read: POST /messages/unread/mark-all-read keeps one time per reader and barn (the server's time of the
  click, moved only forward). A message whose current wording was sent at or before it is not unread: its created_at,
  or its corrected_at once corrected, so a correction made after the mark is unread again. It records no open and
  changes no message.
* The participant list reads a page's replies, and its opens, once each (and the mark once), not per conversation.
* The staff Unread read is served by an index on who a message names, built on the first Unread read.

Run on a real MongoDB through the real app.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from pymongo.errors import PyMongoError

from core import message_opens, message_unread
from test_participant_inbox_reads import BARN, headers, membership, row
from test_ff28_r001_unread import OWNER, TRAINER, db, ids, inbox, open_, run, staff  # noqa: F401 (db: the fixture)

RIDER = ("rider", "rider")
MANAGER = ("manager", "barn_manager")
MARK = "/api/messages/unread/mark-all-read"
NOW = "2026-12-13T12:00:00+00:00"
NAMED_BY = ("to_user_id", "participant_user_ids", "guardian_user_ids")


PARTICIPANTS = {"horse_owner", "rider", "parent"}


def read_at(client, actor=OWNER):
    """When the reader's Unread list was read, as that list says it (review 1: a mark covers only what that read could
    show): the participant inbox in its body, the staff list in a header."""
    if actor[1] in PARTICIPANTS:
        return inbox(client, actor, view="unread")["unread_as_of"]
    response = client.get("/api/messages", headers=headers(*actor), params={"view": "unread"})
    assert response.status_code == 200, response.text
    return response.headers["x-unread-as-of"]


def mark_all(client, actor=OWNER, as_of=None):
    response = client.post(MARK, headers=headers(*actor), json={"as_of": as_of or read_at(client, actor)})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store, private"
    return response.json()["marked_through"]


def shifted(value, **delta):
    return (datetime.fromisoformat(value) + timedelta(**delta)).isoformat()


def keep_mark(db, user_id, through, barn=BARN):
    db.message_read_marks.insert_one({"_id": message_unread.mark_key(barn, user_id), "barn_id": barn,
                                      "user_id": user_id, "through": through})


def manager(db):
    db.users.insert_one({"id": "manager", "barn_id": BARN, "role": "barn_manager", "full_name": "Manager",
                         "email": "manager@example.invalid", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    membership(db, "manager", "barn_manager")


# --- Mark all as read -------------------------------------------------------------------------------------------------

def test_mark_all_as_read_takes_everything_sent_so_far_out_of_unread_for_that_reader_only(client, db):
    assert ids(inbox(client, view="unread")) == ["incoming-owner"]
    assert ids(inbox(client, RIDER, view="unread")) == ["incoming-rider"]
    before = list(db.messages.find({}, {"_id": 0}).sort("id"))
    mark_all(client)
    after = inbox(client, view="unread")
    assert after["items"] == [] and after["state"] == "empty" and after["next_cursor"] is None
    assert ids(inbox(client, RIDER, view="unread")) == ["incoming-rider"]
    # All still lists it; no open is recorded and no message changes.
    assert "incoming-owner" in ids(inbox(client))
    assert db.message_opens.count_documents({}) == 0
    assert list(db.messages.find({}, {"_id": 0}).sort("id")) == before
    assert [{k: v for k, v in kept.items() if k != "through"} for kept in db.message_read_marks.find()] == [
        {"_id": message_unread.mark_key(BARN, "owner"), "barn_id": BARN, "user_id": "owner"}]


def test_a_message_sent_after_the_mark_is_unread_and_one_sent_at_it_is_not(client, db):
    through = mark_all(client)
    db.messages.insert_many([row("after", "owner", created_at=shifted(through, microseconds=1)),
                             row("at", "owner", created_at=through),
                             row("at-in-z", "owner", created_at=through.replace("+00:00", "Z"))])
    assert ids(inbox(client, view="unread")) == ["after"]


def test_a_correction_made_after_the_mark_is_unread_again_until_its_new_wording_is_opened(client, db):
    through = mark_all(client)
    db.messages.insert_many([
        row("fixed-after", "owner", created_at="2026-10-01T09:00:00+00:00", correction_version=2,
            corrected_at=shifted(through, seconds=1)),
        row("fixed-before", "owner", created_at="2026-10-01T09:01:00+00:00", correction_version=2,
            corrected_at=shifted(through, seconds=-1)),
    ])
    assert ids(inbox(client, view="unread")) == ["fixed-after"]
    open_(client, "fixed-after")
    assert ids(inbox(client, view="unread")) == []


def test_the_mark_only_moves_forward(client, db):
    later = "2099-01-01T00:00:00.000000+00:00"
    keep_mark(db, "owner", later)
    assert mark_all(client) == later
    assert db.message_read_marks.find_one({"_id": message_unread.mark_key(BARN, "owner")})["through"] == later
    db.messages.insert_one(row("still-covered", "owner", created_at="2098-12-31T23:59:59+00:00"))
    assert ids(inbox(client, view="unread")) == []


def test_a_second_mark_moves_the_time_on(client, db):
    keep_mark(db, "owner", "2026-01-01T00:00:00.000000+00:00")
    db.messages.insert_one(row("newer", "owner", created_at="2026-10-01T09:00:00+00:00"))
    assert set(ids(inbox(client, view="unread"))) == {"newer", "incoming-owner"}
    through = mark_all(client)
    assert through > "2026-10-01T09:00:00"
    assert ids(inbox(client, view="unread")) == []


def test_a_mark_is_kept_per_reader_and_barn(client, db):
    keep_mark(db, "owner", "2099-01-01T00:00:00.000000+00:00", barn="other-barn")
    keep_mark(db, "rider", "2099-01-01T00:00:00.000000+00:00")
    assert ids(inbox(client, view="unread")) == ["incoming-owner"]
    assert ids(inbox(client, RIDER, view="unread")) == []


def test_a_message_whose_time_cant_be_read_is_taken_out_by_the_mark(client, db):
    db.messages.insert_one({**row("timeless", "trainer", from_user_id="owner"), "created_at": None})
    assert "timeless" in staff(client, view="unread")
    mark_all(client, TRAINER)
    assert staff(client, view="unread") == []


def test_staff_mark_all_as_read(client, db):
    db.messages.insert_one(row("to-trainer", "trainer", from_user_id="owner", created_at="2026-10-04T09:00:00+00:00"))
    assert staff(client, view="unread") == ["to-trainer"]
    through = mark_all(client, TRAINER)
    assert staff(client, view="unread") == []
    db.messages.insert_one(row("newer", "trainer", from_user_id="owner", created_at=shifted(through, seconds=1)))
    assert staff(client, view="unread") == ["newer"]
    # The trainer's mark is not the owner's.
    assert ids(inbox(client, view="unread")) == ["incoming-owner"]


@pytest.mark.parametrize("switches", ["", "messages_navigation", "opened_state"])
def test_mark_all_as_read_is_not_found_unless_both_switches_are_on(client, db, monkeypatch, switches):
    monkeypatch.setenv("COMMS_FEATURES", switches)
    for actor in (OWNER, TRAINER):
        assert client.post(MARK, headers=headers(*actor), json={"as_of": NOW}).status_code == 404
    # Off, nothing there answers but 404: not signed in, another method, or a facility that is unavailable (review 1),
    # or a body that isn't JSON (review 2: the body is read after the switch).
    assert client.post(MARK, json={"as_of": NOW}).status_code == 404
    for actor_headers in ({}, headers(*OWNER)):
        bad = client.post(MARK, content=b"{", headers={**actor_headers, "Content-Type": "application/json"})
        assert bad.status_code == 404, bad.text
    assert client.get(MARK, headers=headers(*OWNER)).status_code == 404
    db.barns.update_one({"id": BARN}, {"$set": {"status": "disabled"}})
    assert client.post(MARK, headers=headers(*OWNER), json={"as_of": NOW}).status_code == 404
    assert db.message_read_marks.count_documents({}) == 0


def test_only_someone_who_reads_messages_can_mark_them(client, db):
    db.users.insert_one({"id": "farrier", "barn_id": BARN, "role": "farrier", "full_name": "Farrier",
                         "email": "farrier@example.invalid", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    membership(db, "farrier", "farrier")
    assert client.post(MARK, headers=headers("farrier", "farrier"), json={"as_of": NOW}).status_code == 403
    assert db.message_read_marks.count_documents({}) == 0


def test_a_participant_with_no_facility_is_told_to_choose_one(client, db):
    db.users.update_one({"id": "owner"}, {"$set": {"workspace": "private", "barn_id": "personal-owner"}})
    db.account_memberships.delete_many({"user_id": "owner"})
    db.account_memberships.insert_one({"id": "private-owner", "user_id": "owner", "account_id": "personal-owner",
                                       "account_type": "individual_owner", "barn_id": None, "role": "horse_owner",
                                       "membership_status": "active"})
    response = client.post(MARK, headers={"Authorization": headers(*OWNER)["Authorization"]}, json={"as_of": NOW})
    assert response.status_code == 409, response.text
    assert db.message_read_marks.count_documents({}) == 0


def test_a_mark_that_cant_be_kept_is_said(client, db, monkeypatch):
    async def broken(*_args, **_kwargs):
        raise PyMongoError("synthetic")
    monkeypatch.setattr(message_unread, "_keep_mark", broken)
    response = client.post(MARK, headers=headers(*OWNER), json={"as_of": NOW})
    assert response.status_code == 503
    assert response.json()["detail"] == "Messages couldn't be marked as read. Try again."
    assert ids(inbox(client, view="unread")) == ["incoming-owner"]


def test_a_mark_that_cant_be_read_is_said_never_nothing_unread(client, db, monkeypatch):
    async def broken(*_args, **_kwargs):
        raise PyMongoError("synthetic")
    monkeypatch.setattr(message_unread, "_read_mark", broken)
    assert client.get("/api/messages/inbox", headers=headers(*OWNER), params={"view": "unread"}).status_code == 503
    assert client.get("/api/messages", headers=headers(*TRAINER), params={"view": "unread"}).status_code == 503


# --- the participant list: a page's replies and opens, read once each ---------------------------------------------------

def test_a_page_of_the_participant_list_reads_its_replies_and_opens_once_each(client, db, monkeypatch):
    db.messages.insert_many([row(f"c{n:02d}", "owner", created_at=f"2026-10-06T09:{n:02d}:00+00:00") for n in range(30)])
    calls = {"_opened": 0, "_replies": 0, "_read_mark": 0}
    for name in calls:
        real = getattr(message_unread, name)

        async def counted(*args, _real=real, _name=name, **kwargs):
            calls[_name] += 1
            return await _real(*args, **kwargs)
        monkeypatch.setattr(message_unread, name, counted)
    assert len(ids(inbox(client, view="unread", limit=50))) == 31
    assert calls == {"_opened": 1, "_replies": 1, "_read_mark": 1}


def test_a_conversation_is_kept_for_its_own_unread_reply_and_never_for_another_conversations(db, mongo_url):
    roots = [{"id": "quiet", "barn_id": BARN, "from_user_id": "trainer", "to_user_id": "owner"},
             {"id": "busy", "barn_id": BARN, "from_user_id": "trainer", "to_user_id": "owner"}]
    reply = {"barn_id": BARN, "participant_reply_v1": True, "from_user_id": "trainer", "to_user_id": "owner"}
    db.messages.insert_many([dict(root) for root in roots] + [{**reply, "id": "reply-busy", "inbox_root_id": "busy"},
                                                              {**reply, "id": "reply-away", "inbox_root_id": "away"}])
    db.message_opens.insert_many([{"_id": message_opens._key(BARN, mid, "owner", 1)} for mid in ("quiet", "busy")])
    found = run(mongo_url, db, lambda adb: message_unread.unread_conversations(adb, BARN, "owner", roots))
    assert found == {"busy"}


def test_a_page_with_nothing_on_it_reads_nothing(db, mongo_url, monkeypatch):
    async def broken(*_args, **_kwargs):
        raise AssertionError("read")
    for name in ("_opened", "_replies", "_read_mark"):
        monkeypatch.setattr(message_unread, name, broken)
    assert run(mongo_url, db, lambda adb: message_unread.unread_conversations(adb, BARN, "owner", [])) == set()


# --- the staff read's index ---------------------------------------------------------------------------------------------

def wait_for_indexes(db, count, seconds=10):
    """The named indexes, once `count` of them exist: they are built in the background."""
    import time
    deadline = time.monotonic() + seconds
    while True:
        built = [info for name, info in db.messages.index_information().items()
                 if name != "_id_" and any(field in NAMED_BY for field, _ in info["key"])]
        if len(built) >= count or time.monotonic() > deadline:
            return built
        time.sleep(0.05)


def wait_until_built(db, seconds=15):
    """Until the background build has finished every index (a build still running can be listed already)."""
    import time
    deadline = time.monotonic() + seconds
    while db.name not in message_unread._indexed:
        assert time.monotonic() < deadline, "the Unread indexes weren't built"
        time.sleep(0.05)


def unread_indexes(db):
    """The names of the indexes on messages whose keys are one of Unread's (message_unread.INDEXES). Other features
    index messages too (core/provider_dormancy on from_user_id, say), so only these are counted."""
    wanted = {tuple((field, int(direction)) for field, direction in keys) for keys in message_unread.INDEXES}
    return {name for name, info in db.messages.index_information().items()
            if tuple((field, int(direction)) for field, direction in info["key"]) in wanted}


def _drop_named_indexes(db, monkeypatch):
    for name, info in db.messages.index_information().items():
        if name != "_id_" and any(field in NAMED_BY for field, _ in info["key"]):
            db.messages.drop_index(name)
    monkeypatch.setattr(message_unread, "_indexed", set())
    monkeypatch.setattr(message_unread, "_building", {})
    monkeypatch.setattr(message_unread, "_failed_at", {})


@pytest.mark.parametrize("actor", [MANAGER, TRAINER])
def test_the_staff_unread_read_is_served_by_an_index_on_who_a_message_names(client, db, monkeypatch, actor):
    _drop_named_indexes(db, monkeypatch)
    manager(db)
    uid = actor[0]
    db.messages.insert_many([row(f"bulk-{n:04d}", "peer", from_user_id="owner", visibility="all",
                                 created_at=f"2026-10-08T{n // 60 % 24:02d}:{n % 60:02d}:00+00:00") for n in range(400)])
    named = [row(f"named-{n}", uid, from_user_id="owner", created_at=f"2026-10-09T09:0{n}:00+00:00") for n in range(5)]
    db.messages.insert_many(named)
    seen = {}
    real = message_unread.staff_unread_rows

    async def capture(adb, query, *args):
        seen["query"] = query
        return await real(adb, query, *args)
    monkeypatch.setattr(message_unread, "staff_unread_rows", capture)
    assert sorted(staff(client, actor, view="unread")) == sorted(r["id"] for r in named)
    wait_until_built(db)
    plan = db.messages.find(seen["query"], {**message_unread.FIELDS}).sort([("created_at", -1)]) \
        .limit(message_unread.SCAN).explain()
    assert "COLLSCAN" not in json.dumps(plan["queryPlanner"]["winningPlan"], default=str)
    assert plan["executionStats"]["totalDocsExamined"] <= 2 * len(named)
    # No plan the planner could pick reads the barn's every row: each index scan, winning or not, is bounded on the
    # field that names the reader (review 1; a plan cached or picked by chance can't scan the whole barn).
    def scans(stage):
        if isinstance(stage, dict):
            if stage.get("stage") == "IXSCAN":
                yield stage
            for value in stage.values():
                yield from scans(value)
        elif isinstance(stage, list):
            for value in stage:
                yield from scans(value)
    candidates = [plan["queryPlanner"]["winningPlan"], *plan["queryPlanner"].get("rejectedPlans", [])]
    for scan in (s for c in candidates for s in scans(c)):
        bounds = scan["indexBounds"]
        named_field = next(f for f in bounds if f in NAMED_BY)
        assert bounds[named_field] != ["[MinKey, MaxKey]"], scan


def test_nothing_is_built_until_an_unread_read_and_an_index_already_on_those_keys_is_kept(client, db, monkeypatch):
    _drop_named_indexes(db, monkeypatch)
    staff(client)
    inbox(client, view="unread")
    assert unread_indexes(db) == set()
    assert message_unread._building == {}   # no build started either, finished or not (CodeRabbit on #1978)
    db.messages.create_index([("barn_id", 1), ("to_user_id", 1), ("created_at", -1)], name="made_by_hand")
    staff(client, view="unread")
    wait_until_built(db)
    names = unread_indexes(db)
    assert "made_by_hand" in names and len(names) == len(message_unread.INDEXES)


def test_an_index_that_cant_be_built_never_takes_unread_down(client, db, monkeypatch):
    _drop_named_indexes(db, monkeypatch)

    async def broken(*_args, **_kwargs):
        raise PyMongoError("synthetic")
    monkeypatch.setattr(message_unread, "_ensure_index_on_keys", broken)
    db.messages.insert_one(row("to-trainer", "trainer", from_user_id="owner", created_at="2026-10-04T09:00:00+00:00"))
    assert staff(client, view="unread") == ["to-trainer"]
    import time
    time.sleep(0.3)                                  # the build runs beside the read
    assert message_unread._indexed == set()          # not built, so the next Unread read tries again


# --- review 1 ---------------------------------------------------------------------------------------------------------

def test_a_message_that_lands_after_the_list_was_read_is_still_unread_after_marking(client, db):
    as_of = read_at(client)
    db.messages.insert_one(row("late", "owner", created_at=datetime.now(timezone.utc).isoformat()))
    mark_all(client, as_of=as_of)
    assert ids(inbox(client, view="unread")) == ["late"]


def test_on_the_staff_list_too_a_message_after_its_read_is_still_unread(client, db):
    as_of = read_at(client, TRAINER)
    db.messages.insert_one(row("late", "trainer", from_user_id="owner", created_at=datetime.now(timezone.utc).isoformat()))
    mark_all(client, TRAINER, as_of=as_of)
    assert staff(client, view="unread") == ["late"]


def test_a_read_time_later_than_now_is_kept_as_now(client, db):
    through = mark_all(client, as_of="2099-01-01T00:00:00+00:00")
    assert through < "2099" and datetime.fromisoformat(through) <= datetime.now(timezone.utc)


@pytest.mark.parametrize("body", [{}, {"as_of": None}, {"as_of": "yesterday"}, {"as_of": 5}, {"as_of": "x" * 100}])
def test_a_mark_names_when_its_list_was_read_or_is_refused(client, db, body):
    response = client.post(MARK, headers=headers(*OWNER), json=body)
    assert response.status_code == 422, response.text
    assert db.message_read_marks.count_documents({}) == 0


def test_the_lists_say_when_they_were_read_only_when_read_as_unread(client, db):
    before = datetime.now(timezone.utc)
    shown = datetime.fromisoformat(inbox(client, view="unread")["unread_as_of"])
    assert before <= shown <= datetime.now(timezone.utc)
    assert "unread_as_of" not in inbox(client)
    plain = client.get("/api/messages", headers=headers(*TRAINER))
    assert "x-unread-as-of" not in plain.headers


def test_the_read_time_header_is_one_a_browser_on_another_origin_can_read(client, db):
    from server import app
    from starlette.middleware.cors import CORSMiddleware
    [cors] = [m for m in app.user_middleware if m.cls is CORSMiddleware]
    assert "X-Unread-As-Of" in cors.kwargs["expose_headers"]


def test_after_a_mark_a_long_history_reads_as_nothing_unread_not_check_older(client, db):
    db.messages.insert_many([row(f"old-{n:03d}", "owner", created_at=f"2026-09-{1 + n // 60:02d}T{n % 24:02d}:{n % 60:02d}:00+00:00")
                             for n in range(250)])
    mark_all(client)
    body = inbox(client, view="unread")
    assert body["items"] == [] and body["state"] == "empty" and body["next_cursor"] is None
    db.messages.insert_one(row("new", "owner", created_at=datetime.now(timezone.utc).isoformat()))
    body = inbox(client, view="unread")
    assert ids(body) == ["new"] and body["next_cursor"] is None


def test_after_a_mark_an_old_conversation_with_a_new_correction_or_reply_still_shows(client, db, mongo_url):
    db.messages.insert_many([row(f"old-{n:03d}", "owner", created_at=f"2026-09-01T{n // 60:02d}:{n % 60:02d}:00+00:00")
                             for n in range(150)])
    through = mark_all(client)
    db.messages.update_one({"id": "old-003"}, {"$set": {"correction_version": 2, "corrected_at": shifted(through, seconds=1)}})
    assert ids(inbox(client, view="unread")) == ["old-003"]


def test_a_mark_is_read_for_the_staff_lists_own_barn(client, db):
    db.messages.insert_one(row("to-trainer", "trainer", from_user_id="owner", created_at="2026-10-04T09:00:00+00:00"))
    keep_mark(db, "trainer", "2099-01-01T00:00:00.000000+00:00", barn="other-barn")
    assert staff(client, view="unread") == ["to-trainer"]
    keep_mark(db, "trainer", "2099-01-01T00:00:00.000000+00:00")
    assert staff(client, view="unread") == []


def test_an_unread_read_never_waits_for_the_index_to_be_built(client, db, monkeypatch):
    import time
    _drop_named_indexes(db, monkeypatch)

    async def slow(*_args, **_kwargs):
        import asyncio
        await asyncio.sleep(3)
    monkeypatch.setattr(message_unread, "_ensure_index_on_keys", slow)
    db.messages.insert_one(row("to-trainer", "trainer", from_user_id="owner", created_at="2026-10-04T09:00:00+00:00"))
    started = time.monotonic()
    assert staff(client, view="unread") == ["to-trainer"]
    assert time.monotonic() - started < 2


def test_one_index_that_cant_be_built_never_stops_the_others(client, db, monkeypatch):
    _drop_named_indexes(db, monkeypatch)
    real = message_unread._ensure_index_on_keys

    async def first_fails(collection, keys):
        if keys[1][0] == "to_user_id":
            raise PyMongoError("synthetic")
        await real(collection, keys)
    monkeypatch.setattr(message_unread, "_ensure_index_on_keys", first_fails)
    staff(client, view="unread")
    built = wait_for_indexes(db, 2)
    assert {next(f for f, _ in info["key"] if f in NAMED_BY) for info in built} == {"participant_user_ids", "guardian_user_ids"}


# --- review 2 ---------------------------------------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def builds_end_with_their_test(monkeypatch):
    """A background index build started by a test never runs on into the next one. It takes monkeypatch so it is torn
    down first, while the test's own build table is still in place (review 3)."""
    yield
    import time
    for task in list(message_unread._building.values()):
        if not task.done():
            task.get_loop().call_soon_threadsafe(task.cancel)
    deadline = time.monotonic() + 10
    while any(not t.done() for t in message_unread._building.values()) and time.monotonic() < deadline:
        time.sleep(0.02)


def test_with_the_switches_on_a_body_is_read_only_after_sign_in(client, db):
    bad = client.post(MARK, content=b"{", headers={"Content-Type": "application/json"})
    assert bad.status_code == 401, bad.text
    refused = client.post(MARK, content=b"{", headers={**headers(*OWNER), "Content-Type": "application/json"})
    assert refused.status_code == 422, refused.text
    assert db.message_read_marks.count_documents({}) == 0


@pytest.mark.parametrize("as_of", ["9999-12-31T23:00:00-05:00", "0001-01-01T00:00:00+05:00"])
def test_a_read_time_past_the_ends_of_the_calendar_is_refused_not_an_error(client, db, as_of):
    response = client.post(MARK, headers=headers(*OWNER), json={"as_of": as_of})
    assert response.status_code == 422, response.text


def candidates(mongo_url, db, mark, user_id="owner"):
    return run(mongo_url, db, lambda adb: message_unread.conversations_after(adb, BARN, user_id, datetime.fromisoformat(mark)))


def test_after_a_mark_an_old_conversation_with_a_new_reply_is_a_candidate_by_its_root(db, mongo_url):
    db.messages.insert_many([
        row("old-root", "owner", created_at="2026-09-01T09:00:00+00:00"),
        {"id": "reply-new", "barn_id": BARN, "participant_reply_v1": True, "inbox_root_id": "old-root",
         "from_user_id": "trainer", "to_user_id": "owner", "created_at": "2026-12-13T12:00:01+00:00"},
    ])
    assert candidates(mongo_url, db, "2026-12-13T12:00:00+00:00") == ["old-root"]


def test_after_a_mark_a_message_whose_time_isnt_a_string_is_a_candidate(db, mongo_url):
    db.messages.insert_one({**row("dated", "owner"), "created_at": datetime(2026, 12, 14, tzinfo=timezone.utc)})
    assert candidates(mongo_url, db, "2026-12-13T12:00:00+00:00") == ["dated"]


def test_after_a_mark_a_message_stored_with_another_offset_is_still_unread(client, db):
    keep_mark(db, "owner", "2026-12-13T02:00:00.000000+00:00")
    db.messages.insert_one(row("west", "owner", created_at="2026-12-12T21:00:01-05:00"))   # 02:00:01 UTC
    assert ids(inbox(client, view="unread")) == ["west"]


def test_past_the_candidate_limit_the_inbox_pages_as_without_a_mark(client, db, monkeypatch):
    monkeypatch.setattr(message_unread, "CANDIDATES_MAX", 2)
    keep_mark(db, "owner", "2026-01-01T00:00:00.000000+00:00")
    db.messages.insert_many([row(f"n{n}", "owner", created_at=f"2026-10-0{n + 1}T09:00:00+00:00") for n in range(3)])
    assert sorted(ids(inbox(client, view="unread"))) == ["incoming-owner", "n0", "n1", "n2"]


def test_a_build_already_running_is_never_started_again(client, db, monkeypatch):
    _drop_named_indexes(db, monkeypatch)
    calls = []

    async def slow(collection, keys):
        import asyncio
        calls.append(keys[1][0])
        await asyncio.sleep(1)
    monkeypatch.setattr(message_unread, "_ensure_index_on_keys", slow)
    staff(client, view="unread")
    staff(client, view="unread")
    import time
    time.sleep(3.5)
    assert calls == ["to_user_id", "participant_user_ids", "guardian_user_ids"]


def test_a_build_that_fails_is_tried_again_only_after_a_while(client, db, monkeypatch):
    _drop_named_indexes(db, monkeypatch)
    calls = []

    async def failing(collection, keys):
        calls.append(keys[1][0])
        raise PyMongoError("not allowed")
    monkeypatch.setattr(message_unread, "_ensure_index_on_keys", failing)
    import time
    staff(client, view="unread")
    time.sleep(0.3)
    staff(client, view="unread")
    time.sleep(0.3)
    assert len(calls) == 3   # one attempt at each, not one per read
    monkeypatch.setattr(message_unread, "RETRY_AFTER", 0)
    staff(client, view="unread")
    time.sleep(0.3)
    assert len(calls) == 6


def test_the_participant_inbox_builds_the_indexes_its_candidates_read_by(client, db, monkeypatch):
    _drop_named_indexes(db, monkeypatch)
    keep_mark(db, "owner", "2026-01-01T00:00:00.000000+00:00")
    inbox(client, view="unread")
    wait_until_built(db)


# --- review 3 ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("as_of", ["0001-01-01T05:00:00+00:00", "1999-12-31T23:59:59+00:00"])
def test_a_read_time_no_list_could_have_been_read_at_is_refused(client, db, as_of):
    response = client.post(MARK, headers=headers(*OWNER), json={"as_of": as_of})
    assert response.status_code == 422, response.text
    assert db.message_read_marks.count_documents({}) == 0


def test_a_mark_at_the_start_of_the_calendar_never_breaks_the_list(client, db):
    keep_mark(db, "owner", "0001-01-01T05:00:00.000000+00:00")
    assert ids(inbox(client, view="unread")) == ["incoming-owner"]


def test_past_the_candidate_limit_there_are_no_candidates_to_name(db, mongo_url, monkeypatch):
    monkeypatch.setattr(message_unread, "CANDIDATES_MAX", 2)
    db.messages.insert_many([row(f"n{n}", "owner", created_at=f"2026-12-14T09:0{n}:00+00:00") for n in range(3)])
    assert candidates(mongo_url, db, "2026-12-13T12:00:00+00:00") is None
    monkeypatch.setattr(message_unread, "CANDIDATES_MAX", 3)
    assert candidates(mongo_url, db, "2026-12-13T12:00:00+00:00") == ["n0", "n1", "n2"]


def test_a_body_nested_too_deep_to_read_is_refused_not_an_error(client, db):
    response = client.post(MARK, headers={**headers(*OWNER), "Content-Type": "application/json"}, content=b"[" * 100000)
    assert response.status_code == 422, response.text


# --- review 4 ---------------------------------------------------------------------------------------------------------

def test_a_read_time_at_the_floor_is_kept(client, db):
    response = client.post(MARK, headers=headers(*OWNER), json={"as_of": "2000-01-01T00:00:00+00:00"})
    assert response.status_code == 200, response.text
    assert response.json()["marked_through"] == "2000-01-01T00:00:00.000000+00:00"


def test_a_mark_on_the_second_day_of_the_calendar_still_reads_the_day_before(client, db):
    keep_mark(db, "owner", "0001-01-02T00:00:00.000000+00:00")
    db.messages.insert_one(row("first-day", "owner", created_at="0001-01-01T19:00:01-05:00"))   # 00:00:01 UTC, day 2
    assert "first-day" in ids(inbox(client, view="unread"))

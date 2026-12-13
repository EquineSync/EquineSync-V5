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
from datetime import datetime, timedelta

import pytest
from pymongo.errors import PyMongoError

from core import message_opens, message_unread
from test_participant_inbox_reads import BARN, headers, membership, row
from test_ff28_r001_unread import OWNER, TRAINER, db, ids, inbox, open_, run, staff  # noqa: F401 (db: the fixture)

RIDER = ("rider", "rider")
MANAGER = ("manager", "barn_manager")
MARK = "/api/messages/unread/mark-all-read"
NAMED_BY = ("to_user_id", "participant_user_ids", "guardian_user_ids")


def mark_all(client, actor=OWNER):
    response = client.post(MARK, headers=headers(*actor))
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
        assert client.post(MARK, headers=headers(*actor)).status_code == 404
    assert db.message_read_marks.count_documents({}) == 0


def test_only_someone_who_reads_messages_can_mark_them(client, db):
    db.users.insert_one({"id": "farrier", "barn_id": BARN, "role": "farrier", "full_name": "Farrier",
                         "email": "farrier@example.invalid", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    membership(db, "farrier", "farrier")
    assert client.post(MARK, headers=headers("farrier", "farrier")).status_code == 403
    assert db.message_read_marks.count_documents({}) == 0


def test_a_participant_with_no_facility_is_told_to_choose_one(client, db):
    db.users.update_one({"id": "owner"}, {"$set": {"workspace": "private", "barn_id": "personal-owner"}})
    db.account_memberships.delete_many({"user_id": "owner"})
    db.account_memberships.insert_one({"id": "private-owner", "user_id": "owner", "account_id": "personal-owner",
                                       "account_type": "individual_owner", "barn_id": None, "role": "horse_owner",
                                       "membership_status": "active"})
    response = client.post(MARK, headers={"Authorization": headers(*OWNER)["Authorization"]})
    assert response.status_code == 409, response.text
    assert db.message_read_marks.count_documents({}) == 0


def test_a_mark_that_cant_be_kept_is_said(client, db, monkeypatch):
    async def broken(*_args, **_kwargs):
        raise PyMongoError("synthetic")
    monkeypatch.setattr(message_unread, "_keep_mark", broken)
    response = client.post(MARK, headers=headers(*OWNER))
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

def _drop_named_indexes(db, monkeypatch):
    for name, info in db.messages.index_information().items():
        if name != "_id_" and any(field in NAMED_BY for field, _ in info["key"]):
            db.messages.drop_index(name)
    monkeypatch.setattr(message_unread, "_indexed", set())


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
    plan = db.messages.find(seen["query"], {**message_unread.FIELDS}).sort([("created_at", -1)]) \
        .limit(message_unread.SCAN).explain()
    assert "COLLSCAN" not in json.dumps(plan["queryPlanner"]["winningPlan"], default=str)
    assert plan["executionStats"]["totalDocsExamined"] <= 2 * len(named)


def test_nothing_is_built_until_an_unread_read_and_an_index_already_on_those_keys_is_kept(client, db, monkeypatch):
    _drop_named_indexes(db, monkeypatch)
    staff(client)
    inbox(client, view="unread")
    assert set(db.messages.index_information()) == {"_id_"}
    db.messages.create_index([("barn_id", 1), ("to_user_id", 1), ("created_at", -1)], name="made_by_hand")
    staff(client, view="unread")
    names = set(db.messages.index_information())
    assert "made_by_hand" in names and len(names) == 4


def test_an_index_that_cant_be_built_never_takes_unread_down(client, db, monkeypatch):
    _drop_named_indexes(db, monkeypatch)

    async def broken(*_args, **_kwargs):
        raise PyMongoError("synthetic")
    monkeypatch.setattr(message_unread, "_ensure_index_on_keys", broken)
    db.messages.insert_one(row("to-trainer", "trainer", from_user_id="owner", created_at="2026-10-04T09:00:00+00:00"))
    assert staff(client, view="unread") == ["to-trainer"]
    assert message_unread._indexed == set()

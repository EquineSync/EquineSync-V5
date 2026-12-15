"""FF-28-R001 Unread (#1701 item 13), inside COMMS_FEATURES=messages_navigation and only with opened_state on too: the
Messages each reader was sent and hasn't opened. A message is unread for a reader when it names them (to_user_id,
participant_user_ids or guardian_user_ids; core/message_notices.addressees), they didn't send it, and they have no open
of the wording shown (core/message_opens). A message to a role or the whole barn names no one, so it isn't Unread.

Participants: GET /messages/inbox?view=unread keeps a conversation whose root or any reply is unread for the reader,
filtered page by page so the cursor still moves over every row read. Staff: GET /messages?view=unread keeps the unread
rows of the staff list. Run on a real MongoDB through the real app.
"""
from __future__ import annotations

import asyncio

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core import message_opens, message_unread
from pymongo.errors import PyMongoError

from test_participant_inbox_reads import BARN, headers, membership, row, seed

OWNER, TRAINER = ("owner", "horse_owner"), ("trainer", "trainer")


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "messages_navigation,opened_state")
    return seed(isolated_app_database)


def inbox(client, actor=OWNER, **params):
    response = client.get("/api/messages/inbox", headers=headers(*actor), params=params)
    assert response.status_code == 200, response.text
    return response.json()


def staff(client, actor=TRAINER, **params):
    response = client.get("/api/messages", headers=headers(*actor), params=params)
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()]


def open_(client, mid, actor=OWNER):
    response = client.post(f"/api/messages/{mid}/opened", headers=headers(*actor), json={})
    assert response.status_code == 200, response.text


def ids(body):
    return [item["conversation_id"] for item in body["items"]]


def run(mongo_url, db, work):
    """Runs `work(async_db)` on the same test database through Motor, as the app's own code does."""
    async def go():
        motor = AsyncIOMotorClient(mongo_url)
        try:
            return await work(motor[db.name])
        finally:
            motor.close()
    return asyncio.run(go())


# --- participants ---------------------------------------------------------------------------------------------------

def test_a_conversation_sent_to_the_reader_is_unread_until_they_open_it(client, db):
    assert ids(inbox(client, view="unread")) == ["incoming-owner"]
    open_(client, "incoming-owner")
    after = inbox(client, view="unread")
    assert after["items"] == [] and after["state"] == "empty" and after["next_cursor"] is None
    # All still lists it, opened or not.
    assert "incoming-owner" in ids(inbox(client))


def test_the_readers_own_message_is_never_unread(client, db):
    db.messages.insert_one(row("outgoing-owner", "trainer", from_user_id="owner", created_at="2026-10-02T09:00:00+00:00"))
    assert "outgoing-owner" in ids(inbox(client))
    assert "outgoing-owner" not in ids(inbox(client, view="unread"))


def test_another_readers_open_is_not_this_readers(client, db):
    db.messages.insert_one(row("shared", "owner", participant_user_ids=["owner", "rider"],
                               created_at="2026-10-02T09:00:00+00:00"))
    assert "shared" in ids(inbox(client, ("rider", "rider"), view="unread"))
    open_(client, "shared", ("rider", "rider"))
    assert "shared" in ids(inbox(client, view="unread"))
    assert "shared" not in ids(inbox(client, ("rider", "rider"), view="unread"))


def test_paging_an_unread_list_moves_over_every_row_and_misses_none(client, db):
    db.messages.insert_many([row(f"m{n:02d}", "owner", created_at=f"2026-10-03T09:{n:02d}:00+00:00") for n in range(30)])
    for n in range(30):
        if n not in (2, 14, 27):
            open_(client, f"m{n:02d}")
    open_(client, "incoming-owner")
    seen, cursor, pages = [], None, 0
    while True:
        body = inbox(client, view="unread", limit=1, **({"cursor": cursor} if cursor else {}))
        seen += ids(body)
        assert body["state"] in ("loaded", "partial_page", "empty")
        pages += 1
        cursor = body["next_cursor"]
        if not cursor:
            break
        assert pages < 50
    assert seen == ["m27", "m14", "m02"]


@pytest.mark.parametrize("switches", ["", "messages_navigation", "opened_state"])
def test_unread_is_not_found_unless_both_switches_are_on(client, db, monkeypatch, switches):
    monkeypatch.setenv("COMMS_FEATURES", switches)
    response = client.get("/api/messages/inbox", headers=headers(*OWNER), params={"view": "unread"})
    assert response.status_code == 404, response.text
    # Without a view, the list is as before.
    assert client.get("/api/messages/inbox", headers=headers(*OWNER)).status_code == 200


@pytest.mark.parametrize("switches, view, status", [("", "unread", 404), ("messages_navigation,opened_state", "read", 422)])
def test_the_view_is_answered_before_a_reader_with_no_facility_is_told_to_choose_one(client, db, monkeypatch, switches, view, status):
    db.users.update_one({"id": "owner"}, {"$set": {"workspace": "private", "barn_id": "personal-owner"}})
    db.account_memberships.delete_many({"user_id": "owner"})
    db.account_memberships.insert_one({"id": "private-owner", "user_id": "owner", "account_id": "personal-owner",
                                       "account_type": "individual_owner", "barn_id": None, "role": "horse_owner",
                                       "membership_status": "active"})
    private = {"Authorization": headers(*OWNER)["Authorization"]}
    monkeypatch.setenv("COMMS_FEATURES", switches)
    assert client.get("/api/messages/inbox", headers=private, params={"view": view}).status_code == status
    # Without a view, such a reader is still told to choose a facility, as before.
    assert client.get("/api/messages/inbox", headers=private).json()["state"] == "context_required"


@pytest.mark.parametrize("field", ["participant_user_ids", "guardian_user_ids"])
def test_a_stored_row_with_a_malformed_audience_never_fails_the_inbox_read_as_unread(client, db, field):
    # A scalar where a list belongs (old data): the inbox skips such a row as it does without a view.
    db.messages.insert_one(row("malformed-owner", "owner", created_at="2026-10-20T01:00:00Z", **{field: 123}))
    assert ids(inbox(client, view="unread")) == ["incoming-owner"]


@pytest.mark.parametrize("field", ["participant_user_ids", "guardian_user_ids"])
def test_a_stored_row_with_a_malformed_audience_never_fails_staff_unread(client, db, field):
    # Staff Unread still answers, counting only what is well formed (here, to_user_id).
    db.messages.insert_one(row("malformed-trainer", "trainer", from_user_id="owner", created_at="2026-10-20T01:00:00Z",
                               **{field: 123}))
    assert staff(client, view="unread") == ["malformed-trainer"]


def test_past_a_window_of_read_conversations_a_page_says_so_and_the_next_finds_the_unread_one(client, db):
    # The page reads at most 100 rows. With 120 opened and the oldest one not, the first page has none to show yet.
    rows = [row(f"r{n:03d}", "owner", created_at=f"2026-10-05T{n // 60:02d}:{n % 60:02d}:00+00:00") for n in range(121)]
    db.messages.insert_many(rows)
    db.message_opens.insert_many([{"_id": message_opens._key(BARN, r["id"], "owner", 1)} for r in rows[1:]]
                                 + [{"_id": message_opens._key(BARN, "incoming-owner", "owner", 1)}])
    first = inbox(client, view="unread")
    assert first["items"] == [] and first["state"] == "partial_page" and first["next_cursor"]
    second = inbox(client, view="unread", cursor=first["next_cursor"])
    assert ids(second) == ["r000"]


def test_another_view_is_refused(client, db):
    assert client.get("/api/messages/inbox", headers=headers(*OWNER), params={"view": "read"}).status_code == 422


@pytest.mark.parametrize("switches", ["", "messages_navigation", "opened_state"])
def test_with_the_switches_off_another_view_is_ignored_as_before(client, db, monkeypatch, switches):
    monkeypatch.setenv("COMMS_FEATURES", switches)
    assert "incoming-owner" in ids(inbox(client, view="all"))
    assert client.get("/api/messages", headers=headers(*TRAINER), params={"view": "all"}).status_code == 200


def test_a_failed_read_of_the_opened_record_is_said_never_nothing_unread(client, db, monkeypatch):
    async def broken(*_args, **_kwargs):
        raise PyMongoError("synthetic")
    monkeypatch.setattr(message_unread, "_opened", broken)
    assert client.get("/api/messages/inbox", headers=headers(*OWNER), params={"view": "unread"}).status_code == 503
    db.messages.insert_one(row("to-trainer", "trainer", from_user_id="owner", created_at="2026-10-04T09:00:00+00:00"))
    assert client.get("/api/messages", headers=headers(*TRAINER), params={"view": "unread"}).status_code == 503


# --- staff ------------------------------------------------------------------------------------------------------------

def test_staff_unread_is_what_names_them_and_they_havent_opened(client, db):
    db.messages.insert_many([
        row("to-trainer", "trainer", from_user_id="owner", created_at="2026-10-04T09:00:00+00:00"),
        row("barn-notice", None, from_user_id="owner", visibility="all", created_at="2026-10-04T09:01:00+00:00"),
        row("from-trainer", "owner", created_at="2026-10-04T09:02:00+00:00"),
    ])
    everything = staff(client)
    assert {"to-trainer", "barn-notice", "from-trainer"} <= set(everything)
    assert staff(client, view="unread") == ["to-trainer"]
    open_(client, "to-trainer", TRAINER)
    assert staff(client, view="unread") == []


def test_an_older_message_to_staff_is_found_past_500_newer_barn_notices(client, db):
    db.messages.insert_one(row("old-direct", "trainer", from_user_id="owner", created_at="2026-01-01T00:00:00+00:00"))
    db.messages.insert_many([row(f"notice-{n}", None, from_user_id="owner", visibility="all",
                                 created_at=f"2026-11-01T{n // 60 % 24:02d}:{n % 60:02d}:{n // 1440:02d}+00:00")
                             for n in range(520)])
    assert "old-direct" not in staff(client)   # the list as before stops at 500
    assert staff(client, view="unread") == ["old-direct"]


def test_an_older_unread_message_is_found_past_500_newer_opened_ones(client, db):
    rows = [row(f"named-{n:03d}", "trainer", from_user_id="owner",
                created_at=f"2026-11-02T{n // 60 % 24:02d}:{n % 60:02d}:00+00:00") for n in range(500)]
    db.messages.insert_many(rows + [row("old-unread", "trainer", from_user_id="owner", created_at="2026-01-01T00:00:00+00:00")])
    db.message_opens.insert_many([{"_id": message_opens._key(BARN, r["id"], "trainer", 1)} for r in rows])
    assert staff(client, view="unread") == ["old-unread"]


def test_past_a_thousand_opened_rows_the_newest_500_of_600_unread_come_back_in_order(client, db):
    opened = [row(f"o{n:04d}", "trainer", from_user_id="owner", created_at=f"2026-11-03T{n // 60 % 24:02d}:{n % 60:02d}:{n // 1440:02d}+00:00")
              for n in range(1100)]
    unread = [row(f"u{n:03d}", "trainer", from_user_id="owner", created_at=f"2026-10-0{1 + n // 200}T{n // 60 % 24:02d}:{n % 60:02d}:00+00:00")
              for n in range(600)]
    db.messages.insert_many(opened + unread)
    db.message_opens.insert_many([{"_id": message_opens._key(BARN, r["id"], "trainer", 1)} for r in opened])
    newest = [r["id"] for r in sorted(unread, key=lambda r: r["created_at"], reverse=True)][:500]
    assert staff(client, view="unread") == newest


def test_barn_management_sees_every_message_but_only_what_names_them_is_unread(client, db):
    db.users.insert_one({"id": "manager", "barn_id": BARN, "role": "barn_manager", "full_name": "Manager",
                         "email": "manager@example.invalid", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    membership(db, "manager", "barn_manager")
    db.messages.insert_many([
        row("to-manager", "manager", from_user_id="owner", created_at="2026-10-04T09:00:00+00:00"),
        row("to-someone-else", "trainer", from_user_id="owner", created_at="2026-10-04T09:01:00+00:00"),
    ])
    manager = ("manager", "barn_manager")
    assert {"to-manager", "to-someone-else"} <= set(staff(client, manager))
    assert staff(client, manager, view="unread") == ["to-manager"]


@pytest.mark.parametrize("switches", ["", "messages_navigation", "opened_state"])
def test_staff_unread_is_not_found_unless_both_switches_are_on(client, db, monkeypatch, switches):
    monkeypatch.setenv("COMMS_FEATURES", switches)
    assert client.get("/api/messages", headers=headers(*TRAINER), params={"view": "unread"}).status_code == 404
    assert client.get("/api/messages", headers=headers(*TRAINER)).status_code == 200


def test_staff_another_view_is_refused(client, db):
    assert client.get("/api/messages", headers=headers(*TRAINER), params={"view": "all"}).status_code == 422


# --- the rule, on raw rows ------------------------------------------------------------------------------------------

def test_a_conversation_is_unread_while_any_reply_it_shows_names_the_reader_unopened(db, mongo_url):
    root = {"id": "root", "barn_id": BARN, "from_user_id": "owner", "to_user_id": "trainer"}
    db.messages.insert_many([
        dict(root),
        {"id": "reply-1", "barn_id": BARN, "participant_reply_v1": True, "inbox_root_id": "root", "from_user_id": "rider",
         "to_user_id": "owner", "participant_user_ids": ["owner", "rider"]},
        {"id": "reply-2", "barn_id": BARN, "participant_reply_v1": True, "inbox_root_id": "root", "from_user_id": "owner",
         "to_user_id": "rider"},
    ])
    unread = lambda: run(mongo_url, db, lambda adb: message_unread.unread_conversations(adb, BARN, "owner", [root]))
    assert unread() == {"root"}
    db.message_opens.insert_one({"_id": message_opens._key(BARN, "reply-1", "owner", 1)})
    assert unread() == set()


def test_a_row_under_the_root_that_the_conversation_doesnt_show_is_not_counted(db, mongo_url):
    # participant_replies.children shows only marked replies; an unmarked row under the root is never shown.
    root = {"id": "root2", "barn_id": BARN, "from_user_id": "owner", "to_user_id": "trainer"}
    db.messages.insert_many([dict(root), {"id": "stray", "barn_id": BARN, "inbox_root_id": "root2", "from_user_id": "rider",
                                          "to_user_id": "owner"}])
    assert run(mongo_url, db, lambda adb: message_unread.unread_conversations(adb, BARN, "owner", [root])) == set()


def test_a_corrected_message_is_unread_again_until_its_new_wording_is_opened(db, mongo_url):
    db.messages.insert_one({"id": "fixed", "barn_id": BARN, "from_user_id": "trainer", "to_user_id": "owner",
                            "correction_version": 2})
    db.message_opens.insert_one({"_id": message_opens._key(BARN, "fixed", "owner", 1)})
    rows = list(db.messages.find({"id": "fixed"}, {"_id": 0}))
    unread = lambda: run(mongo_url, db, lambda adb: message_unread.unread_ids(adb, BARN, "owner", rows))
    assert unread() == {"fixed"}
    db.message_opens.insert_one({"_id": message_opens._key(BARN, "fixed", "owner", 2)})
    assert unread() == set()

"""FF-28-R001 Unread, the follow-up to section 2 (the lead, #1978 comment 7689191370): a mark covers a message only once
it was visible, never in the window between the time a write stamps and the moment it commits.

A send stamps created_at, then waits (the delivery-policy record, attachment lookups) before it inserts. A participant
reply and a send with files insert inside a transaction that commits later. A correction stamps corrected_at before its
update. An Unread list read in that window doesn't show the message (or its new wording), so a mark taken with that
list's time must not cover it. While both Unread switches are on, each write stores ``visible_at: null`` and sets it to
now once it has committed; a mark covers a row only when its visible_at is set and at or before the mark. Rows written
before this, or while the switches are off, carry no visible_at and keep the rule they had.

Run on a real MongoDB through the real app.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from pymongo.errors import PyMongoError

from core import message_unread
from test_participant_inbox_reads import BARN, headers, row
from test_ff28_r001_unread import OWNER, TRAINER, db, inbox, staff  # noqa: F401 (db: the fixture)
from test_ff28_r001_unread_marks import MANAGER, keep_mark, manager, mark_all, shifted

OFF = "opened_state"


def send(client, to="trainer", actor=MANAGER):
    response = client.post("/api/messages", headers=headers(*actor),
                           json={"to_user_id": to, "subject": "Hay", "body": "The hay is in.", "visibility": "direct"})
    assert response.status_code in (200, 201), response.text
    return response.json()


def earlier(seconds=2):
    """A stamp taken `seconds` before the write commits, as a slow send or correction takes it."""
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()


# --- a send -----------------------------------------------------------------------------------------------------------

def test_a_message_stamped_before_a_list_read_and_stored_after_it_stays_unread_after_marking(client, db, monkeypatch):
    from core import provider_messaging
    manager(db)
    stamped = earlier()
    monkeypatch.setattr(provider_messaging, "_now_iso", lambda: stamped)
    sent = send(client)
    assert sent["created_at"] == stamped
    # The trainer's Unread list was read after the stamp and before the insert, so it didn't show the message.
    mark_all(client, TRAINER, as_of=shifted(stamped, seconds=1))
    assert sent["id"] in staff(client, view="unread")


def test_a_send_marks_its_message_visible_once_stored_and_says_nothing_of_it(client, db):
    manager(db)
    before = datetime.now(timezone.utc)
    sent = send(client)
    assert "visible_at" not in sent
    stored = db.messages.find_one({"id": sent["id"]}, {"_id": 0})
    assert datetime.fromisoformat(stored["visible_at"]) >= before
    assert stored["visible_at"] >= stored["created_at"]
    # A mark taken after it was visible covers it, as before.
    mark_all(client, TRAINER)
    assert sent["id"] not in staff(client, view="unread")


def test_switched_off_a_send_carries_no_visible_time(client, db, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", OFF)
    manager(db)
    sent = send(client)
    assert "visible_at" not in db.messages.find_one({"id": sent["id"]}, {"_id": 0})


def test_a_visible_time_that_cant_be_kept_never_fails_the_send_and_the_message_stays_unread(client, db, monkeypatch):
    manager(db)

    async def down(*_args, **_kwargs):
        raise PyMongoError("synthetic")
    monkeypatch.setattr(message_unread, "_set_visible", down)
    sent = send(client)
    assert db.messages.find_one({"id": sent["id"]}, {"_id": 0})["visible_at"] is None
    mark_all(client, TRAINER)
    assert sent["id"] in staff(client, view="unread")


# --- a participant reply ------------------------------------------------------------------------------------------------

def test_a_reply_stamped_before_a_list_read_and_committed_after_it_stays_unread_after_marking(client, db, monkeypatch):
    from core import contact_blocks
    from test_participant_replies import payload, url
    real = contact_blocks.gate_send
    seen = {}

    async def read_in_the_window(*args, **kwargs):
        # Awaited inside the reply's transaction, after its stamp and before its commit: a list read now doesn't show it.
        seen.setdefault("as_of", message_unread.read_time())
        return await real(*args, **kwargs)
    monkeypatch.setattr(contact_blocks, "gate_send", read_in_the_window)
    response = client.post(url() + "/replies", headers=headers(*OWNER), json=payload(client))
    assert response.status_code == 201, response.text
    reply = response.json()["result"]["id"]
    stored = db.messages.find_one({"id": reply}, {"_id": 0})
    assert stored["created_at"] < seen["as_of"] < stored["visible_at"]
    mark_all(client, TRAINER, as_of=seen["as_of"])
    assert reply in staff(client, view="unread")


# --- a correction ---------------------------------------------------------------------------------------------------------

def test_a_correction_stamped_before_a_list_read_and_written_after_it_is_unread_after_marking(client, db, monkeypatch):
    from core import message_corrections
    monkeypatch.setenv("COMMS_FEATURES", "messages_navigation,opened_state,message_corrections")
    manager(db)
    sent = send(client)
    # The correction is stamped after the message was visible, and a list read after that stamp still showed the old
    # wording: the window is between the correction's stamp and its write.
    visible = db.messages.find_one({"id": sent["id"]}, {"_id": 0})["visible_at"]
    stamped = shifted(visible, microseconds=1)
    monkeypatch.setattr(message_corrections, "_now_iso", lambda: stamped)
    corrected = client.post(f"/api/messages/{sent['id']}/corrections", headers=headers(*MANAGER),
                            json={"body": "The hay is in the loft.", "expected_version": 1,
                                  "request_id": "correct-hay-20261214"})
    assert corrected.status_code == 200, corrected.text
    assert "visible_at" not in corrected.json()
    stored = db.messages.find_one({"id": sent["id"]}, {"_id": 0})
    assert stored["corrected_at"] == stamped and stored["visible_at"] > stamped
    # The new wording stays unread, though the mark covers the message as it was.
    mark_all(client, TRAINER, as_of=shifted(stamped, microseconds=1))
    assert sent["id"] in staff(client, view="unread")


# --- the rule --------------------------------------------------------------------------------------------------------------

def test_a_message_not_yet_marked_visible_is_never_covered_and_one_from_before_keeps_its_rule(client, db):
    now = datetime.now(timezone.utc)
    db.messages.insert_many([
        row("written-not-visible", "owner", from_user_id="trainer", created_at=shifted(now.isoformat(), days=-3),
            visible_at=None),
        row("visible-late", "owner", from_user_id="trainer", created_at=shifted(now.isoformat(), days=-3),
            visible_at=shifted(now.isoformat(), seconds=-1)),
        row("from-before", "owner", from_user_id="trainer", created_at=shifted(now.isoformat(), days=-3)),
    ])
    keep_mark(db, "owner", shifted(now.isoformat(), minutes=-1))
    unread = {item["conversation_id"] for item in inbox(client, view="unread")["items"]}
    # Not yet visible: never covered. Visible after the mark: unread, though created days before it (the inbox's
    # candidates read visible_at too). Written before visible_at existed: covered by its created_at, as before.
    assert {"written-not-visible", "visible-late"} <= unread
    assert "from-before" not in unread

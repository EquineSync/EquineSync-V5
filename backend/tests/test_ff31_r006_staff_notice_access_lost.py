"""FF-31-R006 PR 1, the staff side of test_ff31_r006_owner_notice_access_lost (founder F-4 via the lead's Q23).

A groom named on a conversation is told in the bell, then loses access: their staff membership in their home barn
ends (they leave it), their staff membership in a second barn ends, or they are taken off the conversation. With
participant_reply_notices off and on (on, an owner's reply tells them too), their bell rows keep the title and subject
they were sent with, every read the Messages pages make is refused or shows none of it, in the barn they lost and
where they are now, and nothing names the barn or its people; a groom who keeps access reads all of it.

Ending a staff membership is core/barn_staff_end, behind IDENTITY_FEATURES=barn_staff_end, so the two ending cases
use the stored data it leaves (the lead's Q6: the Identity PR that turns the switch on adds a real-path case). A home
barn's end moves the account to its own private workspace, ends its sessions (session_version) and moves the
membership mirror; a second barn's end ends the staff row there and changes nothing else.
"""
from __future__ import annotations

import pytest

from core.barn_joining import private_workspace_id
import test_ff31_r006_owner_notice_access_lost as owner_side
from test_ff31_r006_owner_notice_access_lost import (
    BARN, BARN_NAME, FILE, GUS, HAL, HOME, MANAGER, NOTICE_BODY, NOTICE_SUBJECT, OLIVE, OTHER_BODY, OTHER_SUBJECT,
    PAT, ROOT_BODY, SUBJECT, SWITCHES, TRAINER, UNADDRESSED, assert_kept, assert_refused, bell, headers, mirror,
    other_conversations, reads, reply, seed, send, take_off, told, upload)

# The owner side's fixtures: participant_reply_notices off and on, and a client that answers a server error as 500.
answering, replies_notify = owner_side.answering, owner_side.replies_notify

ENDED_AT = "2026-12-20T10:00:00+00:00"


def end_staff_rows(db, person):
    """core/barn_staff_end._finish: the person's staff rows in the barn end, kept (not the mirror of a home)."""
    db.account_memberships.update_many(
        {"user_id": person[0], "barn_id": BARN, "source": {"$ne": "users_mirror"},
         "membership_status": {"$ne": "ended"}},
        {"$set": {"membership_status": "ended", "ended_at": ENDED_AT, "ended_reason": "staff_ended_by_barn",
                  "ended_by": {"user_id": MANAGER[0], "role": MANAGER[1]}, "updated_at": ENDED_AT}})


def end_home_staff(db, mongo_url, person):
    """core/barn_staff_end.end_barn_staff_membership for home-barn staff: the account moves to its private workspace,
    its sessions end, the mirror follows it, and its staff rows in the barn end. Returns its new session_version."""
    stored = db.users.find_one({"id": person[0]}, {"_id": 0})
    db.users.update_one({"id": person[0]}, {
        "$set": {"barn_id": private_workspace_id(stored), "workspace": "private", "previous_workspace_id": BARN,
                 "staff_ended_at": ENDED_AT, "staff_ended_from_barn_id": BARN},
        "$inc": {"session_version": 1}})
    db.refresh_tokens.update_many({"user_id": person[0]}, {"$set": {"revoked": True}})
    mirror(db, mongo_url, person[0])
    end_staff_rows(db, person)
    return db.users.find_one({"id": person[0]})["session_version"]


def end_second_barn_staff(db, person):
    """The same for a member whose home is elsewhere: only their staff rows in this barn end."""
    end_staff_rows(db, person)


def staff_conversation(client, *, gus_barn=None):
    """The trainer writes to Olive with both grooms on it and a file; Olive replies. Returns the root, the reply and
    the file. A groom whose home is elsewhere reads it as a member of the barn."""
    attachment = upload(client, TRAINER)
    root = send(client, TRAINER, to_user_id=OLIVE[0], participant_user_ids=[OLIVE[0], GUS[0], HAL[0]],
                attachments=[attachment])
    opened = client.get(f"/api/messages/{root}/conversation", headers=headers(GUS, gus_barn))
    assert opened.status_code == 200 and opened.json()["messages"][0]["body"] == ROOT_BODY, opened.text
    replied = reply(client, OLIVE, root, "r6-olive-reply-0001", "Reply body 1")
    return root, [replied], attachment


def gus_senders(replies_notify):
    return [TRAINER[2], OLIVE[2]] if replies_notify else [TRAINER[2]]


def assert_staff_guard_reads(client, person, *, root, replies, attachment):
    """Someone who keeps access reads everything through the same staff reads, and the sender reads its outcomes."""
    h = headers(person)
    unread = client.get("/api/messages", headers=h, params={"view": "unread"})
    assert unread.status_code == 200 and {root, *replies} <= {m["id"] for m in unread.json()}, unread.text
    summary = client.get("/api/messages/unread-summary", headers=h)
    assert summary.status_code == 200 and summary.json()["count"] >= 2, summary.text
    assert SUBJECT in [m["subject"] for m in summary.json()["latest"]], summary.text
    listed = client.get("/api/messages", headers=h)
    assert listed.status_code == 200 and {root, *replies} <= {m["id"] for m in listed.json()}, listed.text
    for mid in [root, *replies]:
        opened = client.get(f"/api/messages/{mid}/conversation", headers=h)
        assert opened.status_code == 200, (mid, opened.text)
        assert [m["id"] for m in opened.json()["messages"]] == [root, *replies], opened.text
        assert opened.json()["messages"][0]["body"] == ROOT_BODY and FILE["filename"] in opened.text
    download = client.get(f"/api/messages/{root}/attachments/{attachment}/download", headers=h)
    assert download.status_code == 200 and download.json()["filename"] == FILE["filename"], download.text
    outcomes = client.get(f"/api/messages/{root}/outcomes", headers=headers(TRAINER))
    assert outcomes.status_code == 200 and outcomes.json()["message_id"] == root, outcomes.text
    for mid in [root, *replies]:
        assert client.post(f"/api/messages/{mid}/opened", headers=h, json={}).status_code == 200, mid
        assert client.post(f"/api/messages/{mid}/read", headers=h, json={}).status_code == 200, mid


def forbidden_after_leaving(root, replies):
    """The conversation, everything else Gus read in the barn, the barn itself and its people."""
    return [SUBJECT, ROOT_BODY, FILE["filename"], root, *replies, "Reply body 1", OTHER_SUBJECT, OTHER_BODY,
            NOTICE_SUBJECT, NOTICE_BODY, BARN, BARN_NAME, TRAINER[2], OLIVE[2], HAL[2], MANAGER[2], PAT[2]]


# --- 1. their home barn ends their staff membership (they leave it) ---------------------------------------------------

def test_a_groom_whose_home_barn_ends_their_membership_keeps_their_notices_and_reads_none_of_it(
        answering, isolated_app_database, mongo_url, replies_notify):
    client, db = answering, isolated_app_database
    seed(db, mongo_url)
    other_conversations(client)
    root, replies, attachment = staff_conversation(client)
    before = bell(client, GUS)

    version = end_home_staff(db, mongo_url, GUS)

    # Signed in again: they are in their own private workspace, with their role kept.
    assert_kept(before, bell(client, GUS, session_version=version), told(gus_senders(replies_notify), root))
    forbidden = forbidden_after_leaving(root, replies)
    for where, h in (("the session they had", headers(GUS)),
                     ("the barn they left", headers(GUS, BARN, session_version=version)),
                     ("their private workspace", headers(GUS, session_version=version))):
        assert_refused(reads(client, h, root=root, replies=replies, attachment=attachment,
                             request_id="r6-gus-never-replied"), forbidden, where=where)
    now = client.get("/api/messages/unread-summary", headers=headers(GUS, session_version=version))
    assert now.status_code == 200 and now.json()["count"] == 0 and now.json()["latest"] == [], now.text
    assert_staff_guard_reads(client, HAL, root=root, replies=replies, attachment=attachment)


# --- 2. a second barn ends their staff membership ---------------------------------------------------------------------

def test_a_groom_whose_second_barn_ends_their_membership_keeps_their_notices_and_reads_none_of_it(
        answering, isolated_app_database, mongo_url, replies_notify):
    client, db = answering, isolated_app_database
    seed(db, mongo_url, gus_home=HOME)
    other_conversations(client)
    root, replies, attachment = staff_conversation(client, gus_barn=BARN)
    before = bell(client, GUS)

    end_second_barn_staff(db, GUS)

    assert_kept(before, bell(client, GUS), told(gus_senders(replies_notify), root))
    forbidden = forbidden_after_leaving(root, replies)
    for where, barn in (("the barn that ended it", BARN), ("their home barn", None)):
        assert_refused(reads(client, headers(GUS, barn), root=root, replies=replies, attachment=attachment,
                             request_id="r6-gus-never-replied"), forbidden, where=where)
    now = client.get("/api/messages/unread-summary", headers=headers(GUS))
    assert now.status_code == 200 and now.json()["count"] == 0 and now.json()["latest"] == [], now.text
    assert_staff_guard_reads(client, HAL, root=root, replies=replies, attachment=attachment)


# --- 3. taken off the conversation ------------------------------------------------------------------------------------

def test_a_groom_taken_off_the_conversation_keeps_their_notices_and_reads_none_of_it(
        answering, isolated_app_database, mongo_url, replies_notify):
    client, db = answering, isolated_app_database
    seed(db, mongo_url)
    notice = other_conversations(client)
    root, replies, attachment = staff_conversation(client)
    before = bell(client, GUS)

    take_off(db, GUS, [root, *replies])

    assert_kept(before, bell(client, GUS), told(gus_senders(replies_notify), root))
    # Still on the barn's staff: the barn's own notice is theirs to read; this conversation and its people are not.
    forbidden = [SUBJECT, ROOT_BODY, FILE["filename"], root, *replies, "Reply body 1", TRAINER[2], OLIVE[2], HAL[2]]
    assert_refused(reads(client, headers(GUS), root=root, replies=replies, attachment=attachment,
                         request_id="r6-gus-never-replied"), forbidden, where="the same barn")
    listed = client.get("/api/messages", headers=headers(GUS))
    assert [m["id"] for m in listed.json()] == [notice], listed.text
    now = client.get("/api/messages/unread-summary", headers=headers(GUS))
    assert now.status_code == 200 and now.json()["count"] == 0, now.text
    assert_staff_guard_reads(client, HAL, root=root, replies=replies, attachment=attachment)


# --- 4. a root message addressed to nobody (Q1) -----------------------------------------------------------------------

@pytest.mark.xfail(strict=True, raises=AssertionError, reason=UNADDRESSED)
def test_a_groom_taken_off_a_root_addressed_to_nobody_can_no_longer_open_it(answering, isolated_app_database, mongo_url,
                                                                           monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", SWITCHES)
    client, db = answering, isolated_app_database
    seed(db, mongo_url)
    sent = client.post("/api/messages", headers=headers(MANAGER), json={
        "subject": SUBJECT, "body": ROOT_BODY, "visibility": "staff_only", "participant_user_ids": [GUS[0], HAL[0]]})
    assert sent.status_code == 200, sent.text
    root = sent.json()["id"]
    assert told([MANAGER[2]], root) == bell(client, GUS)
    take_off(db, GUS, [root])
    opened = client.get(f"/api/messages/{root}/conversation", headers=headers(GUS))
    assert opened.status_code == 404 and ROOT_BODY not in opened.text, opened.text

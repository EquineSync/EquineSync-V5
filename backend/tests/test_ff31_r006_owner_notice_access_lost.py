"""FF-31-R006 PR 1 (founder F-4, the lead's Q23): "The titles of notices a person received stay visible to them after
they leave a barn or lose access; the link opens a safe state. No generic title on `message.received` rows."

Someone is sent a message and told in the bell (core/message_notices), then loses access three ways: they leave the
barn, their membership there ends, or they are taken off the conversation. For each, with participant_reply_notices
off and on (on, a reply in the conversation tells them too):

1. their bell rows keep the title and subject they were sent with, and still open the conversation's link;
2. every read the Messages pages make is refused or shows none of it, in the barn they left and in their current
   barn, and nothing in any response names the barn they left or its people;
3. someone who keeps access still reads all of it through the same reads.

This file is the participant side (an owner, as the participant inbox reads them); the staff side is in
test_ff31_r006_staff_notice_access_lost. main is already safe here, so these tests pin it. Real MongoDB (a replica
set: replies and sends with files commit in transactions) through the real app.

How access is lost is the stored data the app's own paths leave: leaving is core/horse_moves' "moved_with_horse" (the
home barn moves, the membership mirror follows); a membership ending is its "account_elsewhere" (the owner membership
in the barn ends, the home stays elsewhere). Nothing on main takes anyone off a conversation, so that is the person
dropped from the messages that name them.
"""
from __future__ import annotations

import pytest

from core.account_memberships import backfill_account_memberships_from_users
from core.auth import create_token
from test_ff28_r001_unread import run

BARN, BARN_NAME = "r6-cedar", "Cedar Hollow"      # the barn the reader loses
NEW, NEW_NAME = "r6-willow", "Willow Run"         # where an owner who leaves moves to
HOME, HOME_NAME = "r6-birch", "Birch Farm"        # a home elsewhere, for a membership that ends
# Ids sort so that a participant's reply is addressed to the trainer (core/participant_replies.send).
TRAINER = ("a-tess", "trainer", "Tess Trainer")
MANAGER = ("b-mara", "barn_manager", "Mara Manager")
GUS = ("g-gus", "groom", "Gus Groom")
HAL = ("h-hal", "groom", "Hal Groom")
OLIVE = ("o-olive", "horse_owner", "Olive Owner")
PAT = ("p-pat", "horse_owner", "Pat Peer")
SUBJECT = "Saddle fitting Friday"
ROOT_BODY = "Private body: the fitter comes at nine"
FILE = {"filename": "fitting-notes.pdf", "mime_type": "application/pdf", "byte_size": 1234}
OTHER_SUBJECT, OTHER_BODY = "Farrier for Pat only", "Only Pat reads this"
NOTICE_SUBJECT, NOTICE_BODY = "Hay delivery Monday", "Barn-wide staff notice body"
SWITCHES = "messages_navigation,opened_state"
# What a page may read and be answered 200 with nothing of the conversation in it. Every other read must be refused.
LISTS = {"staff list", "staff Unread", "unread summary", "inbox", "inbox Unread"}
GENERIC_TITLES = {"New message", "Message", "message.received", "Notification"}


@pytest.fixture(params=[False, True], ids=["replies_stored_only", "participant_reply_notices"])
def replies_notify(request, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", SWITCHES + (",participant_reply_notices" if request.param else ""))
    return request.param


@pytest.fixture
def answering(client, monkeypatch):
    """The shared client raises a server error into the test; here it answers 500, so a read that breaks fails the
    test's own assertion on its status instead of escaping as an error."""
    patched = [obj for obj in (client, getattr(client, "_transport", None))
               if obj is not None and hasattr(obj, "raise_server_exceptions")]
    assert patched, "the test client no longer has raise_server_exceptions"
    for obj in patched:
        monkeypatch.setattr(obj, "raise_server_exceptions", False)
    return client


# --- the barn ---------------------------------------------------------------------------------------------------------

def headers(person, barn=None, session_version=0):
    """A signed-in session; ``barn`` names the barn the client asks to act in (X-Active-Barn)."""
    uid, role, _ = person
    out = {"Authorization": "Bearer " + create_token(uid, role, None, session_version=session_version)}
    if barn:
        out["X-Active-Barn"] = barn
    return out


def membership(db, person, barn, *, status="active"):
    """A membership in a barn that isn't the person's home, as an invitation writes it."""
    uid, role, _ = person
    db.account_memberships.insert_one({
        "id": f"member-{uid}-{barn}", "user_id": uid, "account_id": barn, "barn_id": barn, "account_type": "facility",
        "role": role, "role_status": "active", "membership_status": status, "source": "invite", "is_primary": False})


def mirror(db, mongo_url, *uids):
    """The membership mirror of each account's home barn, written by the app's own backfill."""
    people = list(db.users.find({"id": {"$in": list(uids)}}, {"_id": 0, "password_hash": 0}))
    run(mongo_url, db, lambda adb: backfill_account_memberships_from_users(adb, users=people))


def seed(db, mongo_url, *, olive_home=BARN, gus_home=BARN):
    db.barns.insert_many([{"id": barn, "name": name, "status": "active"}
                          for barn, name in ((BARN, BARN_NAME), (NEW, NEW_NAME), (HOME, HOME_NAME))])
    homes = {OLIVE: olive_home, GUS: gus_home}
    people = (TRAINER, MANAGER, GUS, HAL, OLIVE, PAT)
    for person in people:
        uid, role, name = person
        db.users.insert_one({"id": uid, "role": role, "barn_id": homes.get(person, BARN), "workspace": "barn",
                             "full_name": name, "email": f"{uid}@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active", "minor_status": "adult"})
    mirror(db, mongo_url, *(p[0] for p in people))
    for person, home in homes.items():
        if home != BARN:
            membership(db, person, BARN)


def upload(client, sender):
    made = client.post("/api/messages/attachments/upload-intent", headers=headers(sender), json=FILE)
    assert made.status_code == 201, made.text
    attachment = made.json()["attachment"]["id"]
    confirmed = client.post(f"/api/messages/attachments/{attachment}/confirm", headers=headers(sender),
                            json={"byte_size": FILE["byte_size"]})
    assert confirmed.status_code == 200, confirmed.text
    return attachment


def send(client, sender, *, subject=SUBJECT, body=ROOT_BODY, attachments=(), **addressed):
    sent = client.post("/api/messages", headers=headers(sender), json={
        "subject": subject, "body": body, "visibility": "owner_visible", "attachment_ids": list(attachments),
        **addressed})
    assert sent.status_code == 200, sent.text
    return sent.json()["id"]


def reply(client, person, root, request_id, body, barn=None):
    """A participant's reply through the participant inbox (core/participant_replies), read first as the page does."""
    opened = client.get("/api/messages/conversation", headers=headers(person, barn), params={"conversation_id": root})
    assert opened.status_code == 200, opened.text
    made = client.post("/api/messages/conversation/replies", headers=headers(person, barn),
                       params={"conversation_id": root},
                       json={"request_id": request_id, "parent_message_id": opened.json()["messages"][-1]["id"],
                             "expected_context_version": opened.json()["context_version"], "body": body,
                             "attachment_ids": []})
    assert made.status_code == 201, made.text
    return made.json()["result"]["id"]


def other_conversations(client):
    """What else is in the barn: a conversation with another family, and a staff notice to the whole barn."""
    send(client, TRAINER, subject=OTHER_SUBJECT, body=OTHER_BODY, to_user_id=PAT[0], participant_user_ids=[PAT[0]])
    sent = client.post("/api/messages", headers=headers(MANAGER),
                       json={"subject": NOTICE_SUBJECT, "body": NOTICE_BODY, "visibility": "staff_only"})
    assert sent.status_code == 200, sent.text
    return sent.json()["id"]


# --- the bell ---------------------------------------------------------------------------------------------------------

def bell(client, person, session_version=0):
    """The reader's message.received rows as the bell lists them (GET /notifications, their current session)."""
    listed = client.get("/api/notifications", headers=headers(person, session_version=session_version))
    assert listed.status_code == 200, listed.text
    return sorted((n["title"], n["summary"], n.get("link"), n.get("conversation_id"))
                  for n in listed.json()["items"] if n.get("event_type") == "message.received")


def told(senders, root):
    """The rows a reader is sent: one per message, titled with its sender, the conversation's subject, its link."""
    link = "/messaging?conversation=" + root
    return sorted((f"New message from {name}", SUBJECT, link, root) for name in senders)


def assert_kept(before, after, expected):
    assert before == expected, before
    assert after == before, (before, after)   # the same title and subject as sent, and the same link
    for title, summary, _, _ in after:
        assert title not in GENERIC_TITLES and summary not in GENERIC_TITLES, after


# --- the reads --------------------------------------------------------------------------------------------------------

def reads(client, h, *, root, replies, attachment, request_id):
    """Every read the participant and staff Messages pages make, and the routes beside them, as this session."""
    out = []

    def get(name, path, **params):
        out.append((name, client.get(path, headers=h, params=params)))

    def post(name, path):
        out.append((name, client.post(path, headers=h, json={})))

    get("staff list", "/api/messages")
    get("staff Unread", "/api/messages", view="unread")
    get("unread summary", "/api/messages/unread-summary")
    get("inbox", "/api/messages/inbox")
    get("inbox Unread", "/api/messages/inbox", view="unread")
    for mid in [root, *replies]:
        get(f"participant conversation {mid}", "/api/messages/conversation", conversation_id=mid)
        get(f"participant conversation path {mid}", f"/api/messages/conversations/{mid}")
        get(f"staff conversation {mid}", f"/api/messages/{mid}/conversation")
        get(f"outcomes {mid}", f"/api/messages/{mid}/outcomes")
        post(f"acknowledge {mid}", f"/api/messages/{mid}/read")
        post(f"opened {mid}", f"/api/messages/{mid}/opened")
    get("download", f"/api/messages/{root}/attachments/{attachment}/download")
    get("reply receipt", "/api/messages/conversation/reply-receipts", conversation_id=root, request_id=request_id)
    return out


def assert_refused(responses, forbidden, *, where):
    """Each read is refused, or a list answered with none of it; no response names anything in ``forbidden``."""
    assert len(responses) >= 12, responses
    for name, response in responses:
        allowed = (200, 401, 403, 404) if name in LISTS else (401, 403, 404)
        assert response.status_code in allowed, (where, name, response.status_code, response.text)
        for marker in forbidden:
            assert marker not in response.text, (where, name, marker, response.text)


def forbidden_after_leaving(root, replies, *, people):
    """The conversation, the other conversations in the barn, the barn itself and its people."""
    return [SUBJECT, ROOT_BODY, FILE["filename"], root, *replies, *[f"Reply body {n}" for n in range(1, 3)],
            OTHER_SUBJECT, OTHER_BODY, NOTICE_SUBJECT, NOTICE_BODY, BARN, BARN_NAME, *people]


def assert_guard_reads(client, person, *, root, replies, attachment, own_reply_request=None):
    """Someone who keeps access reads everything through the same participant reads."""
    h = headers(person)
    unread = client.get("/api/messages/inbox", headers=h, params={"view": "unread"})
    assert unread.status_code == 200 and root in [i["conversation_id"] for i in unread.json()["items"]], unread.text
    listed = client.get("/api/messages", headers=h)
    assert listed.status_code == 200 and {root, *replies} <= {m["id"] for m in listed.json()}, listed.text
    inbox = client.get("/api/messages/inbox", headers=h)
    assert inbox.status_code == 200 and root in [i["conversation_id"] for i in inbox.json()["items"]], inbox.text
    opened = client.get("/api/messages/conversation", headers=h, params={"conversation_id": root})
    assert opened.status_code == 200, opened.text
    assert [m["id"] for m in opened.json()["messages"]] == [root, *replies]
    assert opened.json()["messages"][0]["body"] == ROOT_BODY and FILE["filename"] in opened.text
    download = client.get(f"/api/messages/{root}/attachments/{attachment}/download", headers=h)
    assert download.status_code == 200 and download.json()["filename"] == FILE["filename"], download.text
    if own_reply_request:
        receipt = client.get("/api/messages/conversation/reply-receipts", headers=h,
                             params={"conversation_id": root, "request_id": own_reply_request})
        assert receipt.status_code == 200 and receipt.json()["state"] == "completed", receipt.text
    for mid in [root, *replies]:
        seen = client.post(f"/api/messages/{mid}/opened", headers=h, json={})
        assert seen.status_code == 200, (mid, seen.text)
        ack = client.post(f"/api/messages/{mid}/read", headers=h, json={})
        assert ack.status_code == 200 or (ack.status_code == 409 and "You sent this" in ack.text), (mid, ack.text)


# --- the conversation the reader is told about ------------------------------------------------------------------------

def conversation(client, *, to, with_olive_reply, olive_barn=None):
    """The trainer writes to ``to`` with Olive and Pat on it and a file; then Olive (if asked, in ``olive_barn``) and
    Pat reply. Returns the root, the replies in order, the file and Olive's reply request id."""
    attachment = upload(client, TRAINER)
    root = send(client, TRAINER, to_user_id=to[0], participant_user_ids=[OLIVE[0], PAT[0]], attachments=[attachment])
    replies, request_id = [], "r6-olive-never-replied"
    if with_olive_reply:
        request_id = "r6-olive-reply-0001"
        replies.append(reply(client, OLIVE, root, request_id, "Reply body 1", barn=olive_barn))
    replies.append(reply(client, PAT, root, "r6-pat-reply-0001", "Reply body 2"))
    return root, replies, attachment, request_id


def olive_senders(replies_notify):
    return [TRAINER[2], PAT[2]] if replies_notify else [TRAINER[2]]


# --- 1. leaving the barn ----------------------------------------------------------------------------------------------

def leave_with_horse(db, mongo_url, person, destination):
    """core/horse_moves._settle_owner, "moved_with_horse": the account's home moves to the horse's new barn, the
    mirror follows, and its owner memberships left in the old barn end."""
    db.users.update_one({"id": person[0]}, {"$set": {
        "barn_id": destination, "workspace": "barn", "previous_workspace_id": BARN,
        "joined_barn_at": "2026-12-20T10:00:00+00:00", "joined_via_move_id": "r6-move"}})
    mirror(db, mongo_url, person[0])
    end_owner_memberships(db, person)


def end_owner_memberships(db, person):
    """core/horse_moves._end_owner_memberships: the owner rows in the old barn end, kept."""
    db.account_memberships.update_many(
        {"user_id": person[0], "barn_id": BARN, "role": "horse_owner", "source": {"$ne": "users_mirror"},
         "membership_status": "active"},
        {"$set": {"membership_status": "ended", "ended_at": "2026-12-20T10:00:00+00:00",
                  "ended_reason": "last_horse_moved_away", "ended_by_move_id": "r6-move"}})


def test_an_owner_who_leaves_the_barn_keeps_their_notices_and_reads_none_of_it(answering, isolated_app_database,
                                                                               mongo_url, replies_notify):
    client, db = answering, isolated_app_database
    seed(db, mongo_url)
    other_conversations(client)
    root, replies, attachment, request_id = conversation(client, to=OLIVE, with_olive_reply=True)
    expected = told(olive_senders(replies_notify), root)
    before = bell(client, OLIVE)

    leave_with_horse(db, mongo_url, OLIVE, NEW)

    assert_kept(before, bell(client, OLIVE), expected)
    forbidden = forbidden_after_leaving(root, replies, people=[TRAINER[2], PAT[2], MANAGER[2]])
    for where, barn in (("the barn they left", BARN), ("their current barn", None)):
        assert_refused(reads(client, headers(OLIVE, barn), root=root, replies=replies, attachment=attachment,
                             request_id=request_id), forbidden, where=where)
    # Where they are now, their own inbox still works and is empty.
    now = client.get("/api/messages/inbox", headers=headers(OLIVE)).json()
    assert now["state"] == "empty" and now["items"] == [], now
    assert_guard_reads(client, PAT, root=root, replies=replies, attachment=attachment,
                       own_reply_request="r6-pat-reply-0001")


# --- 2. their membership ends -----------------------------------------------------------------------------------------

def test_an_owner_whose_membership_ends_keeps_their_notices_and_reads_none_of_it(answering, isolated_app_database,
                                                                                mongo_url, replies_notify):
    client, db = answering, isolated_app_database
    seed(db, mongo_url, olive_home=HOME)
    other_conversations(client)
    # Olive's home is elsewhere; she reads and writes in the barn as a member of it (X-Active-Barn).
    root, replies, attachment, request_id = conversation(client, to=OLIVE, with_olive_reply=True, olive_barn=BARN)
    expected = told(olive_senders(replies_notify), root)
    before = bell(client, OLIVE)

    end_owner_memberships(db, OLIVE)   # "account_elsewhere": the home stays at Birch Farm

    assert_kept(before, bell(client, OLIVE), expected)
    forbidden = forbidden_after_leaving(root, replies, people=[TRAINER[2], PAT[2], MANAGER[2]])
    for where, barn in (("the barn whose membership ended", BARN), ("their home barn", None)):
        assert_refused(reads(client, headers(OLIVE, barn), root=root, replies=replies, attachment=attachment,
                             request_id=request_id), forbidden, where=where)
    assert_guard_reads(client, PAT, root=root, replies=replies, attachment=attachment)


# --- 3. taken off the conversation ------------------------------------------------------------------------------------

def take_off(db, person, ids):
    """Nothing on main takes anyone off a conversation: the person is dropped from every message in it naming them."""
    for field in ("participant_user_ids", "guardian_user_ids"):
        db.messages.update_many({"id": {"$in": list(ids)}, field: person[0]}, {"$pull": {field: person[0]}})


def test_an_owner_taken_off_the_conversation_keeps_their_notices_and_reads_none_of_it(answering, isolated_app_database,
                                                                                     mongo_url, replies_notify):
    client, db = answering, isolated_app_database
    seed(db, mongo_url)
    other_conversations(client)
    # Addressed to Pat, with Olive on it; Olive never wrote in it, so taking her off leaves nothing of hers there.
    root, replies, attachment, request_id = conversation(client, to=PAT, with_olive_reply=False)
    expected = told(olive_senders(replies_notify), root)
    before = bell(client, OLIVE)

    take_off(db, OLIVE, [root, *replies])

    assert_kept(before, bell(client, OLIVE), expected)
    # Still a member of the barn: only this conversation, and the people on it, are gone.
    forbidden = [SUBJECT, ROOT_BODY, FILE["filename"], root, *replies, "Reply body 2", TRAINER[2], PAT[2]]
    assert_refused(reads(client, headers(OLIVE), root=root, replies=replies, attachment=attachment,
                         request_id=request_id), forbidden, where="the same barn")
    assert_guard_reads(client, PAT, root=root, replies=replies, attachment=attachment,
                       own_reply_request="r6-pat-reply-0001")


# --- 4. a root message addressed to nobody (Q1) -----------------------------------------------------------------------

UNADDRESSED = ("A root message with no to_user_id is barn-wide to barn_scope.message_visible_to: every staff member "
               "reads it, and every member when it is not staff-only, so taking someone off it changes nothing for "
               "GET /messages or the staff conversation. Nothing on main takes anyone off a conversation; the lead's "
               "Q1: when removal is built, it refuses to take anyone off a message that names nobody.")


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=UNADDRESSED)
def test_an_owner_taken_off_a_root_addressed_to_nobody_no_longer_lists_it(answering, isolated_app_database, mongo_url,
                                                                         monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", SWITCHES)
    client, db = answering, isolated_app_database
    seed(db, mongo_url)
    root = send(client, MANAGER, participant_user_ids=[OLIVE[0], PAT[0]])   # management only: it names no addressee
    assert told([MANAGER[2]], root) == bell(client, OLIVE)
    take_off(db, OLIVE, [root])
    # The participant inbox follows the people named, so it no longer shows it ...
    inbox = client.get("/api/messages/inbox", headers=headers(OLIVE))
    assert inbox.status_code == 200 and inbox.json()["items"] == [], inbox.text
    # ... but GET /messages reads an unaddressed message as the barn's.
    listed = client.get("/api/messages", headers=headers(OLIVE))
    assert listed.status_code == 200, listed.text
    assert root not in {m["id"] for m in listed.json()} and ROOT_BODY not in listed.text

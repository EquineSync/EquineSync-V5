"""FF-28-R001 PR 3 (COMMS_FEATURES=participant_reply_notices): a participant's reply tells the conversation's other
readers in the app, through the one message notice path (core/message_notices.emit): one event per reply, readers
asked of the read paths, the bell only, never email or push, and the bell opens the conversation. Off, the reply is
stored only, as before. Real MongoDB through the real app."""
import pytest

from core import message_notices, participant_replies
from test_ff28_r001_unread import run
from test_participant_inbox_reads import BARN, headers, row, seed
from test_participant_replies import payload, url

OWNER = ("owner", "horse_owner")
ROOT = "incoming-owner"
STORED_ONLY = {"status": "not_emitted", "reason": "participant_reply_stored_only"}


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "participant_reply_notices")
    return seed(isolated_app_database)


def reply(client, request_id="reply-notice-20261212", body=None):
    body = body or payload(client, OWNER, ROOT, request_id)
    response = client.post(url(ROOT) + "/replies", headers=headers(*OWNER), json=body)
    assert response.status_code in (200, 201), response.text
    return response.json()


def bells(db, user_id=None):
    query = {"event_type": "message.received", **({"user_id": user_id} if user_id else {})}
    return list(db.notifications.find(query, {"_id": 0}))


def test_a_reply_tells_the_conversations_other_reader_once_and_the_bell_opens_the_conversation(client, db):
    receipt = reply(client)
    assert receipt["notification"] == {"status": "emitted"}
    assert receipt["external_channels"] == "not_requested"
    told = bells(db)
    assert [b["user_id"] for b in told] == ["trainer"]
    assert told[0]["conversation_id"] == ROOT
    event = db.task_events.find_one({"id": message_notices.event_id(receipt["result"]["id"])}, {"_id": 0})
    assert event["recipient_user_ids"] == ["trainer"] and event["actor_user_id"] == "owner"
    assert event["payload_snapshot"]["message_id"] == receipt["result"]["id"]
    assert event["payload_snapshot"]["conversation_id"] == ROOT


def test_in_a_conversation_with_another_participant_both_other_readers_are_told(client, db):
    db.messages.insert_one(row("shared", "owner", participant_user_ids=["owner", "peer"], created_at="2026-10-20T01:00:00Z"))
    body = payload(client, OWNER, "shared", "reply-notice-shared")
    response = client.post(url("shared") + "/replies", headers=headers(*OWNER), json=body)
    assert response.status_code in (200, 201), response.text
    assert response.json()["notification"] == {"status": "emitted"}
    told = bells(db)
    assert sorted(b["user_id"] for b in told) == ["peer", "trainer"]
    assert {b["conversation_id"] for b in told} == {"shared"}
    # The peer reads it where they read the conversation: in their own inbox.
    inbox = client.get("/api/messages/inbox", headers=headers("peer", "horse_owner")).json()
    assert "shared" in [item["conversation_id"] for item in inbox["items"]]


def test_an_adult_named_only_as_a_guardian_copy_who_cant_open_the_conversation_is_not_told(client, db):
    # The reply names everyone on the root, guardian copies included. Told only if they can open the conversation.
    db.messages.insert_one(row("guarded", "owner", participant_user_ids=["owner"], guardian_user_ids=["other-guardian"],
                               created_at="2026-10-20T01:00:00Z"))
    assert client.get(url("guarded"), headers=headers("other-guardian", "parent")).status_code == 404
    body = payload(client, OWNER, "guarded", "reply-notice-guarded")
    response = client.post(url("guarded") + "/replies", headers=headers(*OWNER), json=body)
    assert response.status_code in (200, 201), response.text
    assert [b["user_id"] for b in bells(db)] == ["trainer"]


def test_a_replayed_reply_adds_nothing_and_its_receipt_says_the_same(client, db):
    body = payload(client, OWNER, ROOT, "reply-notice-20261212")
    first = reply(client, body=body)
    again = reply(client, body=body)
    assert again["result"] == first["result"] and again["notification"] == first["notification"] == {"status": "emitted"}
    assert len(bells(db)) == 1 and db.task_events.count_documents({"event_type": "message.received"}) == 1
    # The receipt read back, as the frontend reads it after an interrupted send.
    receipt = client.get("/api/messages/conversation/reply-receipts", headers=headers(*OWNER),
                         params={"conversation_id": ROOT, "request_id": "reply-notice-20261212"})
    assert receipt.status_code == 200, receipt.text
    assert receipt.json()["notification"] == {"status": "emitted"}


def _request_ends_before_the_notice(monkeypatch):
    """As if the request ended (a restart) after the reply committed and before its notice was settled."""
    async def lost(*_args, **_kwargs):
        return None
    monkeypatch.setattr(participant_replies, "notify", lost)


def test_a_reply_whose_notice_wasnt_settled_is_told_on_its_replay(client, db, monkeypatch):
    body = payload(client, OWNER, ROOT, "reply-notice-20261212")
    _request_ends_before_the_notice(monkeypatch)
    first = reply(client, body=body)
    assert first["notification"] == {"status": "not_emitted", "reason": "notice_pending"} and bells(db) == []
    monkeypatch.undo()
    monkeypatch.setenv("COMMS_FEATURES", "participant_reply_notices")
    again = reply(client, body=body)
    assert again["result"] == first["result"] and again["notification"] == {"status": "emitted"}
    assert [b["user_id"] for b in bells(db)] == ["trainer"]


def test_a_receipt_read_back_while_its_notice_is_pending_settles_it(client, db, monkeypatch):
    _request_ends_before_the_notice(monkeypatch)
    reply(client)
    monkeypatch.undo()
    monkeypatch.setenv("COMMS_FEATURES", "participant_reply_notices")
    receipt = client.get("/api/messages/conversation/reply-receipts", headers=headers(*OWNER),
                         params={"conversation_id": ROOT, "request_id": "reply-notice-20261212"})
    assert receipt.status_code == 200, receipt.text
    assert receipt.json()["notification"] == {"status": "emitted"}
    assert [b["user_id"] for b in bells(db)] == ["trainer"]


def test_a_pending_notice_read_back_after_the_switch_went_off_is_stored_only(client, db, monkeypatch):
    _request_ends_before_the_notice(monkeypatch)
    reply(client)
    monkeypatch.undo()
    monkeypatch.setenv("COMMS_FEATURES", "")
    receipt = client.get("/api/messages/conversation/reply-receipts", headers=headers(*OWNER),
                         params={"conversation_id": ROOT, "request_id": "reply-notice-20261212"})
    assert receipt.status_code == 200, receipt.text
    assert receipt.json()["notification"] == STORED_ONLY and bells(db) == []
    # Final: turning the switch back on later tells no one.
    monkeypatch.setenv("COMMS_FEATURES", "participant_reply_notices")
    again = client.get("/api/messages/conversation/reply-receipts", headers=headers(*OWNER),
                       params={"conversation_id": ROOT, "request_id": "reply-notice-20261212"})
    assert again.json()["notification"] == STORED_ONLY and bells(db) == []


def test_a_notice_queued_but_not_sent_at_once_still_says_emitted_and_the_next_pass_delivers_it(client, db, mongo_url,
                                                                                                monkeypatch):
    import notifications

    async def busy(*_args, **_kwargs):
        raise RuntimeError("dispatch pass failed")

    async def idle(*_args, **_kwargs):
        return 0
    drain = notifications.drain_once
    monkeypatch.setattr(notifications, "dispatch_now", busy)
    monkeypatch.setattr(notifications, "drain_once", idle)   # the app's own background passes wait for this test
    receipt = reply(client)
    assert receipt["notification"] == {"status": "emitted"} and bells(db) == []
    assert db.task_events.count_documents({"id": message_notices.event_id(receipt["result"]["id"])}) == 1
    run(mongo_url, db, lambda motor: drain(motor))
    assert [b["user_id"] for b in bells(db)] == ["trainer"]


def test_a_notice_whose_queue_cant_be_checked_stays_pending_until_a_later_read_decides(client, db, monkeypatch):
    import notifications
    from pymongo.errors import PyMongoError

    async def busy(*_args, **_kwargs):
        raise RuntimeError("dispatch pass failed")

    real, calls = message_notices.event_id, []

    def drops_on_the_lookup(message_id):
        # emit's own use saves the event; the lookup after the failed dispatch is the one the connection drops on.
        calls.append(message_id)
        if len(calls) > 1:
            raise PyMongoError("connection dropped")
        return real(message_id)
    monkeypatch.setattr(notifications, "dispatch_now", busy)
    monkeypatch.setattr(message_notices, "event_id", drops_on_the_lookup)
    assert reply(client)["notification"] == {"status": "not_emitted", "reason": "notice_pending"}
    assert db.task_events.count_documents({"event_type": "message.received"}) == 1   # it was queued
    monkeypatch.undo()
    monkeypatch.setenv("COMMS_FEATURES", "participant_reply_notices")
    receipt = client.get("/api/messages/conversation/reply-receipts", headers=headers(*OWNER),
                         params={"conversation_id": ROOT, "request_id": "reply-notice-20261212"})
    assert receipt.json()["notification"] == {"status": "emitted"}
    assert db.task_events.count_documents({"event_type": "message.received"}) == 1
    assert [b["user_id"] for b in bells(db)] == ["trainer"]


def test_a_reply_is_told_even_when_its_sender_loses_access_before_the_receipt(client, db, monkeypatch):
    from fastapi import HTTPException

    async def refused(*_args, **_kwargs):
        raise HTTPException(403, "Forbidden")
    monkeypatch.setattr(participant_replies, "get_receipt", refused)
    body = payload(client, OWNER, ROOT, "reply-notice-20261212")
    response = client.post(url(ROOT) + "/replies", headers=headers(*OWNER), json=body)
    assert response.status_code == 403
    assert [b["user_id"] for b in bells(db)] == ["trainer"]
    assert db.message_send_commands.find_one({})["notification"] == {"status": "emitted"}


def test_when_the_conversations_sender_is_a_participant_they_are_told(client, db):
    db.messages.insert_one(row("from-owner", "peer", from_user_id="owner", participant_user_ids=["owner", "peer"],
                               created_at="2026-10-20T01:00:00Z"))
    peer = ("peer", "horse_owner")
    body = payload(client, peer, "from-owner", "reply-notice-peer")
    response = client.post(url("from-owner") + "/replies", headers=headers(*peer), json=body)
    assert response.status_code in (200, 201), response.text
    assert response.json()["notification"] == {"status": "emitted"}
    assert [b["user_id"] for b in bells(db)] == ["owner"]


@pytest.mark.parametrize("decided", [{"status": "emitted"}, participant_replies.STORED_ONLY])
def test_a_notice_decision_already_made_stands(client, db, mongo_url, decided):
    # keep() writes only over pending, so when two settles both decide, the first decision stands.
    db.message_send_commands.insert_one({"_id": "cmd", "notification": dict(decided)})
    other = {"status": "not_emitted", "reason": "notice_not_queued"}
    run(mongo_url, db, lambda motor: participant_replies.keep(motor, "cmd", other, "reply-x"))
    assert db.message_send_commands.find_one({"_id": "cmd"})["notification"] == decided


def _decision_lost(monkeypatch):
    """As if the request ended after the notice was queued and sent, before its decision was kept."""
    async def lost(*_args, **_kwargs):
        return None
    monkeypatch.setattr(participant_replies, "keep", lost)


def _read_receipt(client):
    return client.get("/api/messages/conversation/reply-receipts", headers=headers(*OWNER),
                      params={"conversation_id": ROOT, "request_id": "reply-notice-20261212"})


def test_a_notice_already_queued_reads_as_emitted_even_after_the_switch_went_off(client, db, monkeypatch):
    _decision_lost(monkeypatch)
    assert reply(client)["notification"] == {"status": "not_emitted", "reason": "notice_pending"}
    assert [b["user_id"] for b in bells(db)] == ["trainer"]
    monkeypatch.undo()
    monkeypatch.setenv("COMMS_FEATURES", "")
    assert _read_receipt(client).json()["notification"] == {"status": "emitted"}


def test_a_notice_already_queued_reads_as_emitted_when_no_one_else_can_read_it_any_more(client, db, monkeypatch):
    _decision_lost(monkeypatch)
    reply(client)
    monkeypatch.undo()
    monkeypatch.setenv("COMMS_FEATURES", "participant_reply_notices")

    async def nobody(*_args, **_kwargs):
        return []
    monkeypatch.setattr(message_notices, "readers", nobody)
    assert _read_receipt(client).json()["notification"] == {"status": "emitted"}


def test_with_the_switch_off_a_notice_whose_queue_cant_be_checked_stays_pending(client, db, monkeypatch):
    from pymongo.errors import PyMongoError
    _request_ends_before_the_notice(monkeypatch)
    reply(client)
    monkeypatch.undo()
    monkeypatch.setenv("COMMS_FEATURES", "")

    def unreachable(*_args, **_kwargs):
        raise PyMongoError("connection dropped")
    monkeypatch.setattr(message_notices, "event_id", unreachable)
    assert _read_receipt(client).json()["notification"] == {"status": "not_emitted", "reason": "notice_pending"}


def test_a_receipt_is_refused_when_its_sender_loses_access_while_the_notice_settles(client, db, monkeypatch):
    _request_ends_before_the_notice(monkeypatch)
    reply(client)
    monkeypatch.undo()
    monkeypatch.setenv("COMMS_FEATURES", "participant_reply_notices")
    settle = participant_replies.settle

    async def revoked_meanwhile(*args, **kwargs):
        await settle(*args, **kwargs)
        db.account_memberships.update_many({"user_id": "owner"}, {"$set": {"membership_status": "revoked"}})
    monkeypatch.setattr(participant_replies, "settle", revoked_meanwhile)
    receipt = _read_receipt(client)
    assert receipt.status_code in (403, 404), receipt.text
    # The others are told all the same.
    assert [b["user_id"] for b in bells(db)] == ["trainer"]


def test_a_reader_who_turned_the_bell_off_is_not_told(client, db):
    db.notification_preferences.insert_one({"user_id": "trainer", "inbox_enabled": False, "email_enabled": True})
    assert reply(client)["notification"] == {"status": "emitted"}
    assert bells(db) == []


def test_barn_management_that_the_reply_doesnt_name_is_not_told(client, db):
    db.users.insert_one({"id": "manager", "barn_id": BARN, "role": "barn_manager", "full_name": "Manager",
                         "email": "manager@example.invalid", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    reply(client)
    assert [b["user_id"] for b in bells(db)] == ["trainer"]


def test_with_nobody_else_able_to_read_it_the_receipt_says_so(client, db, monkeypatch):
    async def nobody(*_args, **_kwargs):
        return []
    monkeypatch.setattr(message_notices, "readers", nobody)
    assert reply(client)["notification"] == {"status": "not_emitted", "reason": "no_other_reader"}
    assert bells(db) == [] and db.task_events.count_documents({"event_type": "message.received"}) == 0


PENDING = {"status": "not_emitted", "reason": "notice_pending"}


def _read_receipt_of(client, request_id="reply-notice-20261212"):
    response = client.get("/api/messages/conversation/reply-receipts", headers=headers(*OWNER),
                          params={"conversation_id": ROOT, "request_id": request_id})
    assert response.status_code == 200, response.text
    return response.json()


def test_a_readers_read_that_fails_leaves_the_notice_pending_and_the_next_receipt_read_sends_it(client, db, monkeypatch):
    """Section 2 of #1701 comment 7667143793: an exception before the event is queued never settles the notice as not
    sent. It stays pending, so the next send, replay or receipt read tries again (emit adds nothing twice). The send
    itself tries twice (its own receipt settles a pending notice), so the read here fails for that whole request."""
    real, down = message_notices.readers, [True]

    async def failing(*args, **kwargs):
        if down[0]:
            raise RuntimeError("the readers' read failed")
        return await real(*args, **kwargs)
    monkeypatch.setattr(message_notices, "readers", failing)
    first = reply(client)
    assert first["state"] == "completed" and first["outcome"] == "stored_in_app"
    assert first["notification"] == PENDING and bells(db) == []
    assert db.message_send_commands.find_one({}, {"_id": 0, "notification": 1})["notification"] == {"status": "pending"}
    down[0] = False
    assert _read_receipt_of(client)["notification"] == {"status": "emitted"}
    assert [b["user_id"] for b in bells(db)] == ["trainer"]
    assert _read_receipt_of(client)["notification"] == {"status": "emitted"} and len(bells(db)) == 1


def test_a_readers_read_that_fails_once_is_tried_again_within_the_send(client, db, monkeypatch):
    """One failed read: the send's own receipt settles the pending notice, so the reply's receipt already says sent."""
    real, calls = message_notices.readers, []

    async def fails_once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("the readers' read failed")
        return await real(*args, **kwargs)
    monkeypatch.setattr(message_notices, "readers", fails_once)
    assert reply(client)["notification"] == {"status": "emitted"}
    assert [b["user_id"] for b in bells(db)] == ["trainer"]


def test_with_nobody_to_tell_now_and_the_queue_unreadable_the_notice_stays_pending(client, db, monkeypatch):
    """Review 1: emit finds no reader now, and whether an earlier attempt queued the event can't be read. Nothing
    failed, but nothing is known either: the notice stays pending, never "no other reader" for good."""
    async def nobody(*_args, **_kwargs):
        return []

    async def unknown(*_args, **_kwargs):
        return None
    monkeypatch.setattr(message_notices, "readers", nobody)
    monkeypatch.setattr(participant_replies, "already_queued", unknown)
    assert reply(client)["notification"] == PENDING
    assert db.message_send_commands.find_one({}, {"_id": 0, "notification": 1})["notification"] == {"status": "pending"}


@pytest.mark.parametrize("broken", ["reply_read", "emit"])
def test_a_notice_that_cant_be_queued_never_undoes_the_stored_reply_and_stays_pending(client, db, monkeypatch, broken):
    """Whatever fails before the event is queued, the reply stands and its notice stays pending, never "not sent"."""
    async def down(*_args, **_kwargs):
        raise RuntimeError("queue down")
    if broken == "emit":
        monkeypatch.setattr(message_notices, "emit", down)
    else:
        real_notify = participant_replies.notify

        async def reply_read_fails(db_, user, root_id, key, message_id):
            class Messages:
                async def find_one(self, *args, **kwargs):
                    raise RuntimeError("the reply read failed")

            class Db:
                messages = Messages()

                def __getattr__(self, name):
                    return getattr(db_, name)
            return await real_notify(Db(), user, root_id, key, message_id)
        monkeypatch.setattr(participant_replies, "notify", reply_read_fails)
    receipt = reply(client)
    assert receipt["state"] == "completed" and receipt["outcome"] == "stored_in_app"
    assert receipt["notification"] == PENDING
    assert db.messages.find_one({"id": receipt["result"]["id"]}) is not None
    assert _read_receipt_of(client)["notification"] == PENDING and bells(db) == []


@pytest.mark.parametrize("switches", ["", "messages_navigation,opened_state"])
def test_with_the_switch_off_a_reply_is_stored_only_as_before(client, db, monkeypatch, switches):
    monkeypatch.setenv("COMMS_FEATURES", switches)

    async def reached(*_args, **_kwargs):
        raise AssertionError("the notice code ran with the switch off")
    # Off is exactly as before: the send never reaches the notice code, so it can't fail or slow there.
    monkeypatch.setattr(participant_replies, "settle", reached)
    receipt = reply(client)
    assert receipt["notification"] == STORED_ONLY
    assert bells(db) == [] and db.task_events.count_documents({"event_type": "message.received"}) == 0
    # The send command is stored as on main: no notice decision on it at all.
    assert [c for c in db.message_send_commands.find({}) if "notification" in c] == []


def test_a_notice_still_pending_after_the_send_is_sent_when_the_conversations_recovery_listing_reads_it(client, db, monkeypatch):
    """Review 2: the composer finishes a send by marking its recovery draft complete, and the conversation page then
    reads its recovery drafts (on that load and every later open). That listing reads the reply's receipt
    (core/input_recovery), which settles a notice still pending, so a failure that outlasted the send is told then."""
    from test_participant_inbox_reads import headers as as_headers
    from test_participant_replies import cipher
    from test_participant_reply_discovery import discover, open_reply
    real, down = message_notices.readers, [True]

    async def failing(*args, **kwargs):
        if down[0]:
            raise RuntimeError("the readers' read failed")
        return await real(*args, **kwargs)
    monkeypatch.setattr(message_notices, "readers", failing)
    body, private = open_reply(client)
    made = client.post("/api/messages/conversation/replies", headers=as_headers(*OWNER), params={"conversation_id": ROOT},
                       json=body)
    assert made.status_code == 201, made.text
    assert made.json()["notification"] == PENDING and bells(db) == []
    marked = client.put("/api/recovery-drafts/" + private["draft_id"], headers=as_headers(*OWNER),
                        json=cipher(private, {"_recovery_completed": True}))
    assert marked.status_code == 200, marked.text
    down[0] = False
    found = discover(client, subject_id=ROOT, device_check="true")
    assert found.status_code == 200, found.text
    assert found.json()["drafts"][0].get("completed_reply") is True
    assert db.message_send_commands.find_one({}, {"_id": 0, "notification": 1})["notification"] == {"status": "emitted"}
    assert [b["user_id"] for b in bells(db)] == ["trainer"]

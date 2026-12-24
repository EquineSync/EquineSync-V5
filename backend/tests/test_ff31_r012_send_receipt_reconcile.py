"""FF-31-R012 PR 2 (``send_receipt_reconcile``): a message send left pending is settled from what is stored.

A send with a request id records a send command (``message_send_commands``) before it composes. On ``main`` a command
could stay ``pending`` for good: after a crash between the claim and the store, or in the outage-only cases of
#1701 comment 7121152632. Its receipt then said "The send outcome is not yet confirmed." forever, and a pending
command beside a stored message denies the staff conversation view (core/ordinary_owner_messages.py).

Now (the lead's ruling, 7120195749; the owner's answers, 7882752664 and 7903550517), when a pending command's
receipt is read or the same send is retried, and it was claimed more than ``DECLINE_LATER_SECONDS`` (150 s) ago:

* its message is stored (this sender, this barn): it reads as sent, and the command is completed;
* no message, and every file it asked for is free and the sender's own: it reads "nothing was stored, send it
  again", and the command is declined as not stored;
* anything else (a file bound elsewhere or another uploader's, a claim made before this change with no
  ``claimed_at``, a young claim): it stays pending, with today's words. It never guesses.

Both settling writes match only a command still pending. Settling never sends, notifies or audits, and nothing runs
at startup or as a sweep.

Option (c), the owner's answer to Q1: every send that carries a command key, with files or without, stores its
message and completes its command in one transaction, whose completion matches only a command still pending. A try
whose command was settled as not sent meanwhile stores nothing and answers 503 ``message_not_sent``, so no duplicate
can arrive after "send again". Transient transaction errors are tried again, up to the existing four tries.

Transactions need a replica set. CI starts one; on a standalone server the tests that need one are skipped locally and
fail in CI.
"""
from __future__ import annotations

import ast
import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import motor.motor_asyncio
import pytest
from bson.binary import Binary
from fastapi import HTTPException
from pymongo.errors import ConnectionFailure, OperationFailure

from core.auth import create_token

BACKEND = Path(__file__).resolve().parents[1]
BARN = "barn_r012"
SENDER = {"id": "r12_admin", "barn_id": BARN, "role": "admin"}
PDF = {"filename": "schedule.pdf", "mime_type": "application/pdf", "byte_size": 1234}
WINDOW = 150
UNKNOWN = {"code": "message_send_unknown",
           "message": "We couldn't confirm this message was sent. Check the message to see whether it went through."}
NOT_SENT = {"code": "message_not_sent",
            "message": "This message wasn't sent: it couldn't be stored just now. Check the message, then send it "
                       "again."}
NOT_STORED_RECEIPT = {"state": "rejected",
                      "message": "This send didn't go through and nothing was stored. Send it again when you're "
                                 "ready."}
PENDING_RECEIPT = {"state": "pending", "message": "The send outcome is not yet confirmed."}
COMMAND_PENDING = {"code": "command_pending",
                   "message": "This send has already been attempted. Check its receipt; it will not be sent again."}


@pytest.fixture(autouse=True)
def _no_transaction_outlives_the_test():
    """Every message transaction, and every background decline, a test started has ended before the next test."""
    yield
    from core import provider_messaging
    assert _wait_for(lambda: not provider_messaging._TRANSACTIONS, 20), provider_messaging._TRANSACTIONS


@pytest.fixture
def replica_set(isolated_app_database):
    """The application database, on a server that runs transactions."""
    if not isolated_app_database.client.admin.command("hello").get("setName"):
        if os.environ.get("GITHUB_ACTIONS") or os.environ.get("CI"):
            pytest.fail("These tests need a MongoDB replica set; CI starts one.")
        pytest.skip("Needs a MongoDB replica set: a standalone server refuses transactions.")
    yield isolated_app_database
    from core import provider_messaging
    assert _wait_for(lambda: not provider_messaging._TRANSACTIONS, 20), provider_messaging._TRANSACTIONS


def _wait_for(condition, seconds=15):
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.05)
    return condition()


def _headers(user_id="r12_admin", role="admin", barn=BARN):
    return {"Authorization": f"Bearer {create_token(user_id, role, barn)}"}


def _admin():
    return _headers()


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "R012 Barn", "status": "active"})
    db.barn.insert_one({"id": BARN, "name": "R012 Barn", "timezone": "UTC"})
    db.users.insert_one({"id": "r12_admin", "email": "r12_admin@example.test", "full_name": "r12_admin", "role": "admin",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})


def _confirmed(client, headers):
    made = client.post("/api/messages/attachments/upload-intent", headers=headers, json=PDF)
    assert made.status_code == 201, made.text
    attachment_id = made.json()["attachment"]["id"]
    confirmed = client.post(f"/api/messages/attachments/{attachment_id}/confirm", headers=headers,
                            json={"byte_size": PDF["byte_size"]})
    assert confirmed.status_code == 200, confirmed.text
    return attachment_id


def _send(client, attachment_ids=(), subject="Farrier Friday", **extra):
    return client.post("/api/messages", headers=_admin(),
                       json={"subject": subject, "body": "Bring Comet in", "attachment_ids": list(attachment_ids),
                             **extra})


def _receipt(client, request_id):
    return client.get(f"/api/messages/send-receipts/{request_id}", headers=_admin()).json()


def _key(request_id):
    from core import communication_commands
    return communication_commands.request_key(dict(SENDER), request_id, "message")


def _command(db, request_id):
    return db.message_send_commands.find_one({"_id": _key(request_id)})


def _ago(seconds):
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()


def _age(db, request_id, seconds=WINDOW + 50):
    """The claim was made ``seconds`` ago: past the window, by default."""
    db.message_send_commands.update_one({"_id": _key(request_id)}, {"$set": {"claimed_at": _ago(seconds)}})


def _stuck(client, monkeypatch, request_id, attachment_ids=(), subject="Stuck"):
    """A real send whose outcome couldn't be confirmed (answered 503 unknown before anything was stored): its claim is
    left pending, exactly as the send path leaves one, and nothing is stored."""
    from core import provider_messaging

    async def unconfirmed(*args, **kwargs):
        raise HTTPException(503, dict(provider_messaging.MESSAGE_SEND_UNKNOWN))

    with monkeypatch.context() as patch:
        patch.setattr(provider_messaging, "delivery_policy_record", unconfirmed)
        answered = _send(client, attachment_ids, subject=subject, request_id=request_id)
    assert answered.status_code == 503 and answered.json()["detail"] == UNKNOWN, answered.text
    return answered


def _stored_message(db, request_id, message_id="msg-r12-stored", subject="Stored"):
    """A message stored with this command's key, by this sender in this barn, whose command stayed pending."""
    db.messages.insert_one({"id": message_id, "send_command_key": _key(request_id), "from_user_id": "r12_admin",
                            "from_name": "r12_admin", "barn_id": BARN, "subject": subject, "body": "x",
                            "attachments": [], "created_at": _ago(WINDOW + 60), "read": False, "read_by": []})
    return message_id


def _record_inserts(monkeypatch):
    """Every messages insert: (its id, whether it ran inside a transaction)."""
    inserts = []
    original = motor.motor_asyncio.AsyncIOMotorCollection.insert_one

    def insert_one(self, document, *args, **kwargs):
        if self.name == "messages":
            session = kwargs.get("session")
            inserts.append((document.get("id"), bool(session is not None and session.in_transaction)))
        return original(self, document, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "insert_one", insert_one)
    return inserts


def _counts(db):
    """Rows in every collection but the send commands', so a settle that wrote anything else would show."""
    return {name: db[name].count_documents({}) for name in db.list_collection_names()
            if name != "message_send_commands" and not name.startswith("system.")}


def _stall_compose(monkeypatch, during):
    """Run ``during(db, actor)`` once, inside compose_message after every gate and before the store: a send that stalls
    in compose for longer than the window."""
    from core import provider_messaging
    original = provider_messaging.delivery_policy_record
    fired = []

    async def stalled(db_, **kwargs):
        if not fired:
            fired.append(True)
            await during(db_, kwargs["actor_user"])
        return await original(db_, **kwargs)

    monkeypatch.setattr(provider_messaging, "delivery_policy_record", stalled)
    return fired


# --- the claim records when it was made and which files it asked for ------------------------------------------------


def test_the_claim_records_when_it_was_made_and_the_sorted_files_it_asked_for(client, replica_set):
    db = replica_set
    _seed(db)
    first, second = _confirmed(client, _admin()), _confirmed(client, _admin())
    before = datetime.now(timezone.utc)
    sent = _send(client, sorted([first, second], reverse=True), request_id="r12-claim-files")
    assert sent.status_code == 200, sent.text
    plain = _send(client, [], subject="No files", request_id="r12-claim-plain")
    assert plain.status_code == 200, plain.text
    with_files, without = _command(db, "r12-claim-files"), _command(db, "r12-claim-plain")
    assert with_files.get("attachment_ids") == sorted([first, second]), with_files
    assert without.get("attachment_ids") == [], without
    for command in (with_files, without):
        claimed = datetime.fromisoformat(command["claimed_at"])
        assert claimed.tzinfo is not None and before - timedelta(seconds=5) <= claimed <= datetime.now(timezone.utc)


# --- the three endings ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("by", ["receipt", "retry"])
def test_an_old_pending_send_whose_message_is_stored_reads_as_sent_and_completes_its_command(
        client, replica_set, monkeypatch, by):
    db = replica_set
    _seed(db)
    _stuck(client, monkeypatch, "r12-sent", subject="Stored")
    message_id = _stored_message(db, "r12-sent")
    _age(db, "r12-sent")
    if by == "receipt":
        assert _receipt(client, "r12-sent") == {"state": "completed", "result": {"id": message_id}}
    else:
        again = _send(client, [], subject="Stored", request_id="r12-sent")
        assert again.status_code == 200 and again.json()["id"] == message_id, again.text
    command = _command(db, "r12-sent")
    assert (command["state"], command.get("resource_id")) == ("completed", message_id), command
    assert db.messages.count_documents({"send_command_key": _key("r12-sent")}) == 1


@pytest.mark.parametrize("by", ["receipt", "retry"])
def test_an_old_pending_send_with_no_message_and_its_own_free_files_reads_not_stored_and_can_be_sent_again(
        client, replica_set, monkeypatch, by):
    db = replica_set
    _seed(db)
    att = _confirmed(client, _admin())
    _stuck(client, monkeypatch, "r12-unsent", [att], subject="Draft")
    _age(db, "r12-unsent")
    if by == "retry":
        again = _send(client, [att], subject="Draft", request_id="r12-unsent")
        assert again.status_code == 409 and again.json()["detail"] == COMMAND_PENDING, again.text
    assert _receipt(client, "r12-unsent") == NOT_STORED_RECEIPT
    command = _command(db, "r12-unsent")
    assert (command["state"], command.get("reason")) == ("rejected", "not_stored"), command
    # The draft's files are kept, free, and a send with a new request id sends.
    assert db.message_attachments.find_one({"id": att})["message_id"] is None
    resent = _send(client, [att], subject="Draft", request_id="r12-unsent-2")
    assert resent.status_code == 200, resent.text
    assert db.messages.count_documents({"subject": "Draft"}) == 1
    assert db.message_attachments.find_one({"id": att})["message_id"] == resent.json()["id"]


@pytest.mark.parametrize("change", ["bound_elsewhere", "another_uploaders", "gone"])
def test_an_old_pending_send_whose_file_is_not_its_own_free_file_stays_pending(client, replica_set, monkeypatch,
                                                                               change):
    db = replica_set
    _seed(db)
    att = _confirmed(client, _admin())
    _stuck(client, monkeypatch, "r12-held", [att])
    _age(db, "r12-held")
    original = db.message_attachments.find_one({"id": att}, {"_id": 0})
    if change == "bound_elsewhere":
        db.message_attachments.update_one({"id": att}, {"$set": {"message_id": "msg-elsewhere"}})
    elif change == "another_uploaders":
        db.message_attachments.update_one({"id": att}, {"$set": {"uploader_user_id": "r12_someone_else"}})
    else:
        db.message_attachments.delete_one({"id": att})
    assert _receipt(client, "r12-held") == PENDING_RECEIPT
    again = _send(client, [att], subject="Stuck", request_id="r12-held")
    assert again.status_code == 409 and again.json()["detail"] == COMMAND_PENDING
    assert _command(db, "r12-held")["state"] == "pending"
    # Control: with its own free file back, the same claim settles.
    db.message_attachments.delete_one({"id": att})
    db.message_attachments.insert_one(original)
    assert _receipt(client, "r12-held") == NOT_STORED_RECEIPT


def test_a_young_pending_send_is_left_as_it_is(client, replica_set, monkeypatch):
    db = replica_set
    _seed(db)
    _stuck(client, monkeypatch, "r12-young")
    _age(db, "r12-young", WINDOW - 30)
    assert _receipt(client, "r12-young") == PENDING_RECEIPT
    assert _send(client, [], subject="Stuck", request_id="r12-young").status_code == 409
    assert _command(db, "r12-young")["state"] == "pending"
    # Control: the same claim, once past the window, settles.
    _age(db, "r12-young")
    assert _receipt(client, "r12-young") == NOT_STORED_RECEIPT


def test_a_claim_made_before_this_change_with_no_claimed_at_is_left_pending(client, replica_set, monkeypatch):
    db = replica_set
    _seed(db)
    _stuck(client, monkeypatch, "r12-old-claim")
    db.message_send_commands.update_one({"_id": _key("r12-old-claim")}, {"$unset": {"claimed_at": "", "attachment_ids": ""}})
    assert _receipt(client, "r12-old-claim") == PENDING_RECEIPT
    assert _send(client, [], subject="Stuck", request_id="r12-old-claim").status_code == 409
    command = _command(db, "r12-old-claim")
    assert command["state"] == "pending" and "claimed_at" not in command, command
    # Control: the same claim, had it recorded an old claim time and its (no) files, settles.
    db.message_send_commands.update_one({"_id": _key("r12-old-claim")},
                                        {"$set": {"claimed_at": _ago(WINDOW + 50), "attachment_ids": []}})
    assert _receipt(client, "r12-old-claim") == NOT_STORED_RECEIPT


def test_settling_never_sends_notifies_or_audits(client, replica_set, monkeypatch):
    db = replica_set
    _seed(db)
    att = _confirmed(client, _admin())
    _stuck(client, monkeypatch, "r12-quiet-unsent", [att], subject="Quiet")
    _stuck(client, monkeypatch, "r12-quiet-sent", subject="Quiet stored")
    _stored_message(db, "r12-quiet-sent", "msg-r12-quiet", subject="Quiet stored")
    _age(db, "r12-quiet-unsent")
    _age(db, "r12-quiet-sent")
    from core import audit, message_notices, message_outcomes
    called = []
    for module, name in ((audit, "record"), (audit, "record_required"), (message_notices, "emit"),
                         (message_outcomes, "record_send")):
        original = getattr(module, name)

        async def spy(*args, _name=name, _original=original, **kwargs):
            called.append(_name)
            return await _original(*args, **kwargs)
        monkeypatch.setattr(module, name, spy)
    before = _counts(db)
    assert _receipt(client, "r12-quiet-unsent") == NOT_STORED_RECEIPT
    assert _send(client, [att], subject="Quiet", request_id="r12-quiet-unsent").status_code == 409
    assert _receipt(client, "r12-quiet-sent")["state"] == "completed"
    assert _send(client, [], subject="Quiet stored", request_id="r12-quiet-sent").status_code == 200
    assert (_command(db, "r12-quiet-unsent")["state"], _command(db, "r12-quiet-sent")["state"]) == (
        "rejected", "completed")
    assert _counts(db) == before
    assert called == []


def test_settling_runs_only_where_a_receipt_is_read_or_the_same_send_is_retried():
    """Nothing settles a pending send at startup or as a sweep: the settle is referred to only where a receipt is read
    (``message_receipt``) and where the same send is retried (``send_message_once``)."""
    found = set()

    class Visitor(ast.NodeVisitor):
        def __init__(self, path):
            self.path, self.stack = path, []

        def _function(self, node):
            self.stack.append(node.name)
            self.generic_visit(node)
            self.stack.pop()

        visit_FunctionDef = visit_AsyncFunctionDef = _function

        def visit_Name(self, node):
            if node.id == "settle_from_store":
                found.add((self.path, self.stack[0] if self.stack else "<module>"))

        def visit_Attribute(self, node):
            if node.attr == "settle_from_store":
                found.add((self.path, self.stack[0] if self.stack else "<module>"))
            self.generic_visit(node)

    for path in sorted(BACKEND.rglob("*.py")):
        relative = path.relative_to(BACKEND).as_posix()
        if relative.startswith("tests/"):
            continue
        Visitor(relative).visit(ast.parse(path.read_text(encoding="utf-8")))
    assert found == {("core/communication_commands.py", "message_receipt"),
                     ("core/communication_commands.py", "send_message_once")}, found


# --- option (c): every send with a command key stores in one transaction, with a pending-only completion ------------


def test_a_late_try_without_files_after_its_command_was_settled_stores_nothing(client, replica_set, monkeypatch):
    db = replica_set
    _seed(db)

    async def settled_meanwhile(db_, actor):
        # The send stalled past its window, and its command was settled as not sent (by a read of its receipt).
        await db_.message_send_commands.update_one({"_id": _key("r12-late"), "state": "pending"},
                                                   {"$set": {"state": "rejected", "reason": "not_stored"}})

    fired = _stall_compose(monkeypatch, settled_meanwhile)
    answered = _send(client, [], subject="Late", request_id="r12-late")
    assert fired == [True]
    assert answered.status_code == 503, answered.text
    assert answered.json()["detail"] == NOT_SENT
    assert db.messages.count_documents({"subject": "Late"}) == 0
    assert db.notifications.count_documents({}) == 0
    assert _receipt(client, "r12-late") == NOT_STORED_RECEIPT


def test_a_send_whose_receipt_settles_it_while_compose_stalls_stores_nothing(client, replica_set, monkeypatch):
    """The review's stalled-compose case: the send stalls in compose past its window, a read of its receipt settles it
    as not sent, and then the send reaches its store."""
    db = replica_set
    _seed(db)
    from core import communication_commands

    async def receipt_read_meanwhile(db_, actor):
        await db_.message_send_commands.update_one({"_id": _key("r12-stall")}, {"$set": {"claimed_at": _ago(WINDOW + 5)}})
        await communication_commands.message_receipt(db_, actor, "r12-stall")

    _stall_compose(monkeypatch, receipt_read_meanwhile)
    answered = _send(client, [], subject="Stalled", request_id="r12-stall")
    assert answered.status_code == 503, answered.text
    assert answered.json()["detail"] == NOT_SENT
    assert db.messages.count_documents({"subject": "Stalled"}) == 0
    assert _receipt(client, "r12-stall") == NOT_STORED_RECEIPT


def test_a_resend_after_not_sent_stores_exactly_one_message(client, replica_set, monkeypatch):
    db = replica_set
    _seed(db)
    from core import communication_commands, provider_messaging
    from core.helpers import new_id
    resent = {}

    async def settled_and_sent_again(db_, actor):
        # Past the window the sender checks the message: it reads "not sent", so they send it again (a new request id).
        await db_.message_send_commands.update_one({"_id": _key("r12-first")}, {"$set": {"claimed_at": _ago(WINDOW + 5)}})
        resent["receipt"] = await communication_commands.message_receipt(db_, actor, "r12-first")
        resent["message"] = await communication_commands.send_message_once(
            db_, actor, {"subject": "Twice?", "body": "Bring Comet in", "attachment_ids": [], "request_id": "r12-again"},
            None, new_id=new_id, compose=provider_messaging.compose_message)

    _stall_compose(monkeypatch, settled_and_sent_again)
    first = _send(client, [], subject="Twice?", request_id="r12-first")
    assert resent["message"]["id"]
    assert db.messages.count_documents({"subject": "Twice?"}) == 1
    assert first.status_code == 503 and first.json()["detail"] == NOT_SENT, first.text
    assert resent["receipt"] == NOT_STORED_RECEIPT
    assert db.messages.find_one({"subject": "Twice?"})["id"] == resent["message"]["id"]


def test_a_settle_between_the_insert_and_the_completion_leaves_nothing_stored(client, replica_set, monkeypatch):
    """The receipt is read, past the window, after the send's insert and before its command's completion: the settle
    can't see an insert that hasn't committed, so it declines the command, and the send's completion then matches
    nothing: nothing is stored and the command reads "not sent"."""
    db = replica_set
    _seed(db)
    from core import communication_commands
    original = motor.motor_asyncio.AsyncIOMotorCollection.update_one
    fired = []

    async def update_one(self, filter, update, *args, **kwargs):
        if (self.name == "message_send_commands" and (update.get("$set") or {}).get("state") == "completed"
                and not fired):
            fired.append(True)
            await self.update_one({"_id": _key("r12-between")}, {"$set": {"claimed_at": _ago(WINDOW + 5)}})
            await communication_commands.message_receipt(self.database, dict(SENDER), "r12-between")
        return await original(self, filter, update, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "update_one", update_one)
    answered = _send(client, [], subject="Between", request_id="r12-between")
    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "update_one", original)
    assert fired == [True]
    assert answered.status_code == 503, answered.text
    assert answered.json()["detail"] == NOT_SENT
    assert db.messages.count_documents({"subject": "Between"}) == 0
    command = _command(db, "r12-between")
    assert (command["state"], command.get("reason")) == ("rejected", "not_stored"), command
    assert _receipt(client, "r12-between") == NOT_STORED_RECEIPT


_LATE_INSERT_THEN_CRASH = r"""
import asyncio, json, os, sys
sys.path.insert(0, sys.argv[1])
import motor.motor_asyncio as m

original = m.AsyncIOMotorCollection.insert_one

async def late_then_die(self, document, *args, **kwargs):
    if self.name != "messages":
        return await original(self, document, *args, **kwargs)
    # The send stalled past its window and was settled as not sent; its insert lands late, then the process dies
    # before the command's completion.
    await self.database.message_send_commands.update_one(
        {"_id": document["send_command_key"], "state": "pending"},
        {"$set": {"state": "rejected", "reason": "not_stored"}})
    await original(self, document, *args, **kwargs)
    session = kwargs.get("session")
    print(json.dumps({"lsid": session.session_id["id"].hex() if session is not None else None}), flush=True)
    os._exit(17)

m.AsyncIOMotorCollection.insert_one = late_then_die

async def main():
    from core.communication_commands import send_message_once
    from core.provider_messaging import compose_message
    client = m.AsyncIOMotorClient(os.environ["MONGO_URL"])
    db = client[os.environ["DB_NAME"]]
    user = await db.users.find_one({"id": "r12_admin"}, {"_id": 0})
    await send_message_once(db, user, {"subject": "Crashed", "body": "x", "attachment_ids": [],
                                       "request_id": sys.argv[2]}, None, new_id=lambda: "msg-r12-crashed",
                            compose=compose_message)
    print(json.dumps({"returned": True}), flush=True)

asyncio.run(main())
"""


def test_a_late_insert_and_then_a_crash_cannot_leave_a_message_beside_a_declined_command(client, replica_set):
    db = replica_set
    _seed(db)
    died = {}
    try:
        done = subprocess.run([sys.executable, "-c", _LATE_INSERT_THEN_CRASH, str(BACKEND), "r12-crash"],
                              env=dict(os.environ), cwd=str(BACKEND), capture_output=True, text=True, timeout=300)
        assert done.returncode == 17, (done.returncode, done.stdout[-2000:], done.stderr[-4000:])
        died = json.loads(done.stdout.strip().splitlines()[-1])
    finally:
        # The server ends the dead process's open transaction by itself after its lifetime; this ends it now.
        if died.get("lsid"):
            db.client.admin.command("killSessions", [{"id": Binary(bytes.fromhex(died["lsid"]), 4)}])
    assert db.messages.count_documents({"id": "msg-r12-crashed"}) == 0
    command = _command(db, "r12-crash")
    assert (command["state"], command.get("reason")) == ("rejected", "not_stored"), command
    assert _receipt(client, "r12-crash") == NOT_STORED_RECEIPT


def test_the_requests_own_refusal_after_its_command_was_settled_does_not_move_it(client, replica_set, monkeypatch):
    """Q6: the refusal write (``rejected`` with ``status_code``) is pending-only too."""
    db = replica_set
    _seed(db)
    from core import provider_messaging
    original = provider_messaging.members_of_barn

    async def settled_then_refused(db_, user_ids, barn_id):
        await db_.message_send_commands.update_one({"_id": _key("r12-refused"), "state": "pending"},
                                                   {"$set": {"state": "rejected", "reason": "not_stored"}})
        return await original(db_, user_ids, barn_id)

    monkeypatch.setattr(provider_messaging, "members_of_barn", settled_then_refused)
    refused = _send(client, [], subject="Nobody", to_user_id="r12_nobody", request_id="r12-refused")
    assert refused.status_code == 422 and refused.json()["detail"]["code"] == "NO_ELIGIBLE_RECIPIENT", refused.text
    command = _command(db, "r12-refused")
    assert command.get("status_code") is None, command
    assert (command["state"], command.get("reason")) == ("rejected", "not_stored")
    assert _receipt(client, "r12-refused") == NOT_STORED_RECEIPT


def _fail_commit(session, error):
    """What a commit the server aborted leaves: pymongo reads the transaction as committed, and the server's
    transaction is ended."""
    import pymongo
    from pymongo.client_session import _TxnState
    delegate = session.delegate
    lsid = delegate._server_session.session_id["id"].hex()
    delegate._transaction.state = _TxnState.COMMITTED
    delegate._server_session.mark_dirty()
    with pymongo.MongoClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=5000) as server:
        server.admin.command("killSessions", [{"id": Binary(bytes.fromhex(lsid), 4)}])
    raise error


@pytest.mark.parametrize("files", [False, True], ids=["no_files", "files"])
@pytest.mark.parametrize("where", ["before_commit", "at_commit"])
def test_a_transient_transaction_error_met_once_is_tried_again_and_the_message_sends(
        client, replica_set, monkeypatch, where, files):
    """A lost connection before the commit (labelled transient inside a transaction), or a commit the server aborted
    after a primary stepdown (NoSuchTransaction, labelled transient, not an unknown commit result): nothing was stored,
    so the send is tried again, as the driver itself never retries a write inside a transaction."""
    db = replica_set
    _seed(db)
    attachment_ids = [_confirmed(client, _admin())] if files else []
    failed = []
    if where == "before_commit":
        insert_one = motor.motor_asyncio.AsyncIOMotorCollection.insert_one

        def lost(self, document, *args, **kwargs):
            if self.name == "messages" and kwargs.get("session") is not None and not failed:
                failed.append(True)
                error = ConnectionFailure("connection to private-host-17:27017 closed")
                error._add_error_label("TransientTransactionError")
                raise error
            return insert_one(self, document, *args, **kwargs)

        monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "insert_one", lost)
    else:
        commit = motor.motor_asyncio.AsyncIOMotorClientSession.commit_transaction

        async def aborted_once(self, *args, **kwargs):
            if not failed:
                failed.append(True)
                error = OperationFailure("Transaction has been aborted.", code=251)
                error._add_error_label("TransientTransactionError")
                _fail_commit(self, error)
            return await commit(self, *args, **kwargs)

        monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "commit_transaction", aborted_once)
    inserts = _record_inserts(monkeypatch)  # installed last, so a try whose insert fails is recorded too
    sent = _send(client, attachment_ids, subject="Transient", request_id=f"r12-transient-{where}-{files}")
    assert sent.status_code == 200, sent.text
    assert [inside for _id, inside in inserts] == [True, True], inserts
    assert failed == [True]
    assert db.messages.count_documents({"subject": "Transient"}) == 1
    command = _command(db, f"r12-transient-{where}-{files}")
    assert (command["state"], command.get("resource_id")) == ("completed", sent.json()["id"])


def test_a_write_conflict_without_files_answers_not_sent_after_the_fourth_try(client, replica_set, monkeypatch):
    """Another transaction holds the send's command (a write conflict). No file is held, so after the fixed number of
    brief tries the send is answered not sent (503), never "a file is busy" (409), and nothing is stored."""
    import pymongo
    db = replica_set
    _seed(db)
    inserts = _record_inserts(monkeypatch)
    holder_client = pymongo.MongoClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=5000)
    holder = holder_client.start_session()
    lock = threading.Lock()

    def release():
        with lock:
            if holder.in_transaction:
                holder.abort_transaction()

    async def held_meanwhile(db_, actor):
        def hold():
            with lock:
                holder.start_transaction()
                holder_client[db.name].message_send_commands.update_one(
                    {"_id": _key("r12-conflict")}, {"$set": {"held": True}}, session=holder)
        await asyncio.get_running_loop().run_in_executor(None, hold)

    _stall_compose(monkeypatch, held_meanwhile)
    timer = threading.Timer(20, release)  # a safety net only: the test releases it itself below
    timer.start()
    try:
        answered = _send(client, [], subject="Conflict", request_id="r12-conflict")
    finally:
        release()
        timer.cancel()
        holder.end_session()
        holder_client.close()
    assert answered.status_code == 503, answered.text
    assert answered.json()["detail"] == NOT_SENT
    assert [inside for _id, inside in inserts] == [True] * 4, inserts
    assert db.messages.count_documents({"subject": "Conflict"}) == 0
    from core import provider_messaging
    assert _wait_for(lambda: not provider_messaging._TRANSACTIONS, 30)  # the decline, made once the row is free
    assert _receipt(client, "r12-conflict") == NOT_STORED_RECEIPT


def test_where_transactions_are_unavailable_a_send_with_a_command_stores_nothing_and_one_without_still_stores(
        client, isolated_app_database, monkeypatch):
    """Without a replica set a send with a command key (a request id) and no files answers not sent (503), stores
    nothing and is declined; a send without one still stores with the plain insert. On a replica set the refusal is
    made where a standalone makes it, on the wire, for every command carrying a transaction."""
    import pymongo.pool
    db = isolated_app_database
    on_a_standalone = not db.client.admin.command("hello").get("setName")
    _seed(db)
    original = pymongo.pool.command
    refused = []
    reply = {"ok": 0, "errmsg": "Transaction numbers are only allowed on a replica set member or mongos", "code": 20,
             "codeName": "IllegalOperation"}

    def standalone(conn, dbname, spec, *args, **kwargs):
        if spec.get("autocommit") is False:
            refused.append((next(iter(spec)), bool(spec.get("startTransaction"))))
            raise OperationFailure(reply["errmsg"], code=20, details=reply)
        return original(conn, dbname, spec, *args, **kwargs)

    if not on_a_standalone:
        monkeypatch.setattr(pymongo.pool, "command", standalone)
    answered = _send(client, [], subject="Standalone", request_id="r12-standalone")
    plain = _send(client, [], subject="Standalone plain")
    monkeypatch.setattr(pymongo.pool, "command", original)
    assert answered.status_code == 503, answered.text
    assert answered.json()["detail"] == NOT_SENT
    if not on_a_standalone:
        assert refused == [("insert", True), ("abortTransaction", False)], refused
    assert db.messages.count_documents({"subject": "Standalone"}) == 0
    assert _receipt(client, "r12-standalone") == NOT_STORED_RECEIPT
    assert plain.status_code == 200, plain.text
    assert db.messages.count_documents({"subject": "Standalone plain"}) == 1


def test_only_a_send_with_a_command_key_runs_in_a_transaction(client, replica_set, monkeypatch):
    """A send without a command key (POST /messages without a request id) keeps the plain insert, outside any
    transaction; the same send with a request id stores in the transaction."""
    db = replica_set
    _seed(db)
    inserts = _record_inserts(monkeypatch)
    plain = _send(client, [], subject="Plain")
    assert plain.status_code == 200, plain.text
    assert inserts == [(plain.json()["id"], False)], inserts
    keyed = _send(client, [], subject="Keyed", request_id="r12-keyed")
    assert keyed.status_code == 200, keyed.text
    assert inserts[1:] == [(keyed.json()["id"], True)], inserts


def test_the_sends_that_carry_no_command_key_keep_the_plain_insert():
    """The provider message and the service-closure question never stamp a command key, so compose_message stores them
    with the plain insert; only a key routes a send through the transaction."""
    import inspect
    from core import provider_messaging, provider_service_closure
    for function in (provider_messaging.send_provider_message, provider_service_closure.ask_question):
        assert "send_command_key" not in inspect.getsource(function), function.__name__
    source = inspect.getsource(provider_messaging.compose_message)
    assert 'if attachment_ids or doc.get("send_command_key"):' in source


# --- tack and consumable notices -----------------------------------------------------------------------------------

TACK_BARN, TACK = "barn_r12t", "/api/tack-recommendations"
CONSUMABLES = "/api/consumable-recommendations"
REC_USERS = {"trainer_r12": "trainer", "owner_r12": "horse_owner"}


def _rec_headers(user):
    return {"Authorization": f"Bearer {create_token(user, REC_USERS[user], TACK_BARN)}",
            "Content-Type": "application/json"}


def _seed_recommendations(db):
    db.barns.insert_one({"id": TACK_BARN, "name": "Rec Barn", "status": "active"})
    for uid, role in REC_USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role,
                             "barn_id": TACK_BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active", "minor_status": "adult"})
    db.horses.insert_one({"id": "h_r12", "barn_id": TACK_BARN, "name": "Comet", "owner_user_id": "owner_r12",
                          "trainer_user_id": "trainer_r12"})


def _recommend(client, kind, rid):
    if kind == "tack":
        body = {"item_name": "Half pad", "category": "pad"}
    else:
        body = {"item_name": "Joint supplement", "kind": "supplement", "how_often": "One scoop daily",
                "instructions": "One scoop in the evening feed."}
    return client.post(TACK if kind == "tack" else CONSUMABLES, headers=_rec_headers("trainer_r12"),
                       json={"request_id": rid, "horse_id": "h_r12", "owner_user_id": "owner_r12", **body})


@pytest.fixture
def recommendations(monkeypatch, replica_set):
    monkeypatch.setenv("FACILITY_FEATURES", "owner_tack,tack_recommendations,consumable_recommendations")
    _seed_recommendations(replica_set)
    return replica_set


@pytest.mark.parametrize("kind", ["tack", "consumable"])
def test_a_notice_whose_send_answer_was_lost_reads_unknown_and_a_replay_settles_it(client, recommendations,
                                                                                    monkeypatch, kind):
    db = recommendations
    from core import provider_messaging
    real = provider_messaging.compose_message

    async def stored_but_answer_lost(*args, **kwargs):
        await real(*args, **kwargs)
        raise HTTPException(503, dict(provider_messaging.MESSAGE_SEND_UNKNOWN))

    with monkeypatch.context() as patch:
        patch.setattr(provider_messaging, "compose_message", stored_but_answer_lost)
        first = _recommend(client, kind, f"r12-{kind}-lost")
    assert first.status_code == 200, first.text
    assert first.json()["notice"]["outcome"] == "unknown", first.json()["notice"]
    # A replay of the same create settles it from the receipt: the message was stored, so it reads as sent.
    replay = _recommend(client, kind, f"r12-{kind}-lost")
    assert replay.status_code == 200 and replay.json()["resolved"] is True, replay.text
    assert replay.json()["notice"]["outcome"] == "sent"
    assert [row["id"] for row in client.get(TACK if kind == "tack" else CONSUMABLES,
                                            headers=_rec_headers("owner_r12")).json()] == [first.json()["id"]]
    assert db.messages.count_documents({"facility_recommendation_id": first.json()["id"]}) == 1


@pytest.mark.parametrize("kind", ["tack", "consumable"])
def test_a_notice_whose_send_answered_not_sent_reads_not_sent(client, recommendations, monkeypatch, kind):
    db = recommendations
    from core import provider_messaging

    async def not_sent(*args, **kwargs):
        raise HTTPException(503, dict(provider_messaging.MESSAGE_NOT_SENT))

    monkeypatch.setattr(provider_messaging, "compose_message", not_sent)
    made = _recommend(client, kind, f"r12-{kind}-not-sent")
    assert made.status_code == 200, made.text
    assert made.json()["notice"]["outcome"] == "not_sent", made.json()["notice"]
    assert db.messages.count_documents({}) == 0


# ---------------- Review of 2d7c17bf ----------------

def _commit_before_the_settles_decline(db, monkeypatch, request_id, message_id):
    """Just before the settle writes its "not stored" decline, the send's own try commits: its message and its completed
    command, as the try's one transaction leaves them. Returns whether it fired."""
    original = motor.motor_asyncio.AsyncIOMotorCollection.update_one
    fired = []

    def update_one(self, filter, update, *args, **kwargs):
        changes = update.get("$set") if isinstance(update, dict) else None
        if (self.name == "message_send_commands" and not fired and isinstance(changes, dict)
                and changes.get("reason") == "not_stored" and "status_code" not in changes):
            fired.append(True)
            _stored_message(db, request_id, message_id, subject="Raced")
            db.message_send_commands.update_one({"_id": _key(request_id)},
                                                {"$set": {"state": "completed", "resource_id": message_id}})
        return original(self, filter, update, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "update_one", update_one)
    return fired


@pytest.mark.parametrize("by", ["receipt", "retry"])
def test_a_try_that_commits_between_the_settles_read_and_its_write_keeps_its_message(client, replica_set, monkeypatch,
                                                                                    by):
    """The settle has read no message (and no file held), then the try commits before the settle writes. The decline
    matches only a pending command, so it misses: the command stays completed with its message, the receipt reads it
    as sent, and the same send retried answers that message, not 409."""
    db = replica_set
    _seed(db)
    _stuck(client, monkeypatch, "r12-race", subject="Raced")
    _age(db, "r12-race")
    fired = _commit_before_the_settles_decline(db, monkeypatch, "r12-race", "msg-r12-raced")
    if by == "receipt":
        assert _receipt(client, "r12-race") == {"state": "completed", "result": {"id": "msg-r12-raced"}}
    else:
        again = _send(client, [], subject="Raced", request_id="r12-race")
        assert again.status_code == 200 and again.json()["id"] == "msg-r12-raced", again.text
    assert fired == [True]
    command = _command(db, "r12-race")
    assert (command["state"], command.get("resource_id"), command.get("reason")) == ("completed", "msg-r12-raced", None)
    assert db.messages.count_documents({"send_command_key": _key("r12-race")}) == 1


def test_a_settle_write_that_cannot_land_in_time_leaves_the_send_pending(client, replica_set, monkeypatch):
    """A settle's write can wait behind a try's transaction still open on the server. It is bounded as the
    not-stored decline is (``NOT_STORED_WRITE_SECONDS``), and one that times out leaves the send pending with today's
    words, never an error."""
    import pymongo
    from pymongo import _csot
    from core import communication_commands
    db = replica_set
    _seed(db)
    _stuck(client, monkeypatch, "r12-slow", subject="Slow")
    _age(db, "r12-slow")
    original = motor.motor_asyncio.AsyncIOMotorCollection.update_one
    bounds = []

    def update_one(self, filter, update, *args, **kwargs):
        changes = update.get("$set") if isinstance(update, dict) else None
        if self.name == "message_send_commands" and isinstance(changes, dict) and changes.get("reason") == "not_stored":
            bounds.append(_csot.get_timeout())
            raise pymongo.errors.ExecutionTimeout("operation exceeded time limit", 50)
        return original(self, filter, update, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "update_one", update_one)
    # An error that escapes the route is answered as the 500 a person would get, so it fails the status check below
    # instead of being raised through the test client.
    monkeypatch.setattr(client._transport, "raise_server_exceptions", False)
    answer = client.get("/api/messages/send-receipts/r12-slow", headers=_admin())
    assert answer.status_code == 200, answer.text
    assert answer.json() == PENDING_RECEIPT
    assert len(bounds) == 1 and bounds[0] is not None
    assert 0 < bounds[0] <= communication_commands.NOT_STORED_WRITE_SECONDS
    assert _command(db, "r12-slow")["state"] == "pending"

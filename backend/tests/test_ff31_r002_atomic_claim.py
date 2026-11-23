"""FF-31-R002 PR A: a message's attachment claim, its insert and the files' barn stamp are one transaction.

Before this, compose_message claimed the files (bound them to the new message id), then stored the message, then
stamped the files with the message's barn, as three separate writes. A process that died between the claim and the
insert left the files bound to a message that was never stored: every resend refused them as already sent, the
composer showed them as consumed, and nothing ever freed them (lead's follow-up, 11 Nov 2026).

With COMMS_FEATURES=attachment_atomic_claim the three writes commit together or not at all. With it off, the path is
exactly today's, crash window included; the tests named ``test_switch_off_...`` pin that.

A real process death is simulated in a child process that exits (``os._exit``) between the claim and the insert; the
parent then reads what was committed. The dead child's open transaction is ended with ``killSessions``, which is what
the server does by itself once the transaction's lifetime (60 s by default) runs out.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import motor.motor_asyncio
import pytest
from bson.binary import Binary
from pymongo.errors import OperationFailure

from core.auth import create_token

BACKEND = Path(__file__).resolve().parents[1]
BARN = "barn_r002a"
PDF = {"filename": "schedule.pdf", "mime_type": "application/pdf", "byte_size": 1234}
SWITCH = "attachment_atomic_claim"


def _headers(user_id: str, role: str, barn: str = BARN):
    return {"Authorization": f"Bearer {create_token(user_id, role, barn)}"}


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "R002A Barn", "status": "active"})
    db.barn.insert_one({"id": BARN, "name": "R002A Barn", "timezone": "UTC"})
    db.users.insert_one({"id": "r2a_admin", "email": "r2a_admin@example.test", "full_name": "r2a_admin", "role": "admin",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})


def _confirmed(client, headers):
    made = client.post("/api/messages/attachments/upload-intent", headers=headers, json=PDF)
    assert made.status_code == 201, made.text
    attachment_id = made.json()["attachment"]["id"]
    confirmed = client.post(f"/api/messages/attachments/{attachment_id}/confirm", headers=headers,
                            json={"byte_size": PDF["byte_size"]})
    assert confirmed.status_code == 200, confirmed.text
    return attachment_id


def _send(client, headers, attachment_ids, subject="Farrier Friday"):
    return client.post("/api/messages", headers=headers,
                       json={"subject": subject, "body": "Bring Comet in", "attachment_ids": attachment_ids})


def _record_writes(monkeypatch):
    """Record every message_attachments update and messages insert, with whether it ran inside a transaction."""
    calls = []
    original_update, original_insert = (motor.motor_asyncio.AsyncIOMotorCollection.update_many,
                                        motor.motor_asyncio.AsyncIOMotorCollection.insert_one)

    def update_many(self, filter, update, *args, **kwargs):
        if self.name == "message_attachments":
            session = kwargs.get("session")
            calls.append(("claim_or_stamp", dict(update.get("$set") or {}), bool(session and session.in_transaction)))
        return original_update(self, filter, update, *args, **kwargs)

    def insert_one(self, document, *args, **kwargs):
        if self.name == "messages":
            session = kwargs.get("session")
            calls.append(("insert", document.get("id"), bool(session and session.in_transaction)))
        return original_insert(self, document, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "update_many", update_many)
    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "insert_one", insert_one)
    return calls


_CRASH = r"""
import asyncio, json, os, sys
sys.path.insert(0, sys.argv[1])
import motor.motor_asyncio as m

original = m.AsyncIOMotorCollection.insert_one

def die(self, document, *args, **kwargs):
    if self.name == "messages":
        session = kwargs.get("session")
        lsid = session.session_id["id"].hex() if session is not None else None
        print(json.dumps({"lsid": lsid}), flush=True)
        os._exit(17)  # the process dies after the claim, before the message is stored
    return original(self, document, *args, **kwargs)

m.AsyncIOMotorCollection.insert_one = die

async def main():
    from core.provider_messaging import compose_message
    client = m.AsyncIOMotorClient(os.environ["MONGO_URL"])
    db = client[os.environ["DB_NAME"]]
    user = await db.users.find_one({"id": "r2a_admin"}, {"_id": 0})
    await compose_message(db, user, {"subject": "Crash", "body": "x", "attachment_ids": [sys.argv[2]]}, None,
                          new_id=lambda: "msg-never-stored")
    print(json.dumps({"returned": True}), flush=True)

asyncio.run(main())
"""


def _die_between_claim_and_insert(attachment_id, switch_on):
    env = dict(os.environ)
    if switch_on:
        env["COMMS_FEATURES"] = SWITCH
    else:
        env.pop("COMMS_FEATURES", None)
    done = subprocess.run([sys.executable, "-c", _CRASH, str(BACKEND), attachment_id], env=env, cwd=str(BACKEND),
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 17, (done.returncode, done.stdout[-2000:], done.stderr[-4000:])
    return json.loads(done.stdout.strip().splitlines()[-1])


def _end_dead_session(db, lsid):
    db.client.admin.command("killSessions", [{"id": Binary(bytes.fromhex(lsid), 4)}])


# --- switch on ---------------------------------------------------------------------------------------------------


def test_a_process_that_dies_between_claim_and_insert_leaves_the_file_free_and_no_message(
        client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)

    died = _die_between_claim_and_insert(att, switch_on=True)

    assert db.message_attachments.find_one({"id": att})["message_id"] is None
    assert db.messages.count_documents({"id": "msg-never-stored"}) == 0
    assert died["lsid"], "the claim and the insert ran in one session"

    # Once the server ends the dead transaction, the same file sends.
    _end_dead_session(db, died["lsid"])
    monkeypatch.setenv("COMMS_FEATURES", SWITCH)
    again = _send(client, admin, [att])
    assert again.status_code == 200, again.text
    assert db.message_attachments.find_one({"id": att})["message_id"] == again.json()["id"]


def test_the_claim_insert_and_barn_stamp_run_in_one_transaction(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    monkeypatch.setenv("COMMS_FEATURES", SWITCH)
    calls = _record_writes(monkeypatch)

    sent = _send(client, admin, [att])
    assert sent.status_code == 200, sent.text
    message_id = sent.json()["id"]
    # One claim that binds the message and the barn together, then the insert, both inside the transaction, and
    # no write to the files after the message is stored.
    assert calls == [("claim_or_stamp", {"message_id": message_id, "barn_id": BARN}, True),
                     ("insert", message_id, True)]
    row = db.message_attachments.find_one({"id": att})
    assert (row["message_id"], row["barn_id"]) == (message_id, BARN)
    stored = db.messages.find_one({"id": message_id})
    assert stored["barn_id"] == BARN and [a["id"] for a in stored["attachments"]] == [att]


def test_a_failed_message_write_inside_the_transaction_leaves_the_files_free(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    monkeypatch.setenv("COMMS_FEATURES", SWITCH)
    calls = _record_writes(monkeypatch)
    original = motor.motor_asyncio.AsyncIOMotorCollection.insert_one

    def failing(self, document, *args, **kwargs):
        if self.name == "messages":
            raise RuntimeError("write lost")
        return original(self, document, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "insert_one", failing)
    with pytest.raises(RuntimeError):
        client.post("/api/messages", headers=admin, json={"subject": "Lost", "body": "x", "attachment_ids": [att]})
    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "insert_one", original)

    # Nothing was committed, so nothing had to be undone: the only write to the files is the claim itself, in the
    # transaction, and no compensating "release" write (which could itself be lost) was needed.
    assert [c for c in calls if c[0] == "claim_or_stamp"] == [("claim_or_stamp", {"message_id": calls[0][1]["message_id"],
                                                                                   "barn_id": BARN}, True)]
    assert db.message_attachments.find_one({"id": att})["message_id"] is None
    assert db.messages.count_documents({"subject": "Lost"}) == 0
    assert _send(client, admin, [att]).status_code == 200


RIVALS = {
    # another send binds the file
    "another_message": {"message_id": "msg-rival"},
    # a protected participant reply takes the file
    "participant_reply": {"inbox_root_id": "root-rival"},
    # the file stops being a finished upload (discarded)
    "no_longer_uploaded": {"status": "discarded"},
}


@pytest.mark.parametrize("rival", sorted(RIVALS))
def test_a_send_that_loses_a_file_during_the_send_stores_nothing_and_frees_what_it_claimed(
        client, isolated_app_database, monkeypatch, rival):
    """Between the send's check and its claim, something else changes one of its two files."""
    db = isolated_app_database
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    won, lost = _confirmed(client, admin), _confirmed(client, admin)
    monkeypatch.setenv("COMMS_FEATURES", SWITCH)
    calls = _record_writes(monkeypatch)
    original = motor.motor_asyncio.AsyncIOMotorCollection.update_many

    def rival_first(self, filter, update, *args, **kwargs):
        if self.name == "message_attachments" and filter.get("message_id", "absent") is None:
            db.message_attachments.update_one({"id": lost}, {"$set": RIVALS[rival]})
        return original(self, filter, update, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "update_many", rival_first)
    refused = _send(client, admin, [won, lost], subject="Loser")
    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "update_many", original)

    assert refused.status_code == 422
    assert refused.json()["detail"] == "An attachment was not found, not finished uploading, or already sent"
    # The partial claim of ``won`` was never committed, so no release write was needed.
    assert [c[2] for c in calls] == [True] and set(calls[0][1]) == {"message_id", "barn_id"}
    assert db.messages.count_documents({"subject": "Loser"}) == 0
    rows = {r["id"]: r["message_id"] for r in db.message_attachments.find({"id": {"$in": [won, lost]}})}
    assert rows == {won: None, lost: RIVALS[rival].get("message_id")}
    again = _send(client, admin, [won])
    assert again.status_code == 200 and db.message_attachments.find_one({"id": won})["message_id"] == again.json()["id"]


def test_where_transactions_are_unavailable_the_send_answers_unknown_and_stores_nothing(
        client, isolated_app_database, monkeypatch):
    """A standalone MongoDB refuses transactions: the send says its outcome needs checking and leaves the files free."""
    db = isolated_app_database
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    monkeypatch.setenv("COMMS_FEATURES", SWITCH)
    original = motor.motor_asyncio.AsyncIOMotorCollection.update_many

    def standalone(self, filter, update, *args, **kwargs):
        if self.name == "message_attachments" and kwargs.get("session") is not None:
            raise OperationFailure("Transaction numbers are only allowed on a replica set member or mongos", code=20)
        return original(self, filter, update, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "update_many", standalone)
    answered = _send(client, admin, [att], subject="Standalone")
    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "update_many", original)

    assert answered.status_code == 503
    assert answered.json()["detail"] == {
        "code": "message_send_unknown",
        "message": "We couldn't confirm this message was sent. Check Messages before sending it again."}
    assert db.messages.count_documents({"subject": "Standalone"}) == 0
    assert db.message_attachments.find_one({"id": att})["message_id"] is None


def test_switch_on_leaves_a_message_without_attachments_as_before(client, isolated_app_database, monkeypatch):
    """A pin of unchanged behaviour: no files, no transaction, one plain insert, with the switch on."""
    db = isolated_app_database
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    monkeypatch.setenv("COMMS_FEATURES", SWITCH)
    calls = _record_writes(monkeypatch)
    sent = _send(client, admin, [], subject="No files")
    assert sent.status_code == 200, sent.text
    assert calls == [("insert", sent.json()["id"], False)]


# --- switch off: today's path, unchanged ---------------------------------------------------------------------------


def test_switch_off_path_is_unchanged_claim_insert_and_stamp_are_three_writes_outside_a_transaction(
        client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    calls = _record_writes(monkeypatch)

    sent = _send(client, admin, [att])
    assert sent.status_code == 200, sent.text
    message_id = sent.json()["id"]
    assert calls == [("claim_or_stamp", {"message_id": message_id}, False),
                     ("insert", message_id, False),
                     ("claim_or_stamp", {"barn_id": BARN}, False)]


def test_switch_off_path_is_unchanged_a_process_that_dies_between_claim_and_insert_strands_the_file(
        client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)

    died = _die_between_claim_and_insert(att, switch_on=False)

    assert died["lsid"] is None  # no session: the claim had already been written
    assert db.message_attachments.find_one({"id": att})["message_id"] == "msg-never-stored"
    assert db.messages.count_documents({"id": "msg-never-stored"}) == 0

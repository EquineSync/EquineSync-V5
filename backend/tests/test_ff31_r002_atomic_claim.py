"""FF-31-R002 PR A: a message's attachment claim, its insert and the files' barn stamp are one transaction.

Before this, compose_message claimed the files (bound them to the new message id), then stored the message, then
stamped the files with the message's barn, as three separate writes. A process that died between the claim and the
insert left the files bound to a message that was never stored: every resend refused them as already sent, the
composer showed them as consumed, and nothing ever freed them (lead's follow-up, 11 Nov 2026).

Now, for every send with files, the claim and the insert commit together or not at all (the lead's Q32 ruling: a fix
to behaviour that is live today goes in unswitched). A file another unfinished transaction holds is retried a few
times, briefly, then answered as busy. The tests that fail on the old path are the transaction's counterparts of the
crash window: ``test_the_claim_insert_and_barn_stamp_run_in_one_transaction``,
``test_a_process_that_dies_between_claim_and_insert_leaves_the_file_free_and_no_message`` and
``test_a_request_cancelled_between_claim_and_insert_leaves_the_file_free``.

A real process death is simulated in a child process that exits (``os._exit``) between the claim and the insert; the
parent then reads what was committed. The dead child's open transaction is ended with ``killSessions``, which is what
the server does by itself once the transaction's lifetime (60 s by default) runs out.

Transactions need a replica set. CI starts one; on a standalone server these tests are skipped locally and fail in CI.
A server without transactions fails closed:
``test_where_transactions_are_unavailable_the_send_answers_not_sent_and_stores_nothing``.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import motor.motor_asyncio
import pymongo.client_session
import pytest
from bson.binary import Binary
from pymongo.errors import ConnectionFailure, OperationFailure, PyMongoError, ServerSelectionTimeoutError

from core.auth import create_token

BACKEND = Path(__file__).resolve().parents[1]
BARN = "barn_r002a"
PDF = {"filename": "schedule.pdf", "mime_type": "application/pdf", "byte_size": 1234}
UNKNOWN = {"code": "message_send_unknown",
           "message": "We couldn't confirm this message was sent. Check the message to see whether it went through."}
BUSY = {"code": "attachment_busy",
        "message": "One of these files is still held by a send that hasn't finished. Try again in a minute."}
NOT_SENT = {"code": "message_not_sent",
            "message": "This message wasn't sent: it couldn't be stored just now. Check the message, then send it "
                       "again."}
ATTEMPTS, PAUSES = 4, (0.05, 0.15, 0.4)
NOT_STORED_RECEIPT = {"state": "rejected",
                      "message": "This send didn't go through and nothing was stored. Send it again when you're "
                                 "ready."}


@pytest.fixture(autouse=True)
def _no_transaction_outlives_the_test():
    """Every message transaction started by a test has ended before the next test starts (a transaction that outlived
    its cancelled request still writes to the shared database until it ends)."""
    yield
    from core import provider_messaging
    assert _wait_for(lambda: not provider_messaging._TRANSACTIONS, 20), provider_messaging._TRANSACTIONS


# Driver operations a test held on Motor's worker thread (``_hold_in_the_driver``), each set once it has finished.
_HELD_OPERATIONS: list = []
# How long, in all, a test's teardown waits for them before stopping the run.
_HELD_WAIT_SECONDS = 60


@pytest.fixture
def replica_set(isolated_app_database):
    """The application database, on a server that runs transactions. Torn down before the database is cleared, it
    first waits for every driver operation a test held to finish, and for every transaction the test started (one may
    outlive its cancelled request) to end. Held operations run on the driver's own thread, which the transaction
    registry doesn't see, so the database is not cleared under one: they are waited for up to 60 s in all (each is
    bounded by its hold's 10 s and the driver's own timeouts). One still running after that (a stalled server) stops
    the whole run, failing it: this database is shared with every later test, so none may run while that operation
    can still write to it, and the run never hangs."""
    if not isolated_app_database.client.admin.command("hello").get("setName"):
        if os.environ.get("GITHUB_ACTIONS") or os.environ.get("CI"):
            pytest.fail("These tests need a MongoDB replica set; CI starts one.")
        pytest.skip("Needs a MongoDB replica set: a standalone server refuses transactions.")
    yield isolated_app_database
    held, _HELD_OPERATIONS[:] = list(_HELD_OPERATIONS), []
    deadline = time.monotonic() + _HELD_WAIT_SECONDS
    unfinished = [operation for operation in held if not operation.wait(max(deadline - time.monotonic(), 0))]
    if unfinished:
        pytest.exit(f"{len(unfinished)} held driver operation(s) still running after {_HELD_WAIT_SECONDS} s: the run "
                    "stops, so no later test shares the database with them", returncode=1)
    from core import provider_messaging
    assert _wait_for(lambda: not provider_messaging._TRANSACTIONS, 20), provider_messaging._TRANSACTIONS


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


def _send(client, headers, attachment_ids, subject="Farrier Friday", **extra):
    return client.post("/api/messages", headers=headers,
                       json={"subject": subject, "body": "Bring Comet in", "attachment_ids": attachment_ids, **extra})


def _session_id(session):
    return session.session_id["id"].hex() if session is not None else None


def _transaction_number(session):
    return session.delegate._server_session.transaction_id if session is not None and session.in_transaction else None


def _record_writes(monkeypatch, watch=None):
    """Record every write to message_attachments (update_many, update_one, find_one_and_update) and every messages
    insert: what it set, whether it ran inside a transaction, and on which session. ``watch["lsid"]`` is set to the
    first transaction session seen."""
    calls = []
    collection = motor.motor_asyncio.AsyncIOMotorCollection
    originals = {name: getattr(collection, name) for name in ("update_many", "update_one", "find_one_and_update",
                                                             "insert_one")}

    def seen(session):
        if watch is not None and session is not None and not watch.get("lsid"):
            watch["lsid"] = _session_id(session)

    def file_write(name):
        def write(self, filter, update, *args, **kwargs):
            if self.name == "message_attachments":
                session = kwargs.get("session")
                seen(session)
                calls.append(("claim_or_stamp", dict(update.get("$set") or {}),
                              bool(session and session.in_transaction), _session_id(session), _transaction_number(session)))
            return originals[name](self, filter, update, *args, **kwargs)
        return write

    def insert_one(self, document, *args, **kwargs):
        if self.name == "messages":
            session = kwargs.get("session")
            seen(session)
            calls.append(("insert", document.get("id"), bool(session and session.in_transaction), _session_id(session),
                          _transaction_number(session)))
        return originals["insert_one"](self, document, *args, **kwargs)

    for name in ("update_many", "update_one", "find_one_and_update"):
        monkeypatch.setattr(collection, name, file_write(name))
    monkeypatch.setattr(collection, "insert_one", insert_one)
    return calls


def _fail_commit(session, error, *, aborted_on_server=False, lost=None, dirty=True):
    """What a real failed commit leaves: pymongo reads the transaction as committed, and discards the server session
    after a network error (``dirty``; a selection timeout, raised before any connection is used, leaves it to be used
    again, which ends its open transaction on the server). ``aborted_on_server`` ends the server's transaction (a
    transient failure the server aborted); otherwise it stays open, as after a commit lost on the wire, until the test
    ends it."""
    from pymongo.client_session import _TxnState
    delegate = session.delegate
    lsid = delegate._server_session.session_id["id"].hex()
    if lost is not None:
        lost.add(lsid)
    delegate._transaction.state = _TxnState.COMMITTED
    if dirty:
        delegate._server_session.mark_dirty()
    if aborted_on_server:
        import pymongo as _pymongo
        with _pymongo.MongoClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=5000) as server:
            server.admin.command("killSessions", [{"id": Binary(bytes.fromhex(lsid), 4)}])
    raise error


def _shape(calls):
    """The calls without their session ids."""
    return [call[:3] for call in calls]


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


def _die_between_claim_and_insert(attachment_id):
    env = dict(os.environ)
    done = subprocess.run([sys.executable, "-c", _CRASH, str(BACKEND), attachment_id], env=env, cwd=str(BACKEND),
                          capture_output=True, text=True, timeout=300)
    assert done.returncode == 17, (done.returncode, done.stdout[-2000:], done.stderr[-4000:])
    return json.loads(done.stdout.strip().splitlines()[-1])


def _end_dead_session(db, lsid):
    if lsid:
        db.client.admin.command("killSessions", [{"id": Binary(bytes.fromhex(lsid), 4)}])


def _watch_the_request(monkeypatch):
    """Record the request's own task: compose_message awaits _store_with_attachments in it."""
    from core import provider_messaging
    request, original = {}, provider_messaging._store_with_attachments

    async def recorded(*args, **kwargs):
        request["task"] = asyncio.current_task()
        return await original(*args, **kwargs)

    monkeypatch.setattr(provider_messaging, "_store_with_attachments", recorded)
    return request


def _watch_the_transaction_session(monkeypatch, watch):
    """Record aborts and ends of the transaction's own session only (``watch["lsid"]``), never the driver's implicit
    sessions, which every plain read or write also ends. Motor binds pymongo's session methods when it builds its
    classes, so its asynchronous abort is watched on Motor's class, and the synchronous ones on pymongo's."""
    original_async_abort = motor.motor_asyncio.AsyncIOMotorClientSession.abort_transaction
    original_async_end = motor.motor_asyncio.AsyncIOMotorClientSession.end_session
    original_abort = pymongo.client_session.ClientSession.abort_transaction
    original_end = pymongo.client_session.ClientSession.end_session

    def ours(session):
        server_session = getattr(session, "_server_session", None)
        return (not session._implicit and server_session is not None and watch.get("lsid")
                and server_session.session_id["id"].hex() == watch["lsid"])

    async def async_abort(self, *args, **kwargs):
        if ours(self.delegate):
            watch["events"].append("abort")
        return await original_async_abort(self, *args, **kwargs)

    async def async_end(self, *args, **kwargs):
        if ours(self.delegate):
            watch["events"].append("session ended")
        return await original_async_end(self, *args, **kwargs)

    def abort(self, *args, **kwargs):
        if ours(self):
            watch["events"].append("abort")
        return original_abort(self, *args, **kwargs)

    def end(self, *args, **kwargs):
        if ours(self):
            watch["events"].append("session ended")
        return original_end(self, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "abort_transaction", async_abort)
    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "end_session", async_end)
    monkeypatch.setattr(pymongo.client_session.ClientSession, "abort_transaction", abort)
    monkeypatch.setattr(pymongo.client_session.ClientSession, "end_session", end)


def _wait_for(condition, seconds=15):
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.05)
    return condition()


def _cancel_inserts(monkeypatch, request=None):
    """The request's task is cancelled (a worker shutting down, a client gone) as the message is about to be stored:
    a real cancellation, with the insert itself never sent. ``request`` holds the request's task when the insert runs
    in another task; otherwise the insert's own task is the request's."""
    original = motor.motor_asyncio.AsyncIOMotorCollection.insert_one

    def cancelled(self, document, *args, **kwargs):
        if self.name == "messages":
            (request["task"] if request else asyncio.current_task()).cancel()

            async def interrupted():
                await asyncio.sleep(0.5)
            return interrupted()
        return original(self, document, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "insert_one", cancelled)
    return original


def _hold_in_the_driver(monkeypatch, watch, operation, hold):
    """Run ``hold(session)`` inside pymongo's own operation, on Motor's worker thread, just before the operation goes to
    the server: the transaction's claim (``operation="claim"``), commit or abort. Motor binds pymongo's public methods
    when it builds its classes, but they call these internals through ``self`` at call time
    (``Collection._update_retryable``, ``ClientSession._finish_transaction_with_retry``), so while ``hold`` runs,
    Motor's operation is in flight and using the session. ``watch["events"]`` records "<operation> started" before
    ``hold`` and "<operation> finished" once the operation returns or fails."""
    def held(session, call):
        if watch.get("held"):
            return call()  # only the transaction's own operation is held, never a later one (a test's own probe)
        watch["held"] = True
        finished = threading.Event()
        _HELD_OPERATIONS.append(finished)  # the database is not cleared before this operation has finished
        watch["lsid"] = _session_id(session)
        watch["events"].append(f"{operation} started")
        try:
            hold(session)
            return call()
        finally:
            watch["events"].append(f"{operation} finished")
            finished.set()

    if operation == "claim":
        original = pymongo.collection.Collection._update_retryable

        def update_retryable(self, criteria, document, *args, **kwargs):
            session = kwargs.get("session")
            if self.name == "message_attachments" and session is not None and session.in_transaction:
                return held(session, lambda: original(self, criteria, document, *args, **kwargs))
            return original(self, criteria, document, *args, **kwargs)

        monkeypatch.setattr(pymongo.collection.Collection, "_update_retryable", update_retryable)
        return
    command = {"commit": "commitTransaction", "abort": "abortTransaction"}[operation]
    original_finish = pymongo.client_session.ClientSession._finish_transaction_with_retry

    def finish(self, command_name):
        if command_name == command:
            return held(self, lambda: original_finish(self, command_name))
        return original_finish(self, command_name)

    monkeypatch.setattr(pymongo.client_session.ClientSession, "_finish_transaction_with_retry", finish)


def _in_the_drivers_commit(monkeypatch, sends, selections):
    """Patch pymongo's own commit, below Motor, on Motor's worker thread: ``sends(n, call)`` runs the n-th
    commitTransaction sent on a connection (``call()`` sends it), and ``selections(n)`` may raise for the n-th server
    selection made while a commit is being asked (pymongo's retry loop included). pymongo's own error handling and
    labels then apply. Returns the counts and the transaction's session id."""
    import pymongo.topology
    watch = {"sends": 0, "selections": 0, "lsid": None}
    local = threading.local()
    original_retry = pymongo.client_session.ClientSession._finish_transaction_with_retry
    original_finish = pymongo.client_session.ClientSession._finish_transaction
    original_select = pymongo.topology.Topology.select_server

    def finish_with_retry(self, command_name):
        if command_name != "commitTransaction":
            return original_retry(self, command_name)
        watch["lsid"] = self.session_id["id"].hex()
        local.committing = True
        try:
            return original_retry(self, command_name)
        finally:
            local.committing = False

    def finish(self, conn, command_name):
        if command_name != "commitTransaction":
            return original_finish(self, conn, command_name)
        watch["sends"] += 1
        return sends(watch["sends"], lambda: original_finish(self, conn, command_name))

    def select_server(self, *args, **kwargs):
        if getattr(local, "committing", False):
            watch["selections"] += 1
            selections(watch["selections"])
        return original_select(self, *args, **kwargs)

    monkeypatch.setattr(pymongo.client_session.ClientSession, "_finish_transaction_with_retry", finish_with_retry)
    monkeypatch.setattr(pymongo.client_session.ClientSession, "_finish_transaction", finish)
    monkeypatch.setattr(pymongo.topology.Topology, "select_server", select_server)
    return watch


def _cancel_from_the_driver(task):
    """From Motor's worker thread: cancel ``task`` on its own event loop (a task is cancelled only from its loop)."""
    task.get_loop().call_soon_threadsafe(task.cancel)


def _until_done(task, watch, seconds=10):
    """From Motor's worker thread: wait until ``task`` has ended, so the operation goes on only after it, as Motor's
    thread would after a cancellation it never sees. A wait that runs out is recorded, so it shows in the events."""
    deadline = time.monotonic() + seconds
    while not task.done() and time.monotonic() < deadline:
        time.sleep(0.01)
    if not task.done():
        watch["events"].append("hold timed out")


def _released(release, watch, seconds=10):
    """From Motor's worker thread: wait for the test to release the held operation; a wait that runs out is recorded."""
    if not release.wait(seconds):
        watch["events"].append("hold timed out")


def _watch_the_transaction_task(monkeypatch, watch):
    """Record the transaction's own task (``watch["task"]``): the one ``_try_to_store`` starts for each try."""
    from core import provider_messaging
    original = provider_messaging._transaction

    async def recorded(*args, **kwargs):
        watch["task"] = asyncio.current_task()
        return await original(*args, **kwargs)

    monkeypatch.setattr(provider_messaging, "_transaction", recorded)


# --- every send with files -----------------------------------------------------------------------------------------


def test_a_process_that_dies_between_claim_and_insert_leaves_the_file_free_and_no_message(
        client, replica_set, monkeypatch):
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)

    died = {}
    try:
        died = _die_between_claim_and_insert(att)
        assert died["lsid"], "the claim and the insert ran in one session"
        assert db.message_attachments.find_one({"id": att})["message_id"] is None
        assert db.messages.count_documents({"id": "msg-never-stored"}) == 0
    finally:
        # The server ends the dead transaction by itself after its lifetime; this ends it now.
        _end_dead_session(db, died.get("lsid"))

    again = _send(client, admin, [att])
    assert again.status_code == 200, again.text
    assert db.message_attachments.find_one({"id": att})["message_id"] == again.json()["id"]


def test_a_request_cancelled_between_claim_and_insert_leaves_the_file_free(client, replica_set, monkeypatch):
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    request = _watch_the_request(monkeypatch)
    watch = {"lsid": None, "events": []}
    _record_writes(monkeypatch, watch)
    _watch_the_transaction_session(monkeypatch, watch)
    original = _cancel_inserts(monkeypatch, request)
    with pytest.raises(BaseException) as raised:
        _send(client, admin, [att], subject="Cancelled")
    assert "CancelledError" in type(raised.value).__name__
    assert _wait_for(lambda: "session ended" in watch["events"]), watch
    assert _transaction_gone(db, att)
    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "insert_one", original)

    assert db.message_attachments.find_one({"id": att})["message_id"] is None
    assert db.messages.count_documents({"subject": "Cancelled"}) == 0


def _transaction_gone(db, attachment_id):
    """True once no transaction holds the file: a transactional write to it no longer conflicts."""
    from pymongo.errors import OperationFailure as Failure
    with db.client.start_session() as probe:
        probe.start_transaction()
        try:
            db.message_attachments.update_one({"id": attachment_id}, {"$set": {"probe": True}}, session=probe)
        except Failure:
            return False
        finally:
            probe.abort_transaction()
    return True


def test_a_request_cancelled_while_its_claim_is_in_flight_never_touches_the_session_until_the_claim_ends(
        client, replica_set, monkeypatch):
    """Motor runs each operation on a worker thread, and cancelling the request does not stop that thread. The
    session is never aborted or ended while the claim is still running on it: the transaction stops at its next
    step, aborts, and only then ends its session. The file stays free and nothing is stored."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    request = _watch_the_request(monkeypatch)
    watch = {"lsid": None, "events": []}
    release = threading.Event()  # the claim stays in the driver until the test has seen the request end
    original_insert = motor.motor_asyncio.AsyncIOMotorCollection.insert_one

    def insert_one(self, document, *args, **kwargs):
        if self.name == "messages":
            watch["events"].append("insert")
        return original_insert(self, document, *args, **kwargs)

    def claim_in_flight(session):
        _cancel_from_the_driver(request["task"])  # the request is cancelled while the driver runs its claim
        _released(release, watch)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "insert_one", insert_one)
    _watch_the_transaction_task(monkeypatch, watch)
    _hold_in_the_driver(monkeypatch, watch, "claim", claim_in_flight)
    _watch_the_transaction_session(monkeypatch, watch)
    from core import provider_messaging
    try:
        with pytest.raises(BaseException) as raised:
            _send(client, admin, [att], subject="Cancelled in claim", request_id="r2a-cancelled-claim")
        assert "CancelledError" in type(raised.value).__name__
        # The request has ended while the driver still runs the claim on the session. The transaction outlives it,
        # held until it ends (the event loop keeps only weak references to tasks), and nothing else has touched the
        # session yet.
        assert watch["events"] == ["claim started"], watch
        assert watch["task"] in provider_messaging._TRANSACTIONS
    finally:
        release.set()
    assert _wait_for(lambda: "session ended" in watch["events"]), watch
    assert _wait_for(lambda: watch["task"] not in provider_messaging._TRANSACTIONS)
    # Nothing was stored, so once the session has ended the command is declined as such, not left pending.
    assert _wait_for(lambda: client.get("/api/messages/send-receipts/r2a-cancelled-claim",
                                        headers=admin).json() == NOT_STORED_RECEIPT)

    events = watch["events"]
    assert events[:2] == ["claim started", "claim finished"], events  # nothing touched the session while it ran
    assert "insert" not in events, events  # the transaction stopped at its next step
    assert events.index("claim finished") < events.index("session ended"), events
    assert db.message_attachments.find_one({"id": att})["message_id"] is None
    assert db.messages.count_documents({"subject": "Cancelled in claim"}) == 0
    assert _transaction_gone(db, att)


def test_the_claim_insert_and_barn_stamp_run_in_one_transaction(client, replica_set, monkeypatch):
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    calls = _record_writes(monkeypatch)

    sent = _send(client, admin, [att])
    assert sent.status_code == 200, sent.text
    message_id = sent.json()["id"]
    # One claim that binds the message and the barn together, then the insert, both inside the same transaction,
    # and no write to the files after the message is stored.
    assert _shape(calls) == [("claim_or_stamp", {"message_id": message_id, "barn_id": BARN}, True),
                             ("insert", message_id, True)]
    assert calls[0][3] and calls[0][3] == calls[1][3], "both writes ran on one session"
    assert calls[0][4] is not None and calls[0][4] == calls[1][4], "both writes ran in one transaction"
    row = db.message_attachments.find_one({"id": att})
    assert (row["message_id"], row["barn_id"]) == (message_id, BARN)
    stored = db.messages.find_one({"id": message_id})
    assert stored["barn_id"] == BARN and [a["id"] for a in stored["attachments"]] == [att]


FAILED_WRITES = {
    # anything that fails the write before the commit, the driver's own errors aside
    "unexpected_error": lambda: RuntimeError("write lost at private-host-17"),
    # bson refuses a document before it reaches the server (DocumentTooLarge derives from this, not PyMongoError)
    "invalid_document": lambda: __import__("bson").errors.InvalidDocument("key 'private-host-17' must not contain '.'"),
}


@pytest.mark.parametrize("failure", sorted(FAILED_WRITES))
def test_a_failed_message_write_inside_the_transaction_leaves_the_files_free(
        client, replica_set, monkeypatch, caplog, failure):
    """A write that fails before the commit, for any reason, stored nothing: the files stay free, the send answers
    "not sent" and its command is declined as such (never left "not yet confirmed"), and the log names the error's
    class only."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    calls = _record_writes(monkeypatch)
    original = motor.motor_asyncio.AsyncIOMotorCollection.insert_one

    def failing(self, document, *args, **kwargs):
        if self.name == "messages":
            raise FAILED_WRITES[failure]()
        return original(self, document, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "insert_one", failing)
    with caplog.at_level(logging.WARNING, logger="core.provider_messaging"):
        answered = _send(client, admin, [att], subject="Lost", request_id=f"r2a-lost-{failure.replace('_', '-')}")
    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "insert_one", original)

    assert answered.status_code == 503 and answered.json()["detail"] == NOT_SENT
    assert client.get(f"/api/messages/send-receipts/r2a-lost-{failure.replace('_', '-')}",
                      headers=admin).json() == NOT_STORED_RECEIPT
    assert not any("private-host-17" in r.getMessage() for r in caplog.records)
    # Where it was raised is logged, so a fault doesn't pass for the database's: here, the test's own failing write.
    # A fault is an error (Sentry sees it, by class and place); a document bson refuses is a warning.
    raised = type(FAILED_WRITES[failure]()).__name__
    noted = [r for r in caplog.records if f"{raised} raised at tests/test_ff31_r002_atomic_claim.py:" in r.getMessage()
             and "via core/provider_messaging.py:" in r.getMessage()]
    assert noted, [r.getMessage() for r in caplog.records]
    assert noted[0].levelno == {"unexpected_error": logging.ERROR, "invalid_document": logging.WARNING}[failure]

    # Nothing was committed, so nothing had to be undone: the only write to the files is the claim itself, in the
    # transaction, and no compensating "release" write (which could itself be lost) was needed.
    assert _shape([c for c in calls if c[0] == "claim_or_stamp"]) == [
        ("claim_or_stamp", {"message_id": calls[0][1]["message_id"], "barn_id": BARN}, True)]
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


def test_a_file_a_correction_request_holds_is_never_claimed_by_a_send(client, replica_set, monkeypatch):
    """A file a clinical correction request holds as its evidence (FF-06-R008-B, ``correction_request_id``) is one
    request's, never also a message's: the send's claim refuses it (422), nothing is stored, and the file stays the
    request's."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    db.message_attachments.update_one({"id": att}, {"$set": {"correction_request_id": "ccr_held"}})
    sent = _send(client, admin, [att], subject="Held as evidence")
    assert sent.status_code == 422, sent.text
    held = db.message_attachments.find_one({"id": att})
    assert held["message_id"] is None and held["correction_request_id"] == "ccr_held"
    assert db.messages.count_documents({"subject": "Held as evidence"}) == 0


@pytest.mark.parametrize("rival", sorted(RIVALS))
def test_a_send_that_loses_a_file_during_the_send_stores_nothing_and_frees_what_it_claimed(
        client, replica_set, monkeypatch, rival):
    """Between the send's check and its claim, something else changes one of its two files."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    won, lost = _confirmed(client, admin), _confirmed(client, admin)
    calls = _record_writes(monkeypatch)
    original = motor.motor_asyncio.AsyncIOMotorCollection.update_many

    def rival_first(self, filter, update, *args, **kwargs):
        if self.name == "message_attachments" and filter.get("message_id", "absent") is None:
            db.message_attachments.update_one({"id": lost}, {"$set": RIVALS[rival]})
        return original(self, filter, update, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "update_many", rival_first)
    refused = _send(client, admin, [won, lost], subject="Loser", request_id=f"r2a-rival-{rival}")
    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "update_many", original)

    assert refused.status_code == 422
    assert refused.json()["detail"] == "An attachment was not found, not finished uploading, or already sent"
    # Refused inside the transaction, it is declined as any refusal is: no "not stored" reason, today's receipt.
    command = db.message_send_commands.find_one({"actor_id": "r2a_admin"}, {"_id": 0})
    assert {k: command.get(k) for k in ("state", "status_code", "reason")} == {
        "state": "rejected", "status_code": 422, "reason": None}
    assert client.get(f"/api/messages/send-receipts/r2a-rival-{rival}", headers=admin).json() == {
        "state": "rejected",
        "message": "The send was declined. Review the current recipient and guardian requirements before sending "
                   "again."}
    # The partial claim of ``won`` was never committed, so no release write was needed.
    assert [c[2] for c in calls] == [True] and set(calls[0][1]) == {"message_id", "barn_id"}
    assert db.messages.count_documents({"subject": "Loser"}) == 0
    rows = {r["id"]: r["message_id"] for r in db.message_attachments.find({"id": {"$in": [won, lost]}})}
    assert rows == {won: None, lost: RIVALS[rival].get("message_id")}
    again = _send(client, admin, [won])
    assert again.status_code == 200 and db.message_attachments.find_one({"id": won})["message_id"] == again.json()["id"]


def test_a_file_held_by_another_unfinished_transaction_is_answered_busy_after_a_few_brief_tries(
        client, replica_set, monkeypatch):
    """Another transaction (a send still in progress, or a process that died holding it) has claimed the file but
    not committed. The send tries a fixed number of times with short pauses, never in a tight loop, then says the file
    is busy; nothing is stored."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    calls = _record_writes(monkeypatch)

    with db.client.start_session() as holder:
        holder.start_transaction()
        db.message_attachments.update_one({"id": att}, {"$set": {"message_id": "msg-in-progress"}}, session=holder)
        try:
            started = time.monotonic()
            busy = _send(client, admin, [att], subject="Busy", request_id="r2a-busy-file")
            took = time.monotonic() - started
        finally:
            holder.abort_transaction()

    assert busy.status_code == 409 and busy.json()["detail"] == BUSY
    claims = [c for c in calls if c[0] == "claim_or_stamp"]
    assert len(claims) == ATTEMPTS and all(c[2] for c in claims), claims  # each try inside a transaction
    assert sum(PAUSES) <= took < 10, took
    assert db.messages.count_documents({"subject": "Busy"}) == 0
    assert db.message_attachments.find_one({"id": att})["message_id"] is None
    # Nothing was stored, so the send command is declined, its receipt says so, and the draft can be sent again.
    assert client.get("/api/messages/send-receipts/r2a-busy-file", headers=admin).json() == NOT_STORED_RECEIPT
    # Once the other transaction ends, the file sends.
    assert _send(client, admin, [att]).status_code == 200


def test_a_database_that_cannot_be_reached_is_answered_not_sent_at_once_without_retrying(
        client, replica_set, monkeypatch, caplog):
    """Inside a transaction the driver labels a server-selection error as transient. That is not a busy file, nor a
    lost connection that a new try can get past (FF-31-R012 PR 2 tries those again): each try would wait out server
    selection again, so the send is answered "not sent" after one try."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    calls = _record_writes(monkeypatch)
    original = motor.motor_asyncio.AsyncIOMotorCollection.insert_one

    def unreachable(self, document, *args, **kwargs):
        if self.name == "messages" and kwargs.get("session") is not None:
            error = ServerSelectionTimeoutError("private-host-17:27017: timed out")
            error._add_error_label("TransientTransactionError")
            raise error
        return original(self, document, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "insert_one", unreachable)
    with caplog.at_level(logging.WARNING, logger="core.provider_messaging"):
        answered = _send(client, admin, [att], subject="Unreachable", request_id="r2a-unreachable")
    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "insert_one", original)

    assert answered.status_code == 503 and answered.json()["detail"] == NOT_SENT
    assert len([c for c in calls if c[0] == "claim_or_stamp"]) == 1
    assert db.messages.count_documents({"subject": "Unreachable"}) == 0
    assert db.message_attachments.find_one({"id": att})["message_id"] is None
    assert client.get("/api/messages/send-receipts/r2a-unreachable", headers=admin).json() == NOT_STORED_RECEIPT
    logged = [r.getMessage() for r in caplog.records if "not stored" in r.getMessage()]
    assert logged and "ServerSelectionTimeoutError" in logged[0] and "TransientTransactionError" in logged[0]
    assert "private-host-17" not in " ".join(logged)


def test_a_commit_the_server_aborts_on_a_write_conflict_is_tried_again_and_the_message_sends(client, replica_set,
                                                                                             monkeypatch):
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    calls = _record_writes(monkeypatch)
    original = motor.motor_asyncio.AsyncIOMotorClientSession.commit_transaction
    failures = []

    async def conflict_once(self, *args, **kwargs):
        if not failures:
            failures.append(True)
            error = OperationFailure("the commit hit a write conflict", code=112)
            error._add_error_label("TransientTransactionError")
            _fail_commit(self, error, aborted_on_server=True)  # nothing was committed; the server aborted it
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "commit_transaction", conflict_once)
    sent = _send(client, admin, [att], subject="Retried")
    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "commit_transaction", original)

    assert failures == [True], "the injected commit failure fired"
    assert len([c for c in calls if c[0] == "claim_or_stamp"]) == 2
    assert sent.status_code == 200, sent.text
    assert db.messages.count_documents({"subject": "Retried"}) == 1
    assert db.message_attachments.find_one({"id": att})["message_id"] == sent.json()["id"]


def test_a_commit_the_server_aborts_for_another_reason_is_answered_not_sent(client, replica_set, monkeypatch):
    """The server aborts the commit for a reason other than a write conflict (NoSuchTransaction, code 251, labelled
    transient, as after a primary stepdown): nothing was stored. FF-31-R012 PR 2: it is tried again within the fixed
    number of tries; one the server aborts every time is then answered not sent (not busy: no file is held) and
    declined as such."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    original = motor.motor_asyncio.AsyncIOMotorClientSession.commit_transaction
    asked = []

    async def aborted(self, *args, **kwargs):
        asked.append(True)
        error = OperationFailure("Transaction has been aborted.", code=251)
        error._add_error_label("TransientTransactionError")
        _fail_commit(self, error, aborted_on_server=True)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "commit_transaction", aborted)
    answered = _send(client, admin, [att], subject="Aborted 251", request_id="r2a-aborted-251")
    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "commit_transaction", original)
    assert asked == [True] * ATTEMPTS, asked
    assert answered.status_code == 503 and answered.json()["detail"] == NOT_SENT
    assert client.get("/api/messages/send-receipts/r2a-aborted-251", headers=admin).json() == NOT_STORED_RECEIPT
    assert db.messages.count_documents({"subject": "Aborted 251"}) == 0
    assert db.message_attachments.find_one({"id": att})["message_id"] is None


def test_a_commit_whose_answer_is_lost_but_applied_is_confirmed_from_the_store_and_the_send_completes(
        client, replica_set, monkeypatch):
    """The commit applies on the server but its answer never arrives, however often it is asked again. The send reads
    the message back: it is there, so the send completes normally (its command too, which the staff conversation view
    needs), rather than being left unknown."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    original = motor.motor_asyncio.AsyncIOMotorClientSession.commit_transaction
    asked = []

    async def commit_then_lose_the_answer(self, *args, **kwargs):
        asked.append(True)
        await original(self, *args, **kwargs)
        error = ConnectionFailure("connection closed after commit")
        error._add_error_label("UnknownTransactionCommitResult")
        raise error

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "commit_transaction", commit_then_lose_the_answer)
    sent = _send(client, admin, [att], subject="Answer lost", request_id="r2a-lost-answer")
    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "commit_transaction", original)

    assert len(asked) == 3, "the commit was asked again before reading the store"
    assert sent.status_code == 200, sent.text
    stored = db.messages.find_one({"subject": "Answer lost"})
    assert stored["id"] == sent.json()["id"]
    assert db.message_attachments.find_one({"id": att})["message_id"] == stored["id"]
    command = db.message_send_commands.find_one({"_id": stored["send_command_key"]})
    assert (command["state"], command["resource_id"]) == ("completed", stored["id"])


def test_a_commit_whose_answer_is_lost_and_not_applied_answers_unknown_and_leaves_the_send_pending(
        client, replica_set, monkeypatch, caplog):
    """The commit's answer is lost and the message is not in the store. The send can't say it failed: it says it
    couldn't confirm, and its command stays pending, so the receipt never reads 'declined'."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    original = motor.motor_asyncio.AsyncIOMotorClientSession.commit_transaction
    lost = set()

    async def lose_the_commit(self, *args, **kwargs):
        error = ConnectionFailure("connection to private-host-17:27017 closed before commit")
        error._add_error_label("UnknownTransactionCommitResult")
        _fail_commit(self, error, lost=lost)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "commit_transaction", lose_the_commit)
    try:
        with caplog.at_level(logging.WARNING, logger="core.provider_messaging"):
            answered = _send(client, admin, [att], subject="Lost", request_id="r2a-lost-commit")
    finally:
        monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "commit_transaction", original)
        for lsid in lost:
            _end_dead_session(db, lsid)
    assert _transaction_gone(db, att)

    assert answered.status_code == 503 and answered.json()["detail"] == UNKNOWN
    assert db.messages.count_documents({"subject": "Lost"}) == 0
    assert db.message_attachments.find_one({"id": att})["message_id"] is None
    receipt = client.get("/api/messages/send-receipts/r2a-lost-commit", headers=admin).json()
    assert receipt == {"state": "pending", "message": "The send outcome is not yet confirmed."}
    logged = [r.getMessage() for r in caplog.records if "not confirmed" in r.getMessage()]
    assert logged and "ConnectionFailure" in logged[0] and "UnknownTransactionCommitResult" in logged[0]
    assert "private-host-17" not in " ".join(logged)


def test_a_lost_commit_answer_with_a_store_that_cannot_be_read_stays_unknown(client, replica_set, monkeypatch):
    """The commit applies but its answer is lost, and the read that would confirm the message fails too. That read
    proves nothing either way, so the answer stays unknown, never "sent" and never "declined". The message was stored
    with its completed command in one transaction, so the receipt then reads completed."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    original_commit = motor.motor_asyncio.AsyncIOMotorClientSession.commit_transaction
    original_find_one = motor.motor_asyncio.AsyncIOMotorCollection.find_one
    unread = []

    async def commit_then_lose_the_answer(self, *args, **kwargs):
        await original_commit(self, *args, **kwargs)
        error = ConnectionFailure("connection closed after commit")
        error._add_error_label("UnknownTransactionCommitResult")
        raise error

    def unreadable(self, *args, **kwargs):
        if self.name == "messages" and self.read_concern.level == "majority":
            unread.append(True)
            raise ConnectionFailure("the store can't be read")
        return original_find_one(self, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "commit_transaction", commit_then_lose_the_answer)
    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "find_one", unreadable)
    try:
        answered = _send(client, admin, [att], subject="Unreadable", request_id="r2a-unreadable")
    finally:
        monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "commit_transaction", original_commit)
        monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "find_one", original_find_one)

    assert unread == [True], "the read that would confirm the message was not tried"
    assert answered.status_code == 503 and answered.json()["detail"] == UNKNOWN
    stored = db.messages.find_one({"subject": "Unreadable"})
    assert stored is not None and db.message_attachments.find_one({"id": att})["message_id"] == stored["id"]
    receipt = client.get("/api/messages/send-receipts/r2a-unreadable", headers=admin).json()
    assert receipt == {"state": "completed", "result": {"id": stored["id"]}}


@pytest.mark.parametrize("ask", ["first_ask", "ask_again"])
def test_a_commit_that_finds_no_server_is_not_asked_again_or_read_back(client, replica_set, monkeypatch, ask):
    """A commit ask finds no server. Asking again, or reading the store, would each wait out server selection (30 s by
    default) once more, so neither happens. On the first ask no commit was sent (pymongo raises a selection timeout
    only when a call's first selection fails), so nothing can have been stored: the send is answered not sent, and its
    decline lands once the transaction still open there, which holds the command's row, has ended: when its session is
    next used (often by the decline itself; pymongo returns a session to its pool after a selection timeout) or after
    its lifetime. The test also ends it, in case the session isn't used again first. On an ask again, the earlier ask
    (its connection lost) may have applied: the answer is unknown at once and the command stays pending."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    from pymongo.errors import ServerSelectionTimeoutError
    original_commit = motor.motor_asyncio.AsyncIOMotorClientSession.commit_transaction
    original_find_one = motor.motor_asyncio.AsyncIOMotorCollection.find_one
    asked, read, lost = [], [], set()

    async def no_server(self, *args, **kwargs):
        asked.append(True)
        if ask == "ask_again" and len(asked) == 1:
            error = ConnectionFailure("connection to private-host-17:27017 closed during commit")
        else:
            error = ServerSelectionTimeoutError("no primary at private-host-17:27017")
        error._add_error_label("UnknownTransactionCommitResult")  # as pymongo labels a commit's network failure
        _fail_commit(self, error, lost=lost, dirty=not isinstance(error, ServerSelectionTimeoutError))

    def find_one(self, *args, **kwargs):
        if self.name == "messages" and self.read_concern.level == "majority":
            read.append(True)
        return original_find_one(self, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "commit_transaction", no_server)
    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "find_one", find_one)
    try:
        answered = _send(client, admin, [att], subject="No server", request_id="r2a-no-server-commit")
    finally:
        monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "commit_transaction", original_commit)
        monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "find_one", original_find_one)
        for lsid in lost:
            _end_dead_session(db, lsid)

    assert asked == {"first_ask": [True], "ask_again": [True, True]}[ask], "asked again with no server to reach"
    assert read == [], "the store was read with no server to reach"
    if ask == "first_ask":
        assert answered.status_code == 503 and answered.json()["detail"] == NOT_SENT
        assert _wait_for(lambda: client.get("/api/messages/send-receipts/r2a-no-server-commit", headers=admin).json()
                         == NOT_STORED_RECEIPT, 20)
        assert db.messages.count_documents({"subject": "No server"}) == 0
        assert db.message_attachments.find_one({"id": att})["message_id"] is None
        return
    assert answered.status_code == 503 and answered.json()["detail"] == UNKNOWN
    receipt = client.get("/api/messages/send-receipts/r2a-no-server-commit", headers=admin).json()
    assert receipt == {"state": "pending", "message": "The send outcome is not yet confirmed."}


def test_a_request_cancelled_while_its_commit_runs_leaves_the_session_alone_until_the_commit_ends(
        client, replica_set, monkeypatch, caplog):
    """The request's task is cancelled while its commit is on the wire (the commit runs on Motor's worker thread).
    The session is never aborted or ended while that commit runs; it is ended once the commit finishes, the message
    and its file are then stored together, and the log says the message was stored after its request was cancelled."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    request = _watch_the_request(monkeypatch)
    watch = {"lsid": None, "events": []}
    release = threading.Event()  # the commit stays in the driver until the test has seen the request end

    def commit_in_flight(session):
        _cancel_from_the_driver(request["task"])  # the request is cancelled while the driver runs the commit
        _released(release, watch)

    _hold_in_the_driver(monkeypatch, watch, "commit", commit_in_flight)
    _watch_the_transaction_session(monkeypatch, watch)
    with caplog.at_level(logging.WARNING, logger="core.provider_messaging"):
        try:
            with pytest.raises(BaseException) as raised:
                _send(client, admin, [att], subject="Cancelled in commit", request_id="r2a-cancelled-commit")
            assert "CancelledError" in type(raised.value).__name__
            # The request has ended while the driver still runs the commit on the session, and nothing has aborted
            # or ended the session.
            assert watch["events"] == ["commit started"], watch
        finally:
            release.set()
        assert _wait_for(lambda: "session ended" in watch["events"]), watch

    events = watch["events"]
    assert "commit finished" in events and "abort" not in events, events
    assert events.index("commit finished") < events.index("session ended"), events
    stored = db.messages.find_one({"subject": "Cancelled in commit"})
    assert stored is not None
    assert db.message_attachments.find_one({"id": att})["message_id"] == stored["id"]
    assert any("stored after its request was cancelled" in r.getMessage() for r in caplog.records)
    # The send command completed with the message, in the same transaction, so the receipt and the staff
    # conversation view (which needs a completed command) see it although the request never finished.
    command = db.message_send_commands.find_one({"_id": stored["send_command_key"]})
    assert (command["state"], command["resource_id"]) == ("completed", stored["id"])
    receipt = client.get("/api/messages/send-receipts/r2a-cancelled-commit", headers=admin).json()
    assert receipt == {"state": "completed", "result": {"id": stored["id"]}}


def test_where_transactions_are_unavailable_the_send_answers_not_sent_and_stores_nothing(
        client, isolated_app_database, monkeypatch, caplog):
    """A standalone MongoDB refuses transactions before anything is written: the send says it wasn't sent, its command
    is declined so the draft can be sent again, the files stay free, and the error's class and code are logged, never
    its text. On a standalone (a local server) the test runs as it is. On a replica set (CI) the refusal is made where
    a standalone makes it, on the wire, once the driver has started the transaction: every command carrying one (the
    claim, then the abort, whose error the driver ignores) is answered with code 20, so the driver's own transaction
    state and the app's abort run as they would there."""
    import pymongo.pool
    db = isolated_app_database
    on_a_standalone = not db.client.admin.command("hello").get("setName")
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    original = pymongo.pool.command
    refused = []
    reply = {"ok": 0, "errmsg": "Transaction numbers are only allowed on a replica set member or mongos", "code": 20,
             "codeName": "IllegalOperation"}

    def standalone(conn, dbname, spec, *args, **kwargs):
        # A command in a transaction carries ``autocommit: false``; a retryable write outside one isn't refused (the
        # driver sends no transaction number to a standalone at all).
        if spec.get("autocommit") is False:
            refused.append((next(iter(spec)), bool(spec.get("startTransaction"))))
            raise OperationFailure(reply["errmsg"], code=20, details=reply)
        return original(conn, dbname, spec, *args, **kwargs)

    if not on_a_standalone:
        monkeypatch.setattr(pymongo.pool, "command", standalone)
    with caplog.at_level(logging.WARNING, logger="core.provider_messaging"):
        answered = _send(client, admin, [att], subject="Standalone", request_id="r2a-standalone")
    monkeypatch.setattr(pymongo.pool, "command", original)

    if not on_a_standalone:
        # The claim started the transaction and was refused; the app's abort was sent and refused too.
        assert refused == [("update", True), ("abortTransaction", False)], refused
    assert answered.status_code == 503
    assert answered.json()["detail"] == NOT_SENT
    assert db.messages.count_documents({"subject": "Standalone"}) == 0
    assert db.message_attachments.find_one({"id": att})["message_id"] is None
    assert client.get("/api/messages/send-receipts/r2a-standalone", headers=admin).json() == NOT_STORED_RECEIPT
    logged = [r for r in caplog.records if "not stored" in r.getMessage()]
    assert logged and "OperationFailure" in logged[0].getMessage() and "code=20" in logged[0].getMessage()
    assert "replica set member" not in " ".join(r.getMessage() for r in logged)
    # Every send with files fails on such a server, so it is logged as an error (alerted on), never as a passing fault.
    assert logged[0].levelno == logging.ERROR, logged[0].levelname


def test_the_claim_helper_only_binds_files_to_a_message():
    """A bind without a message id would leave the files claimable by any later send; any other field is refused."""
    from core.provider_messaging import claim_attachments
    for bind in ({}, {"barn_id": BARN}, {"message_id": "", "barn_id": BARN},
                 {"message_id": "msg-1", "inbox_root_id": "root-1"}, {"message_id": "msg-1", "status": "deleted"}):
        with pytest.raises(ValueError):
            asyncio.run(claim_attachments(None, {"id": "r2a_admin"}, ["att-1"], bind=bind, session=_InTransaction()))
    for session in (None, _InTransaction(False)):
        with pytest.raises(ValueError):
            asyncio.run(claim_attachments(None, {"id": "r2a_admin"}, ["att-1"], bind={"message_id": "msg-1"},
                                          session=session))


class _InTransaction:
    def __init__(self, in_transaction=True):
        self.in_transaction = in_transaction


def test_a_commit_lost_on_the_wire_leaves_the_file_held_until_the_server_ends_the_transaction(
        client, replica_set, monkeypatch):
    """The realistic lost commit: the driver sent it (its session now reads committed) and the connection died. The
    send can't confirm it, never aborts a commit it may have sent, and a resend is told the file is busy until the
    server ends the open transaction; then the file sends."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    lost = {}
    original = motor.motor_asyncio.AsyncIOMotorClientSession.commit_transaction

    async def lost_on_the_wire(self, *args, **kwargs):
        from pymongo.client_session import _TxnState
        session = self.delegate
        lost["lsid"] = session._server_session.session_id["id"].hex()
        session._transaction.state = _TxnState.COMMITTED  # the driver sent the commit
        session._server_session.mark_dirty()  # a network error: the driver discards this server session
        error = ConnectionFailure("connection lost during commit")
        error._add_error_label("UnknownTransactionCommitResult")
        raise error

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "commit_transaction", lost_on_the_wire)
    try:
        answered = _send(client, admin, [att], subject="Lost on the wire", request_id="r2a-lost-wire")
        monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "commit_transaction", original)
        assert answered.status_code == 503 and answered.json()["detail"] == UNKNOWN
        assert client.get("/api/messages/send-receipts/r2a-lost-wire", headers=admin).json()["state"] == "pending"
        resend = _send(client, admin, [att], subject="Resent too soon")
        assert resend.status_code == 409 and resend.json()["detail"] == BUSY
    finally:
        monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "commit_transaction", original)
        _end_dead_session(db, lost.get("lsid"))  # the server ends it by itself after the transaction's lifetime
    assert db.messages.count_documents({"subject": "Lost on the wire"}) == 0
    assert _send(client, admin, [att]).status_code == 200


@pytest.mark.parametrize("applied", [True, False], ids=["applied", "not_applied"])
def test_a_commit_whose_answer_is_lost_and_whose_driver_retry_cannot_pick_a_server_is_not_read_as_aborted(
        client, replica_set, monkeypatch, applied):
    """The commit is sent and its answer lost; pymongo's own retry then can't pick a server for a reason other than a
    timeout (a server reporting an incompatible version, say), and raises that error. pymongo labels any failure to
    pick a server inside a transaction transient, but that is no answer from the server, and the commit may have
    applied: it is never read as aborted ("not sent"). The store is read: the send reads as stored if the message is
    there, and as unknown (left pending) if not."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    from pymongo.errors import AutoReconnect, ConfigurationError

    def sends(n, call):
        if n == 1:
            if applied:
                call()  # applied on the server
            raise AutoReconnect("connection to private-host-17:27017 closed")  # and its answer lost
        return call()

    def selections(n):
        if n == 2:  # pymongo's own retry of that ask
            raise ConfigurationError("server at private-host-17:27017 reports an incompatible wire version")

    request_id = f"r2a-unpicked-{'applied' if applied else 'not-applied'}"
    before = db.message_attachments.find_one({"id": att}, {"_id": 0, "message_id": 1, "barn_id": 1})
    watch = _in_the_drivers_commit(monkeypatch, sends, selections)
    try:
        answered = _send(client, admin, [att], subject="Retry unpicked", request_id=request_id)
    finally:
        monkeypatch.undo()
        if not applied:
            _end_dead_session(db, watch["lsid"])  # as the server does after the transaction's lifetime

    assert watch["sends"] == 1 and watch["selections"] == 2, watch
    receipt = client.get(f"/api/messages/send-receipts/{request_id}", headers=admin).json()
    if applied:
        stored = db.messages.find_one({"subject": "Retry unpicked"})
        assert answered.status_code == 200, answered.text
        assert stored is not None and answered.json()["id"] == stored["id"]
        assert db.message_attachments.find_one({"id": att})["message_id"] == stored["id"]
        assert receipt == {"state": "completed", "result": {"id": stored["id"]}}
        return
    assert answered.status_code == 503 and answered.json()["detail"] == UNKNOWN
    assert receipt == {"state": "pending", "message": "The send outcome is not yet confirmed."}
    # None of the transaction's writes is there: no message, the file as it was, the command still pending.
    assert db.messages.count_documents({"subject": "Retry unpicked"}) == 0
    assert db.message_attachments.find_one({"id": att}, {"_id": 0, "message_id": 1, "barn_id": 1}) == before
    command = db.message_send_commands.find_one({"actor_id": "r2a_admin"}, {"_id": 0})
    assert command["state"] == "pending" and "resource_id" not in command, command


def test_a_commit_whose_driver_retry_finds_no_server_is_asked_again(client, replica_set, monkeypatch):
    """The commit is sent and lost (not applied), and pymongo's own retry then finds no server: pymongo raises the
    first, network error, not the selection timeout. That ask may have reached the server, so it is never read as
    never sent: the commit is asked again, and the message sends."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    from pymongo.errors import AutoReconnect, ServerSelectionTimeoutError

    def sends(n, call):
        if n == 1:
            raise AutoReconnect("connection to private-host-17:27017 closed")  # lost, not applied
        return call()

    def selections(n):
        if n == 2:  # pymongo's own retry of the first ask
            raise ServerSelectionTimeoutError("no primary at private-host-17:27017")

    watch = _in_the_drivers_commit(monkeypatch, sends, selections)
    try:
        answered = _send(client, admin, [att], subject="Asked again", request_id="r2a-driver-retry")
    finally:
        monkeypatch.undo()
    assert answered.status_code == 200, answered.text
    assert watch["sends"] == 2 and watch["selections"] == 3, watch
    stored = db.messages.find_one({"subject": "Asked again"})
    assert stored is not None and db.message_attachments.find_one({"id": att})["message_id"] == stored["id"]


def test_a_commit_whose_first_ask_finds_no_server_in_the_driver_is_answered_not_sent(client, replica_set, monkeypatch):
    """The commit's first server selection, in pymongo's own retry loop, times out, so no commit was sent. pymongo
    raises the selection timeout (labelled an unknown commit result, as any commit's connection failure), and the send
    is answered not sent. It is declined once the transaction still open on the server has ended: when its session is
    next used (pymongo returns it to its pool, and the decline often takes it) or after its lifetime. The test also
    ends it, in case the session isn't used again first. The decline waiting behind a session pymongo discards (after
    a network error) is ``test_a_not_sent_answer_is_not_held_up_by_recording_it``."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    from pymongo.errors import ServerSelectionTimeoutError

    def selections(n):
        if n == 1:
            raise ServerSelectionTimeoutError("no primary at private-host-17:27017")

    watch = _in_the_drivers_commit(monkeypatch, lambda n, call: call(), selections)
    try:
        answered = _send(client, admin, [att], subject="Never asked", request_id="r2a-never-asked")
    finally:
        monkeypatch.undo()
        _end_dead_session(db, watch["lsid"])
    assert watch["sends"] == 0 and watch["selections"] == 1, watch
    assert answered.status_code == 503 and answered.json()["detail"] == NOT_SENT
    assert _wait_for(lambda: client.get("/api/messages/send-receipts/r2a-never-asked", headers=admin).json()
                     == NOT_STORED_RECEIPT, 20)
    assert db.messages.count_documents({"subject": "Never asked"}) == 0
    assert db.message_attachments.find_one({"id": att})["message_id"] is None


def test_a_commit_that_ran_out_of_time_is_not_asked_again(client, replica_set, monkeypatch):
    """A commit refused for exceeding its time limit (code 50) is not retried; the store is read instead."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    original = motor.motor_asyncio.AsyncIOMotorClientSession.commit_transaction
    asked = []

    lost = set()

    from core import provider_messaging
    clock = {"now": 1000.0}
    monkeypatch.setattr(provider_messaging, "_now", lambda: clock["now"])

    async def out_of_time(self, *args, **kwargs):
        asked.append(True)
        clock["now"] += 10  # the server answers code 50 once the commit's own limit (10 s) has run out
        error = OperationFailure("operation exceeded time limit", code=50)
        error._add_error_label("UnknownTransactionCommitResult")
        _fail_commit(self, error, lost=lost)

    original_find_one = motor.motor_asyncio.AsyncIOMotorCollection.find_one
    read = []

    def find_one(self, *args, **kwargs):
        if self.name == "messages" and self.read_concern.level == "majority":
            read.append(True)
        return original_find_one(self, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "commit_transaction", out_of_time)
    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "find_one", find_one)
    try:
        answered = _send(client, admin, [att], subject="Out of time")
    finally:
        monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "commit_transaction", original)
        monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "find_one", original_find_one)
        for lsid in lost:
            _end_dead_session(db, lsid)

    assert asked == [True]
    assert read == [True], "the store was not read instead"
    assert answered.status_code == 503 and answered.json()["detail"] == UNKNOWN


def test_a_commit_whose_first_ask_used_up_its_time_is_not_asked_again_or_read_back(client, replica_set, monkeypatch):
    """The first ask loses its connection, and pymongo's own retry then waits out server selection: pymongo raises the
    first connection error, not a selection timeout, about 30 s later. Asking again or reading the store would wait as
    long once more, so the commit's time is shared from its first ask: once it's spent, the answer is unknown and the
    command stays pending. The clock is simulated; nothing waits 30 s."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    from core import provider_messaging
    clock = {"now": 1000.0}
    monkeypatch.setattr(provider_messaging, "_now", lambda: clock["now"], raising=False)
    original_commit = motor.motor_asyncio.AsyncIOMotorClientSession.commit_transaction
    original_find_one = motor.motor_asyncio.AsyncIOMotorCollection.find_one
    asked, read, lost = [], [], set()

    async def lost_after_the_drivers_own_retry(self, *args, **kwargs):
        asked.append(True)
        clock["now"] += 30  # pymongo's retry waited out server selection, then raised the first error
        error = ConnectionFailure("connection to private-host-17:27017 closed during commit")
        error._add_error_label("UnknownTransactionCommitResult")
        _fail_commit(self, error, lost=lost)

    def find_one(self, *args, **kwargs):
        if self.name == "messages" and self.read_concern.level == "majority":
            read.append(True)
        return original_find_one(self, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "commit_transaction",
                        lost_after_the_drivers_own_retry)
    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "find_one", find_one)
    try:
        answered = _send(client, admin, [att], subject="Time spent", request_id="r2a-commit-time-spent")
    finally:
        monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "commit_transaction", original_commit)
        monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "find_one", original_find_one)
        for lsid in lost:
            _end_dead_session(db, lsid)

    assert asked == [True], "the commit was asked again after its time was spent"
    assert read == [], "the store was read after the commit's time was spent"
    assert answered.status_code == 503 and answered.json()["detail"] == UNKNOWN
    receipt = client.get("/api/messages/send-receipts/r2a-commit-time-spent", headers=admin).json()
    assert receipt == {"state": "pending", "message": "The send outcome is not yet confirmed."}


@pytest.mark.parametrize("step", ["ask_again", "read_back"])
def test_a_commit_asked_again_or_read_back_runs_within_the_commits_remaining_time(client, replica_set, monkeypatch, step):
    """After a failure that used 10 s of the commit's time, the commit asked again, or the store read back, runs under
    what is left of it (pymongo.timeout, server selection included), never the whole budget again, so one started just
    before the time is spent can't wait out server selection past it. The first ask is unchanged: it has no such limit.
    The clock is simulated."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    from core import provider_messaging
    from pymongo import _csot
    clock = {"now": 1000.0}
    monkeypatch.setattr(provider_messaging, "_now", lambda: clock["now"])
    watch = {"lsid": None, "events": [], "asks": []}
    original_commit = motor.motor_asyncio.AsyncIOMotorClientSession.commit_transaction
    original_find_one = motor.motor_asyncio.AsyncIOMotorCollection.find_one

    async def fast_failure(self, *args, **kwargs):
        watch["asks"].append(_csot.get_timeout())
        if len(watch["asks"]) == 1:
            clock["now"] += 10  # the first ask used 10 s of the commit's time
        if step == "read_back":
            await original_commit(self, *args, **kwargs)  # applied; only its answer is lost
        elif len(watch["asks"]) > 1:
            return await original_commit(self, *args, **kwargs)
        error = ConnectionFailure("connection closed during commit")
        error._add_error_label("UnknownTransactionCommitResult")
        if step == "read_back":
            raise error
        _fail_commit(self, error)  # not applied, and read as committed by pymongo, as after a real failed ask

    def find_one(self, *args, **kwargs):
        if self.name == "messages" and self.read_concern.level == "majority":
            watch["read"] = _csot.get_timeout()
        return original_find_one(self, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "commit_transaction", fast_failure)
    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "find_one", find_one)
    _hold_in_the_driver(monkeypatch, watch, "commit", lambda session: watch.update(in_the_driver=_csot.get_timeout()))
    try:
        sent = _send(client, admin, [att], subject="Within time")
    finally:
        monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "commit_transaction", original_commit)
        monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "find_one", original_find_one)

    assert sent.status_code == 200, sent.text
    assert watch["asks"][0] is None, watch  # the first ask has no limit
    limit = provider_messaging.COMMIT_SECONDS - 10  # only what is left
    if step == "ask_again":
        assert len(watch["asks"]) == 2 and watch["asks"][1] is not None and 0 < watch["asks"][1] <= limit, watch
        # and the limit reaches pymongo's own commit, on Motor's worker thread
        assert watch.get("in_the_driver") is not None and 0 < watch["in_the_driver"] <= limit, watch
    else:
        assert watch.get("read") is not None and 0 < watch["read"] <= limit, watch


@pytest.mark.parametrize("step", ["ask_again", "read_back"])
def test_a_commit_asked_again_or_read_back_that_runs_out_of_time_stays_unknown(client, replica_set, monkeypatch, step):
    """A fast failure leaves little of the commit's time; then the ask again (or the read back) really runs out of it:
    pymongo's own time limit stops it before it reaches the server. The commit never applied, but nothing proves that,
    so the answer is unknown and the command stays pending. For the read back, the commit applied: only the read the
    limit cut off leaves the answer unknown. The clock is simulated up to the last 0.3 s, which pass for real."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    from core import provider_messaging
    from pymongo import _csot
    clock = {"now": 1000.0}
    monkeypatch.setattr(provider_messaging, "_now", lambda: clock["now"])
    watch = {"lsid": None, "events": [], "asks": 0, "limits": []}
    original_commit = motor.motor_asyncio.AsyncIOMotorClientSession.commit_transaction
    original_find = pymongo.collection.Collection.find

    async def fast_failure(self, *args, **kwargs):
        watch["asks"] += 1
        watch["lsid"] = _session_id(self)
        error = ConnectionFailure("connection closed during commit")
        error._add_error_label("UnknownTransactionCommitResult")
        if watch["asks"] == 1:
            clock["now"] += provider_messaging.COMMIT_SECONDS - 0.3  # all but 0.3 s spent on the first ask
            if step == "read_back":
                await original_commit(self, *args, **kwargs)  # applied; only its answer is lost
                raise error
            _fail_commit(self, error)  # not applied, and read as committed by pymongo, as after a real failed ask
        if step == "read_back":
            raise error  # asked again, and lost again
        return await original_commit(self, *args, **kwargs)

    def run_out():
        # In pymongo's own operation, on Motor's thread: record the limit it was given, then let that limit run out. A
        # deadline already past (the thread started late) is left to pymongo, which then ends the operation itself.
        watch["limits"].append(_csot.get_timeout())
        left = _csot.remaining()
        if left is not None and left > 0:
            time.sleep(left + 0.2)

    def past_the_limit(session):
        run_out()  # in pymongo's own commit

    def find(self, *args, **kwargs):
        if self.name == "messages" and self.read_concern.level == "majority":
            watch["events"].append("read ran out")
            run_out()  # in pymongo's own read
        return original_find(self, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "commit_transaction", fast_failure)
    if step == "ask_again":
        _hold_in_the_driver(monkeypatch, watch, "commit", past_the_limit)
    else:
        monkeypatch.setattr(pymongo.collection.Collection, "find", find)
    try:
        answered = _send(client, admin, [att], subject="Ran out", request_id=f"r2a-ran-out-{step.replace('_', '-')}")
    finally:
        monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "commit_transaction", original_commit)
        monkeypatch.setattr(pymongo.collection.Collection, "find", original_find)
        _end_dead_session(db, watch.get("lsid"))

    assert {"ask_again": "commit finished", "read_back": "read ran out"}[step] in watch["events"], watch
    # pymongo was given only the 0.3 s left, never a fresh or rounded-up limit (nor none).
    assert len(watch["limits"]) == 1 and watch["limits"][0] is not None, watch
    assert 0 < watch["limits"][0] <= 0.3 + 1e-6, watch
    assert answered.status_code == 503 and answered.json()["detail"] == UNKNOWN
    receipt = client.get(f"/api/messages/send-receipts/r2a-ran-out-{step.replace('_', '-')}", headers=admin).json()
    claimed = db.message_attachments.find_one({"id": att})
    if step == "read_back":
        # The commit applied, so only a read the limit cut off can have left the answer unknown: every write is there.
        stored = db.messages.find_one({"subject": "Ran out"})
        assert stored is not None
        assert claimed["message_id"] == stored["id"] and claimed["barn_id"] == BARN
        command = db.message_send_commands.find_one({"_id": stored["send_command_key"]})
        assert command["state"] == "completed" and command["resource_id"] == stored["id"]
        assert receipt == {"state": "completed", "result": {"id": stored["id"]}}
        return
    assert receipt == {"state": "pending", "message": "The send outcome is not yet confirmed."}
    assert db.messages.count_documents({"subject": "Ran out"}) == 0
    assert claimed["message_id"] is None  # none of the transaction's writes is there


def test_a_not_sent_answer_is_not_held_up_by_recording_it(client, replica_set, monkeypatch, caplog):
    """The connection is lost after the transaction has written the send command's row, before the commit, and the
    abort can't reach the server either: the transaction stays open there, holding that row until its lifetime ends.
    Recording the decline would wait that long (or, with the database gone, wait out server selection and fail), so it
    is bounded: the sender hears "not sent" at once. The decline that couldn't land is then made in the background,
    as after a cancelled request, and lands once the server has ended the transaction (ended here by the test)."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    watch = {"lsid": None, "events": [], "decline errors": []}
    original_update_one = motor.motor_asyncio.AsyncIOMotorCollection.update_one

    async def reply_lost(self, filter, update, *args, **kwargs):
        if self.name == "message_send_commands" and kwargs.get("session") is None and filter.get("state") == "pending":
            try:  # the request's own decline of the send
                return await original_update_one(self, filter, update, *args, **kwargs)
            except BaseException as exc:
                watch["decline errors"].append(exc)
                raise
        result = await original_update_one(self, filter, update, *args, **kwargs)
        if self.name == "message_send_commands" and kwargs.get("session") is not None:
            # Written, but its reply lost: pymongo marks the server session dirty after a network error, so it is
            # discarded, never reused (a write reusing it would end the open transaction as a side effect).
            kwargs["session"].delegate._server_session.mark_dirty()
            error = ConnectionFailure("connection to private-host-17:27017 closed")
            error._add_error_label("TransientTransactionError")
            raise error
        return result

    def unreachable(session):
        raise ConnectionFailure("no route to private-host-17")  # the abort never reaches the server

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "update_one", reply_lost)
    _hold_in_the_driver(monkeypatch, watch, "abort", unreachable)
    started = time.monotonic()
    try:
        with caplog.at_level(logging.WARNING, logger="core.communication_commands"):
            answered = _send(client, admin, [att], subject="Row held", request_id="r2a-row-held")
        took = time.monotonic() - started
        monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "update_one", original_update_one)
        assert answered.status_code == 503 and answered.json()["detail"] == NOT_SENT
        assert took < 6, f"the answer waited {took:.1f} s on recording the decline"
        noted = [r.getMessage() for r in caplog.records if "not declined" in r.getMessage()]
        assert noted, [r.getMessage() for r in caplog.records]
        # The driver's own limit ended that write on the server (freeing Motor's thread), not only the request's wait.
        assert ": TimeoutError;" not in noted[0], noted
        errors = watch["decline errors"]  # the request's own decline comes first; a background try may follow
        assert errors and isinstance(errors[0], PyMongoError) and errors[0].timeout, errors
        receipt = client.get("/api/messages/send-receipts/r2a-row-held", headers=admin).json()
        assert receipt == {"state": "pending", "message": "The send outcome is not yet confirmed."}  # still held
    finally:
        _end_dead_session(db, watch.get("lsid"))
    assert _wait_for(lambda: client.get("/api/messages/send-receipts/r2a-row-held", headers=admin).json()
                     == NOT_STORED_RECEIPT, 20)
    assert db.messages.count_documents({"subject": "Row held"}) == 0
    assert db.message_attachments.find_one({"id": att})["message_id"] is None


def test_a_not_sent_answer_is_not_held_up_by_a_decline_that_waits_for_the_driver(client, replica_set, monkeypatch,
                                                                                 caplog):
    """The decline of a send known to have stored nothing waits for Motor's worker (all its threads busy, say), past
    its own 2 s: the request's wait is bounded as well, so the sender hears "not sent" at once. A decline that lands
    later can only move a command that is still pending."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    from pymongo.errors import ServerSelectionTimeoutError
    original_update_one = motor.motor_asyncio.AsyncIOMotorCollection.update_one

    async def no_server(self, *args, **kwargs):
        raise ServerSelectionTimeoutError("no primary at private-host-17:27017")

    queued_calls = []

    def queued(self, filter, update, *args, **kwargs):
        if (self.name == "message_send_commands" and kwargs.get("session") is None and filter.get("state") == "pending"
                and not queued_calls):
            queued_calls.append(True)

            async def behind_busy_workers():
                await asyncio.sleep(6)  # the request's own decline waits for a free worker thread
                return await original_update_one(self, filter, update, *args, **kwargs)
            return behind_busy_workers()
        return original_update_one(self, filter, update, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClient, "start_session", no_server)
    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "update_one", queued)
    started = time.monotonic()
    with caplog.at_level(logging.WARNING, logger="core.communication_commands"):
        answered = _send(client, admin, [att], subject="Queued", request_id="r2a-queued-decline")
    took = time.monotonic() - started
    monkeypatch.undo()

    assert answered.status_code == 503 and answered.json()["detail"] == NOT_SENT
    assert took < 5, f"the answer waited {took:.1f} s on the decline"
    assert any("not declined" in r.getMessage() for r in caplog.records), [r.getMessage() for r in caplog.records]
    # The decline is made again in the background, and lands.
    assert _wait_for(lambda: client.get("/api/messages/send-receipts/r2a-queued-decline", headers=admin).json()
                     == NOT_STORED_RECEIPT, 20)
    assert db.message_attachments.find_one({"id": att})["message_id"] is None


def test_a_request_cancelled_while_its_not_sent_decline_waits_for_the_driver_is_still_declined(client, replica_set,
                                                                                              monkeypatch):
    """The request is cancelled while the decline of its send, known to have stored nothing, still waits for Motor's
    worker (all its threads busy, say). A call still queued for a worker thread never runs once it is cancelled, so
    the same decline (only while pending) is made in the background, and the cancellation goes on."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    request = _watch_the_request(monkeypatch)
    from pymongo.errors import ServerSelectionTimeoutError
    original_update_one = motor.motor_asyncio.AsyncIOMotorCollection.update_one
    watch = {"queued": 0}

    async def no_server(self, *args, **kwargs):
        raise ServerSelectionTimeoutError("no primary at private-host-17:27017")

    def queued(self, filter, update, *args, **kwargs):
        if (self.name == "message_send_commands" and kwargs.get("session") is None and filter.get("state") == "pending"
                and not watch["queued"]):
            watch["queued"] += 1

            async def behind_busy_workers():
                request["task"].cancel()  # the request is cancelled while its decline waits for a worker thread
                await asyncio.sleep(6)  # so this call, still queued, never reaches the driver
                return await original_update_one(self, filter, update, *args, **kwargs)
            return behind_busy_workers()
        return original_update_one(self, filter, update, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClient, "start_session", no_server)
    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "update_one", queued)
    with pytest.raises(BaseException) as raised:
        _send(client, admin, [att], subject="Cancelled decline", request_id="r2a-cancelled-decline")
    assert "CancelledError" in type(raised.value).__name__
    assert watch["queued"] == 1
    assert _wait_for(lambda: client.get("/api/messages/send-receipts/r2a-cancelled-decline", headers=admin).json()
                     == NOT_STORED_RECEIPT, 20)
    monkeypatch.undo()
    assert db.message_attachments.find_one({"id": att})["message_id"] is None
    assert db.messages.count_documents({"subject": "Cancelled decline"}) == 0


def _decline_calls(self, filter, kwargs):
    """A decline of a send known to have stored nothing: outside any session, and only while the command is pending."""
    return self.name == "message_send_commands" and kwargs.get("session") is None and filter.get("state") == "pending"


def test_a_background_decline_is_tried_again_each_time_under_a_short_limit_until_it_lands(client, replica_set,
                                                                                         monkeypatch):
    """The database is out: the send is answered not sent, and its decline fails, at once and then in the background.
    The background decline is tried again, with pauses, until the database is back. Each try runs under a short limit
    (pymongo.timeout), so one blocked behind the send's own open transaction never holds a Motor worker thread for
    long. The pauses are shortened here."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    from core import communication_commands
    from pymongo import _csot
    from pymongo.errors import ServerSelectionTimeoutError
    monkeypatch.setattr(communication_commands, "DECLINE_PAUSES", (0.05, 0.1), raising=False)
    original_update_one = motor.motor_asyncio.AsyncIOMotorCollection.update_one
    limits = []

    async def no_server(self, *args, **kwargs):
        raise ServerSelectionTimeoutError("no primary at private-host-17:27017")

    async def out_then_back(self, filter, update, *args, **kwargs):
        if _decline_calls(self, filter, kwargs):
            limits.append(_csot.get_timeout())
            if len(limits) <= 3:  # the request's own decline, then the first two tries in the background
                raise ServerSelectionTimeoutError("no primary at private-host-17:27017")
        return await original_update_one(self, filter, update, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClient, "start_session", no_server)
    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "update_one", out_then_back)
    answered = _send(client, admin, [att], subject="Outage", request_id="r2a-outage-decline")
    assert answered.status_code == 503 and answered.json()["detail"] == NOT_SENT
    assert _wait_for(lambda: client.get("/api/messages/send-receipts/r2a-outage-decline", headers=admin).json()
                     == NOT_STORED_RECEIPT, 20), limits
    monkeypatch.undo()
    assert len(limits) == 4, limits
    assert limits[0] == 2.0, limits  # the request's own decline
    assert all(limit is not None and 0 < limit <= 5.0 for limit in limits[1:]), limits  # each try in the background
    assert db.message_attachments.find_one({"id": att})["message_id"] is None


def test_a_background_decline_that_never_lands_gives_up_and_leaves_the_send_pending(client, replica_set, monkeypatch,
                                                                                    caplog):
    """A database that stays out: the background decline is tried again after growing pauses (the last one repeated),
    each try within what is left of its time, and gives up once one more pause would pass that time, so it ends. The
    command may stay pending, never shown as sent, and that is logged by class only. The clock is simulated: each try
    takes 0.1 s of it, and each pause its own length; the pauses and the time are shortened."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    from core import communication_commands, provider_messaging
    from pymongo import _csot
    from pymongo.errors import ServerSelectionTimeoutError
    clock = {"now": 1000.0}
    monkeypatch.setattr(communication_commands, "DECLINE_PAUSES", (0.1, 0.3), raising=False)
    monkeypatch.setattr(communication_commands, "DECLINE_LATER_SECONDS", 1.5, raising=False)
    monkeypatch.setattr(communication_commands, "_now", lambda: clock["now"], raising=False)
    original_update_one = motor.motor_asyncio.AsyncIOMotorCollection.update_one
    limits, pauses = [], []

    async def paused(seconds):
        pauses.append(seconds)
        clock["now"] += seconds
        await asyncio.sleep(0)

    monkeypatch.setattr(communication_commands, "_pause", paused, raising=False)

    async def no_server(self, *args, **kwargs):
        raise ServerSelectionTimeoutError("no primary at private-host-17:27017")

    async def out(self, filter, update, *args, **kwargs):
        if _decline_calls(self, filter, kwargs):
            limits.append(_csot.get_timeout())
            if len(limits) > 1:
                clock["now"] += 0.1  # a try in the background takes 0.1 s of the simulated clock
            await asyncio.sleep(0)
            raise ServerSelectionTimeoutError("no primary at private-host-17:27017")
        return await original_update_one(self, filter, update, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClient, "start_session", no_server)
    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "update_one", out)
    with caplog.at_level(logging.WARNING, logger="core.communication_commands"):
        answered = _send(client, admin, [att], subject="Out for good", request_id="r2a-out-for-good")
        assert answered.status_code == 503 and answered.json()["detail"] == NOT_SENT
        assert _wait_for(lambda: not provider_messaging._TRANSACTIONS, 10), "the background decline never ended"
    monkeypatch.undo()
    # Tries in the background at 0, 0.2, 0.6, 1.0 and 1.4 s of the 1.5 s, after pauses of 0.1, 0.3, 0.3 and 0.3 s; one
    # more pause would pass the 1.5 s. Each try is bounded by what is left of that time, never a whole 5 s.
    assert limits[0] == 2.0, limits  # the request's own decline
    assert [round(limit, 6) for limit in limits[1:]] == [1.5, 1.3, 0.9, 0.5, 0.1], limits
    assert pauses == [0.1, 0.3, 0.3, 0.3], pauses
    gave_up = [r.getMessage() for r in caplog.records if "wasn't confirmed after" in r.getMessage()]
    assert gave_up and "ServerSelectionTimeoutError" in gave_up[0], [r.getMessage() for r in caplog.records]
    assert "private-host-17" not in " ".join(r.getMessage() for r in caplog.records)
    receipt = client.get("/api/messages/send-receipts/r2a-out-for-good", headers=admin).json()
    assert receipt == {"state": "pending", "message": "The send outcome is not yet confirmed."}


def test_a_background_decline_pause_really_waits():
    """The pause between background tries waits for real (the tests above shorten it, or simulate it)."""
    from core import communication_commands
    started = time.monotonic()
    asyncio.run(communication_commands._pause(0.2))
    assert time.monotonic() - started >= 0.2


def test_a_background_decline_cancelled_at_shutdown_is_logged(caplog):
    """Shutdown's drain cancels a background decline still being tried: that is logged with the command's key prefix,
    by class only, as a decline not confirmed (a try in flight may still have landed)."""
    import contextlib
    from core import communication_commands
    from pymongo.errors import ServerSelectionTimeoutError

    class Commands:
        async def update_one(self, *args, **kwargs):
            raise ServerSelectionTimeoutError("no primary at private-host-17:27017")

    class Database:
        message_send_commands = Commands()

    async def scenario():
        task = asyncio.ensure_future(communication_commands._decline_later(Database(), "r2a-cancelled-" + "0" * 50,
                                                                            {"state": "rejected"}))
        await asyncio.sleep(0.1)  # its first try failed; it is in its first pause
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    with caplog.at_level(logging.WARNING, logger="core.communication_commands"):
        asyncio.run(scenario())
    logged = [r.getMessage() for r in caplog.records if "not confirmed" in r.getMessage()]
    assert logged == ["send command r2a-cancelle: its decline as not stored was cancelled, not confirmed; it may stay "
                      "pending"], logged


def test_a_background_decline_whose_try_waits_for_a_worker_ends_with_its_time(monkeypatch, caplog):
    """A try still waiting for a Motor worker thread (all busy, say) when the decline's time is spent: the wait is
    bounded as well as the driver's call, so the decline ends then (1 s after it, at most), leaving the command
    pending, rather than outliving its time."""
    from core import communication_commands
    monkeypatch.setattr(communication_commands, "DECLINE_LATER_SECONDS", 0.3, raising=False)

    class Commands:
        async def update_one(self, *args, **kwargs):
            await asyncio.sleep(30)  # never gets a worker thread

    class Database:
        message_send_commands = Commands()

    async def scenario():
        started = time.monotonic()
        await communication_commands._decline_later(Database(), "r2a-queued-" + "0" * 50, {"state": "rejected"})
        return time.monotonic() - started

    async def bounded():
        try:
            return await asyncio.wait_for(scenario(), 10)
        except asyncio.TimeoutError:
            return None

    with caplog.at_level(logging.WARNING, logger="core.communication_commands"):
        took = asyncio.run(bounded())
    assert took is not None and took < 2.0, took  # 0.3 s, and the 1 s the wait has past the driver's limit
    # The try that ran out may still land (only while the command is pending): the log doesn't say it stays pending.
    logged = [r.getMessage() for r in caplog.records if "wasn't confirmed after" in r.getMessage()]
    assert logged == ["send command r2a-queued-0: its decline as not stored wasn't confirmed after 1 tries: "
                      "TimeoutError; it may stay pending"], logged


def test_a_background_decline_whose_try_ran_out_in_flight_may_still_have_landed(replica_set, monkeypatch, caplog):
    """A try whose write reached the server but whose answer came back too late: the decline's wait runs out while
    the call is still in flight on Motor's worker thread, so the decline gives up without knowing and says so ("wasn't
    confirmed", "may stay pending"). Here the write did land: the command is declined all the same."""
    db = replica_set
    key = "r2a-in-flight-" + "0" * 50
    db.message_send_commands.insert_one({"_id": key, "state": "pending"})
    from core import communication_commands
    monkeypatch.setattr(communication_commands, "DECLINE_LATER_SECONDS", 0.3, raising=False)
    finished = threading.Event()
    # The test closes ``gate`` before it returns: a write that started before then is registered (and waited for by
    # the teardown); one that starts later (its call picked up by a worker thread only after the test gave up on it)
    # writes nothing, so nothing can write while the database is cleared. A write that never starts leaves nothing to
    # wait for.
    gate = {"lock": threading.Lock(), "closed": False}
    original = pymongo.collection.Collection._update_retryable

    def applied_then_late(self, criteria, document, *args, **kwargs):
        if self.name != "message_send_commands" or criteria.get("_id") != key:
            return original(self, criteria, document, *args, **kwargs)
        with gate["lock"]:
            if gate["closed"]:
                raise RuntimeError("the test has ended: this write would land while the database is cleared")
            _HELD_OPERATIONS.append(finished)
        try:
            result = original(self, criteria, document, *args, **kwargs)  # applied on the server
            time.sleep(2)  # its answer comes back after the decline's wait (0.3 s, and 1 s past it) has run out
            return result
        finally:
            finished.set()

    monkeypatch.setattr(pymongo.collection.Collection, "_update_retryable", applied_then_late)

    async def scenario():
        motor_client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await communication_commands._decline_later(motor_client[db.name], key,
                                                        {"state": "rejected", "reason": "not_stored"})
            await asyncio.get_running_loop().run_in_executor(None, finished.wait, 10)  # the call in flight ends
        finally:
            with gate["lock"]:
                gate["closed"] = True
            motor_client.close()

    with caplog.at_level(logging.WARNING, logger="core.communication_commands"):
        asyncio.run(scenario())
    assert finished.is_set()
    logged = [r.getMessage() for r in caplog.records if "wasn't confirmed after" in r.getMessage()]
    assert logged == ["send command r2a-in-fligh: its decline as not stored wasn't confirmed after 1 tries: "
                      "TimeoutError; it may stay pending"], logged
    assert db.message_send_commands.find_one({"_id": key}) == {"_id": key, "state": "rejected", "reason": "not_stored"}


def test_a_background_decline_whose_pause_overran_its_time_tries_no_more(monkeypatch, caplog):
    """A pause that sleeps past the decline's time (a busy event loop, say) starts no further try: the decline ends
    there, leaving the command pending. The clock is simulated."""
    from core import communication_commands
    from pymongo import _csot
    from pymongo.errors import ServerSelectionTimeoutError
    clock = {"now": 1000.0}
    limits = []
    monkeypatch.setattr(communication_commands, "DECLINE_LATER_SECONDS", 0.5, raising=False)
    monkeypatch.setattr(communication_commands, "DECLINE_PAUSES", (0.1,), raising=False)
    monkeypatch.setattr(communication_commands, "_now", lambda: clock["now"], raising=False)

    async def overslept(seconds):
        clock["now"] += seconds + 1.0
        await asyncio.sleep(0)

    monkeypatch.setattr(communication_commands, "_pause", overslept, raising=False)

    class Commands:
        async def update_one(self, *args, **kwargs):
            limits.append(_csot.get_timeout())
            raise ServerSelectionTimeoutError("no primary at private-host-17:27017")

    class Database:
        message_send_commands = Commands()

    with caplog.at_level(logging.WARNING, logger="core.communication_commands"):
        asyncio.run(communication_commands._decline_later(Database(), "r2a-overran-" + "0" * 50, {"state": "rejected"}))
    assert limits == [0.5], limits
    logged = [r.getMessage() for r in caplog.records if "wasn't confirmed after" in r.getMessage()]
    assert logged == ["send command r2a-overran-: its decline as not stored wasn't confirmed after 1 tries: "
                      "ServerSelectionTimeoutError; it may stay pending"], logged


def test_a_background_decline_never_moves_a_command_that_is_no_longer_pending(replica_set):
    """A late decline (one that lands after the command has completed, say) changes nothing."""
    db = replica_set
    done = {"_id": "r2a-completed-key", "state": "completed", "resource_id": "msg-done"}
    db.message_send_commands.insert_one(dict(done))
    from core import communication_commands

    async def scenario():
        motor_client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await communication_commands._decline_later(motor_client[db.name], done["_id"],
                                                        {"state": "rejected", "reason": "not_stored"})
        finally:
            motor_client.close()

    asyncio.run(scenario())
    assert db.message_send_commands.find_one({"_id": done["_id"]}) == done


def test_a_decline_after_a_cancelled_request_is_tried_again_until_it_lands(client, replica_set, monkeypatch):
    """The request is cancelled while its session is being started, the start fails, and the decline that follows
    finds the database still out: it is tried again, each try under a short limit, until it lands."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    from core import communication_commands
    from pymongo import _csot
    from pymongo.errors import ServerSelectionTimeoutError
    monkeypatch.setattr(communication_commands, "DECLINE_PAUSES", (0.05, 0.1), raising=False)
    request = _watch_the_request(monkeypatch)
    original_update_one = motor.motor_asyncio.AsyncIOMotorCollection.update_one
    limits = []

    async def cancelled_then_no_server(self, *args, **kwargs):
        request["task"].cancel()
        deadline = time.monotonic() + 10
        while not request["task"].done() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        raise ServerSelectionTimeoutError("no primary at private-host-17:27017")

    async def out_then_back(self, filter, update, *args, **kwargs):
        if _decline_calls(self, filter, kwargs):
            limits.append(_csot.get_timeout())
            if len(limits) <= 2:
                raise ServerSelectionTimeoutError("no primary at private-host-17:27017")
        return await original_update_one(self, filter, update, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClient, "start_session", cancelled_then_no_server)
    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "update_one", out_then_back)
    with pytest.raises(BaseException) as raised:
        _send(client, admin, [att], subject="Cancelled in an outage", request_id="r2a-cancelled-outage")
    assert "CancelledError" in type(raised.value).__name__
    assert _wait_for(lambda: client.get("/api/messages/send-receipts/r2a-cancelled-outage", headers=admin).json()
                     == NOT_STORED_RECEIPT, 20), limits
    monkeypatch.undo()
    assert len(limits) == 3, limits
    assert all(limit is not None and 0 < limit <= 5.0 for limit in limits), limits
    assert db.message_attachments.find_one({"id": att})["message_id"] is None


def test_a_session_that_cannot_be_started_is_answered_not_sent(client, replica_set, monkeypatch):
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    from pymongo.errors import ServerSelectionTimeoutError

    async def no_server(self, *args, **kwargs):
        raise ServerSelectionTimeoutError("no primary at private-host-17:27017")

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClient, "start_session", no_server)
    answered = _send(client, admin, [att], subject="No server", request_id="r2a-no-server")
    monkeypatch.undo()

    assert answered.status_code == 503 and answered.json()["detail"] == NOT_SENT
    assert client.get("/api/messages/send-receipts/r2a-no-server", headers=admin).json() == NOT_STORED_RECEIPT
    assert db.message_attachments.find_one({"id": att})["message_id"] is None


def test_a_request_cancelled_while_its_session_is_being_started_is_declined_when_the_start_fails(
        client, replica_set, monkeypatch):
    """The request is cancelled while the transaction's session is being started, and the start then fails: no
    transaction began and nothing was stored, so the send is declined as such rather than left pending for good."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    request = _watch_the_request(monkeypatch)
    from pymongo.errors import ServerSelectionTimeoutError

    async def cancelled_then_no_server(self, *args, **kwargs):
        request["task"].cancel()  # the request is cancelled while its session is being started
        deadline = time.monotonic() + 10
        while not request["task"].done() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)  # the start fails only once the request has ended
        raise ServerSelectionTimeoutError("no primary at private-host-17:27017")

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClient, "start_session", cancelled_then_no_server)
    with pytest.raises(BaseException) as raised:
        _send(client, admin, [att], subject="Cancelled at start", request_id="r2a-cancelled-start")
    assert "CancelledError" in type(raised.value).__name__
    assert _wait_for(lambda: client.get("/api/messages/send-receipts/r2a-cancelled-start", headers=admin).json()
                     == NOT_STORED_RECEIPT)
    monkeypatch.undo()
    assert db.message_attachments.find_one({"id": att})["message_id"] is None
    assert db.messages.count_documents({"subject": "Cancelled at start"}) == 0


def test_a_request_cancelled_just_after_its_session_failed_to_start_is_declined(client, replica_set, monkeypatch):
    """The session's start fails and the try ends with nothing stored, but the cancellation lands before the request
    picks up that answer: the try ended without seeing it, so the request declines the send."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    from core import provider_messaging
    from pymongo.errors import ServerSelectionTimeoutError
    request = _watch_the_request(monkeypatch)
    original_ended = provider_messaging._ended

    def cancel_as_the_try_ends(stop, done):
        original_ended(stop, done)
        request["task"].cancel()  # runs before the request is woken with the try's answer

    async def no_server(self, *args, **kwargs):
        raise ServerSelectionTimeoutError("no primary at private-host-17:27017")

    monkeypatch.setattr(provider_messaging, "_ended", cancel_as_the_try_ends)
    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClient, "start_session", no_server)
    with pytest.raises(BaseException) as raised:
        _send(client, admin, [att], subject="Start failed", request_id="r2a-start-failed")
    assert "CancelledError" in type(raised.value).__name__
    assert _wait_for(lambda: client.get("/api/messages/send-receipts/r2a-start-failed", headers=admin).json()
                     == NOT_STORED_RECEIPT)
    monkeypatch.undo()
    assert db.message_attachments.find_one({"id": att})["message_id"] is None
    assert db.messages.count_documents({"subject": "Start failed"}) == 0


def test_a_drain_waits_for_transactions_that_outlived_their_requests(monkeypatch):
    """A transaction whose request was cancelled keeps running; the drain (with no time limit, as tests use it) waits
    for it. Shutdown's own use, with a limit and before the client closes, is tested with the shutdown handler."""
    from core import provider_messaging
    monkeypatch.setattr(provider_messaging, "_TRANSACTIONS", set())

    async def scenario():
        finished = []

        async def outlived():
            await asyncio.sleep(0.2)
            finished.append(True)

        task = asyncio.ensure_future(outlived())
        provider_messaging._TRANSACTIONS.add(task)
        task.add_done_callback(provider_messaging._TRANSACTIONS.discard)
        await provider_messaging.drain_transactions()
        return finished, set(provider_messaging._TRANSACTIONS)

    assert asyncio.run(scenario()) == ([True], set())
    # The message drain's time runs from the start of shutdown, not after the drains of the other work that runs
    # after an answer (each bounded at 10 s, one after another), so shutdown takes about 21 s at worst, not 31 s.
    from core import lifespan
    assert lifespan.MESSAGE_DRAIN_SECONDS == 10


def test_shutdown_cancels_the_message_transactions_its_drain_has_no_time_left_for_before_the_client_closes(
        monkeypatch):
    """The registered shutdown handler itself, with a stub database client and stub drains for the other work that
    runs after an answer. The message drain's time (``MESSAGE_DRAIN_SECONDS``, 10 s; 0.5 s here) counts from the
    start of shutdown: when the drains before it use it all, a transaction still running is cancelled at once, before
    the client closes; given time, one that ends is waited for, and one that doesn't is cancelled once it is spent."""
    import fastapi
    from core import invite_holds, lifespan, provider_messaging
    from routes import provider_client_requests
    monkeypatch.setattr(provider_messaging, "_TRANSACTIONS", set())
    monkeypatch.setattr(lifespan, "MESSAGE_DRAIN_SECONDS", 0.5, raising=False)
    events = []

    class Client:
        def close(self):
            events.append("client closed")

    monkeypatch.setattr(lifespan, "client", Client())

    def shut_down(earlier_drains_take, transaction_takes):
        events.clear()

        async def earlier_drain():
            await asyncio.sleep(earlier_drains_take / 2)

        monkeypatch.setattr(provider_client_requests, "drain_deliveries", earlier_drain)
        monkeypatch.setattr(invite_holds, "drain", earlier_drain)
        app = fastapi.FastAPI()
        lifespan.register_lifecycle(app, send_nudges=None)
        [handler] = [h for h in app.router.on_shutdown if h.__name__ == "shutdown_db_client"]

        async def scenario():
            async def transaction():
                try:
                    await asyncio.sleep(transaction_takes)
                    events.append("transaction ended")
                except asyncio.CancelledError:
                    events.append("transaction cancelled")
                    raise

            provider_messaging._hold(asyncio.ensure_future(transaction()))
            await asyncio.sleep(0)
            started = asyncio.get_running_loop().time()
            await handler()
            return asyncio.get_running_loop().time() - started

        return asyncio.run(scenario())

    # The drains before it used all 0.5 s: cancelled at once, so shutdown takes their 1 s, not 1 s and 0.5 s more.
    took = shut_down(earlier_drains_take=1.0, transaction_takes=30)
    assert events == ["transaction cancelled", "client closed"] and took < 1.4, (events, took)
    took = shut_down(earlier_drains_take=0, transaction_takes=0.2)
    assert events == ["transaction ended", "client closed"] and took < 1, (events, took)
    took = shut_down(earlier_drains_take=0, transaction_takes=30)
    assert events == ["transaction cancelled", "client closed"] and 0.45 <= took < 1.5, (events, took)


def test_a_drain_out_of_time_cancels_the_transactions_still_running(monkeypatch):
    """Shutdown's drain whose time is already spent (the drains before it used it all) still cancels the transactions
    still running before the database client closes, as one whose time runs out does; one given time waits for
    them. (What a cancelled transaction task does with its session is tested with the driver's own operation, in
    test_a_transaction_cancelled_by_the_event_loop_leaves_its_session_to_the_server.)"""
    from core import provider_messaging
    monkeypatch.setattr(provider_messaging, "_TRANSACTIONS", set())

    async def scenario(timeout, runs_for):
        async def held():
            await asyncio.sleep(runs_for)
        task = asyncio.ensure_future(held())
        provider_messaging._hold(task)
        await asyncio.sleep(0)  # the task has started
        started = asyncio.get_running_loop().time()
        await provider_messaging.drain_transactions(timeout=timeout)
        return task.done(), task.cancelled(), asyncio.get_running_loop().time() - started

    done, cancelled, took = asyncio.run(scenario(0, 30))
    assert (done, cancelled) == (True, True) and took < 0.3, took
    done, cancelled, took = asyncio.run(scenario(-2.5, 30))   # the drains before it overran its 10 s
    assert (done, cancelled) == (True, True) and took < 0.3, took
    done, cancelled, took = asyncio.run(scenario(0.5, 30))
    assert (done, cancelled) == (True, True) and 0.45 <= took < 1.5, took
    done, cancelled, took = asyncio.run(scenario(5, 0.2))
    assert (done, cancelled) == (True, False) and took < 2, took


def test_a_background_decline_cancelled_as_its_write_fails_stops_instead_of_trying_again(monkeypatch, caplog):
    """Shutdown cancels a background decline in the same step as its write fails. On Python 3.11 ``asyncio.wait_for``
    then raises the write's error instead of the cancellation; the decline still stops (cancelled, not confirmed)
    rather than trying again past shutdown's drain."""
    from core import communication_commands
    from pymongo.errors import AutoReconnect
    monkeypatch.setattr(communication_commands, "DECLINE_LATER_SECONDS", 3.0, raising=False)
    calls = []

    async def scenario():
        written = asyncio.get_running_loop().create_future()

        class Commands:
            def update_one(self, *args, **kwargs):
                calls.append(args)
                return written

        class Database:
            message_send_commands = Commands()

        task = asyncio.ensure_future(communication_commands._decline_later(
            Database(), "r2a-race-" + "0" * 55, {"state": "rejected", "reason": "not_stored"}))
        while not calls:
            await asyncio.sleep(0)
        written.set_exception(AutoReconnect("connection reset"))
        task.cancel()  # the task resumes with both: the write's error and the cancellation
        await asyncio.wait([task], timeout=5)
        return task

    with caplog.at_level(logging.WARNING, logger="core.communication_commands"):
        task = asyncio.run(scenario())
    assert task.cancelled(), "the decline went on after its cancellation"
    assert len(calls) == 1, calls
    logged = [r.getMessage() for r in caplog.records if r.name == "core.communication_commands"]
    assert logged == ["send command r2a-race-000: its decline as not stored was cancelled, not confirmed; it may stay "
                      "pending"], logged


def test_a_send_s_error_events_carry_no_frame_variables():
    """With Sentry on, an error log attaches the current stack with its frames' variables (``attach_stacktrace``), and
    the request's JSON body (it runs in the request's scope). In a send they hold the message (subject, body,
    recipients), the sender and the database error, whose text can name a host: frames in core.provider_messaging and
    core.communication_commands lose their variables, and those modules' events their request body. So does every other
    frame and logger since the rule covers every route (test_sentry_no_record_content.py)."""
    from core import monitoring
    held = {"doc": {"body": "Bring Comet in"}, "user": {"email": "r2a_admin@example.test"},
            "exc": "OperationFailure('Transaction numbers are only allowed on private-host-17:27017')"}
    event = {"level": "error", "logger": "core.provider_messaging",
             "request": {"url": "https://api.example/api/messages",
                         "data": {"subject": "Farrier Friday", "body": "Bring Comet in"}},
             "threads": {"values": [{"stacktrace": {"frames": [
                 {"module": "asyncio.events", "vars": {"self": "<Handle>"}},
                 {"module": "core.communication_commands", "vars": dict(held)},
                 {"module": "core.provider_messaging", "vars": dict(held)}]}}]}}
    out = monitoring._before_send(event, {})
    frames = out["threads"]["values"][0]["stacktrace"]["frames"]
    assert [f["module"] for f in frames if "vars" in f] == [], frames
    assert "Bring Comet in" not in repr(out) and "private-host-17" not in repr(out)
    assert "r2a_admin@example.test" not in repr(out) and out["request"]["data"] == "[Filtered]"
    for logger in ("core.communication_commands", "core.other"):
        other = {"level": "error", "logger": logger,
                 "request": {"url": "https://api.example/api/messages", "data": {"body": "Bring Comet in"}}}
        kept = monitoring._before_send(other, {})["request"]["data"]
        assert kept == "[Filtered]", logger


def test_a_request_cancelled_as_its_not_sent_decline_fails_is_still_cancelled(monkeypatch):
    """The request is cancelled in the same step as its own decline write fails. On Python 3.11 ``asyncio.wait_for``
    then raises the write's error instead of the cancellation; the decline still goes to the background, and the
    request is still cancelled rather than answered."""
    from core import communication_commands
    from pymongo.errors import AutoReconnect
    later = []
    monkeypatch.setattr(communication_commands, "_decline_in_the_background",
                        lambda db, key, rejected, why: later.append(why))

    async def scenario():
        written = asyncio.get_running_loop().create_future()
        calls = []

        class Commands:
            def update_one(self, *args, **kwargs):
                calls.append(args)
                return written

        class Database:
            message_send_commands = Commands()

        task = asyncio.ensure_future(communication_commands._decline_not_stored(
            Database(), "r2a-race-" + "1" * 55, {"state": "rejected", "reason": "not_stored"}))
        while not calls:
            await asyncio.sleep(0)
        written.set_exception(AutoReconnect("connection reset"))
        task.cancel()  # the task resumes with both: the write's error and the cancellation
        await asyncio.wait([task], timeout=5)
        return task

    task = asyncio.run(scenario())
    # 3.11: the write's error, then the dropped cancellation re-raised; 3.12+: the cancellation itself. Either way
    # the decline goes to the background exactly once and the request ends cancelled.
    assert later in (["AutoReconnect"], ["request cancelled"]), later
    assert task.cancelled(), "the cancelled request went on to its answer"


def test_a_request_cancelled_as_its_not_sent_decline_lands_is_still_cancelled(monkeypatch):
    """As above, but the decline write lands in the same step as the cancellation: on Python 3.11 ``asyncio.wait_for``
    then returns the write's result and drops the cancellation. The request still ends cancelled rather than
    answered (on 3.12+ the cancellation arrives itself, and the decline is also made again in the background, which
    only moves a pending command)."""
    from core import communication_commands
    later = []
    monkeypatch.setattr(communication_commands, "_decline_in_the_background",
                        lambda db, key, rejected, why: later.append(why))

    async def scenario():
        written = asyncio.get_running_loop().create_future()
        calls = []

        class Commands:
            def update_one(self, *args, **kwargs):
                calls.append(args)
                return written

        class Database:
            message_send_commands = Commands()

        task = asyncio.ensure_future(communication_commands._decline_not_stored(
            Database(), "r2a-race-" + "2" * 55, {"state": "rejected", "reason": "not_stored"}))
        while not calls:
            await asyncio.sleep(0)
        written.set_result(None)
        task.cancel()  # the task resumes with both: the write's result and the cancellation
        await asyncio.wait([task], timeout=5)
        return task

    task = asyncio.run(scenario())
    assert later in ([], ["request cancelled"]), later
    assert task.cancelled(), "the cancelled request went on to its answer"


def test_a_held_background_task_that_fails_is_logged_by_its_class(caplog):
    """A decline left to the background that fails for a reason it doesn't handle leaves its send pending; that is
    logged (its class only, never its text), not dropped silently."""
    from core import provider_messaging

    async def scenario():
        async def fails():
            raise RuntimeError("text that names r2a_admin@example.test")
        task = asyncio.ensure_future(fails())
        provider_messaging._hold(task)
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.sleep(0)  # the done callback runs

    with caplog.at_level(logging.WARNING, logger="core.provider_messaging"):
        asyncio.run(scenario())
    logged = [r for r in caplog.records if r.name == "core.provider_messaging"]
    assert [r.getMessage() for r in logged] == ["a message send's background work failed: RuntimeError"], logged
    assert logged[0].levelno == logging.ERROR


def _code_only(source):
    """The source without comment lines, so a mention in a comment never satisfies an order check."""
    return "\n".join(line for line in source.splitlines() if not line.strip().startswith("#"))


def _cancel_the_transaction_task_in_flight(monkeypatch, watch, *, during):
    """The event loop itself cancels the transaction's task (shutdown) while the driver runs ``during`` on the session
    on Motor's worker thread: the claim, or the abort that follows a failed insert. The driver's operation goes on once
    the task has ended, as Motor's thread would."""
    original_insert = motor.motor_asyncio.AsyncIOMotorCollection.insert_one

    def insert_one(self, document, *args, **kwargs):
        if self.name == "messages" and kwargs.get("session") is not None and during == "abort":
            watch["lsid"] = _session_id(kwargs["session"])  # watched from here on, so the abort itself is seen
            raise RuntimeError("write lost")
        return original_insert(self, document, *args, **kwargs)

    def cancelled_in_flight(session):
        _cancel_from_the_driver(watch["task"])
        _until_done(watch["task"], watch)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "insert_one", insert_one)
    _watch_the_transaction_task(monkeypatch, watch)
    _hold_in_the_driver(monkeypatch, watch, during, cancelled_in_flight)


@pytest.mark.parametrize("during", ["claim", "abort"])
def test_a_transaction_cancelled_by_the_event_loop_leaves_its_session_to_the_server(
        client, replica_set, monkeypatch, caplog, during):
    """Only the event loop cancels the transaction's own task (shutdown). An operation may still be running on its
    session then, so the session is neither aborted again nor ended from the loop: it is left to the server, which
    ends the transaction after its lifetime, and the log says so. Nothing is stored."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    watch = {"lsid": None, "events": []}
    _cancel_the_transaction_task_in_flight(monkeypatch, watch, during=during)
    _watch_the_transaction_session(monkeypatch, watch)
    try:
        with caplog.at_level(logging.WARNING, logger="core.provider_messaging"):
            with pytest.raises(BaseException) as raised:
                _send(client, admin, [att], subject="Shutdown")
            assert "CancelledError" in type(raised.value).__name__
            assert _wait_for(lambda: f"{during} finished" in watch["events"]), watch
        # Nothing else touched the session while the driver ran on it, or after: no abort during the claim, and the
        # one abort the failed insert asked for is never repeated, nor the session ended, from the loop.
        assert watch["events"] == {"claim": ["claim started", "claim finished"],
                                   "abort": ["abort", "abort started", "abort finished"]}[during], watch
        assert any("left to the server" in r.getMessage() for r in caplog.records)
    finally:
        # The server's transaction is ended only once the driver's operation on its session has finished, on every
        # path. An operation still running after this wait is never cut off: the test fails below instead, and the
        # server ends the transaction after its lifetime.
        finished = (f"{during} started" not in watch["events"]
                    or _wait_for(lambda: f"{during} finished" in watch["events"], 60))
        if finished:
            _end_dead_session(db, watch.get("lsid"))
    assert finished, f"the driver's {during} was still running on the session: {watch}"
    assert db.messages.count_documents({"subject": "Shutdown"}) == 0
    assert db.message_attachments.find_one({"id": att})["message_id"] is None


def test_a_transaction_that_fails_after_its_request_was_cancelled_logs_its_error_class(
        client, replica_set, monkeypatch, caplog):
    """The request is cancelled while its claim is in flight, and the claim then finds the file taken: nobody awaits
    the transaction's answer any more, so its error is logged by class (never its text) and nothing is stored."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    request = _watch_the_request(monkeypatch)
    watch = {"lsid": None, "events": []}

    def taken_while_cancelled(session):
        _cancel_from_the_driver(request["task"])  # the request is cancelled while the driver runs its claim
        _until_done(request["task"], watch)
        db.message_attachments.update_one({"id": att}, {"$set": {"message_id": "msg-rival"}})  # meanwhile, taken

    _hold_in_the_driver(monkeypatch, watch, "claim", taken_while_cancelled)
    _watch_the_transaction_session(monkeypatch, watch)
    with caplog.at_level(logging.WARNING, logger="core.provider_messaging"):
        with pytest.raises(BaseException) as raised:
            _send(client, admin, [att], subject="Taken", request_id="r2a-taken")
        assert "CancelledError" in type(raised.value).__name__
        assert _wait_for(lambda: "session ended" in watch["events"]), watch
        assert watch["events"][:2] == ["claim started", "claim finished"], watch
        assert _wait_for(lambda: any("ended after its request was cancelled" in r.getMessage() for r in caplog.records))
    logged = [r.getMessage() for r in caplog.records if "ended after its request was cancelled" in r.getMessage()]
    assert logged == ["a message transaction ended after its request was cancelled: HTTPException"]
    assert db.messages.count_documents({"subject": "Taken"}) == 0
    # Nothing was stored, so the cancelled send is declined as such, not left "not yet confirmed".
    assert _wait_for(lambda: client.get("/api/messages/send-receipts/r2a-taken", headers=admin).json()
                     == NOT_STORED_RECEIPT)


def test_a_send_refused_before_any_file_is_touched_is_declined_with_the_usual_receipt(
        client, isolated_app_database, monkeypatch):
    """A refusal whose detail is a structured answer (the addressee can't receive it) records its command as declined
    with no reason, and its receipt keeps today's wording."""
    db = isolated_app_database
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    refused = client.post("/api/messages", headers=admin, json={
        "subject": "Nobody", "body": "x", "to_user_id": "r2a_nobody", "attachment_ids": ["att-not-reached"],
        "request_id": "r2a-nobody"})
    assert refused.status_code == 422 and refused.json()["detail"]["code"] == "NO_ELIGIBLE_RECIPIENT"
    command = db.message_send_commands.find_one({"actor_id": "r2a_admin"}, {"_id": 0})
    # FF-31-R012 PR 2 (Q4): the claim also records when it was made and the files it asked for.
    assert set(command) == {"barn_id", "actor_id", "fingerprint", "state", "status_code", "claimed_at", "attachment_ids"}
    assert (command["state"], command["status_code"]) == ("rejected", 422)
    assert client.get("/api/messages/send-receipts/r2a-nobody", headers=admin).json() == {
        "state": "rejected",
        "message": "The send was declined. Review the current recipient and guardian requirements before sending again."}

def test_a_request_cancelled_between_tries_is_declined_as_nothing_stored(client, replica_set, monkeypatch):
    """Another transaction holds the file, so the first try conflicts; the request is cancelled while the send waits
    before its next try. Nothing is stored and no try is running, so the send is declined as such."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    from core import provider_messaging
    request = _watch_the_request(monkeypatch)
    calls = _record_writes(monkeypatch)
    held = []

    class _CancelAsThePauseStarts:
        def __getitem__(self, attempt):
            request["task"].cancel()  # the request is cancelled as it starts to wait before its next try
            return 1.0

    original_hold = provider_messaging._hold

    def hold(task):
        held.append(task)
        original_hold(task)

    monkeypatch.setattr(provider_messaging, "_TRANSACTION_PAUSES", _CancelAsThePauseStarts())
    monkeypatch.setattr(provider_messaging, "_hold", hold)
    with db.client.start_session() as holder:
        holder.start_transaction()
        db.message_attachments.update_one({"id": att}, {"$set": {"message_id": "msg-in-progress"}}, session=holder)
        try:
            with pytest.raises(BaseException) as raised:
                _send(client, admin, [att], subject="Paused", request_id="r2a-paused")
        finally:
            holder.abort_transaction()
    assert "CancelledError" in type(raised.value).__name__
    assert len([c for c in calls if c[0] == "claim_or_stamp"]) == 1  # cancelled before its second try
    assert len(held) == 1, "declined from a task of its own, held until it ends"
    assert _wait_for(lambda: client.get("/api/messages/send-receipts/r2a-paused", headers=admin).json()
                     == NOT_STORED_RECEIPT)
    assert db.messages.count_documents({"subject": "Paused"}) == 0


def test_a_refusal_whose_code_is_not_text_is_declined_as_any_refusal():
    """Every refused send runs the reason check: a refusal detail whose ``code`` is not a string (an unhashable one,
    say) is declined exactly as before, with no reason and no error."""
    from fastapi import HTTPException as Refusal
    from core import communication_commands as commands

    class _Collection:
        def __init__(self):
            self.rows = {}

        async def insert_one(self, row):
            self.rows[row["_id"]] = dict(row)

        async def update_one(self, query, update):
            self.rows[query["_id"]].update(update["$set"])

        async def find_one(self, query, *args):
            return None

    class _Db:
        message_send_commands, messages = _Collection(), _Collection()

    async def refuse(db, user, body, request, *, new_id):
        raise Refusal(403, {"code": ["not", "text"], "message": "Refused."})

    db = _Db()
    user = {"id": "r2a_admin", "barn_id": BARN, "role": "admin"}
    with pytest.raises(Refusal):
        asyncio.run(commands.send_message_once(db, user, {"request_id": "r2a-odd-code", "subject": "x"}, None,
                                               new_id=lambda: "m", compose=refuse))
    (row,) = db.message_send_commands.rows.values()
    assert (row["state"], row["status_code"], row.get("reason")) == ("rejected", 403, None)

@pytest.mark.parametrize("commit_outcome", ["aborted_by_the_server", "no_server_at_first_ask", "answer_lost",
                                            "answer_lost_but_applied"])
def test_a_request_cancelled_while_its_commit_fails_is_declined_only_if_nothing_can_have_been_stored(
        client, replica_set, monkeypatch, caplog, commit_outcome):
    """The request is cancelled while its commit is on the wire, and the commit then fails. A commit the server aborted
    stored nothing, so the send is declined as such, as is one whose first ask found no server (no commit was sent;
    its decline lands once the transaction, still open on the server, has ended). A commit whose answer was lost may still have applied, so the
    send stays "not yet confirmed": declining it could say "nothing was stored" about a stored message. One that did
    apply is found in the store: the send reads completed, and the log says it was stored after its request was
    cancelled (its notices were not sent)."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    request = _watch_the_request(monkeypatch)
    lost = set()

    original_commit = motor.motor_asyncio.AsyncIOMotorClientSession.commit_transaction

    async def fails_after_the_cancellation(self, *args, **kwargs):
        request["task"].cancel()
        await asyncio.sleep(0.2)
        if commit_outcome == "answer_lost_but_applied":
            await original_commit(self, *args, **kwargs)
            error = ConnectionFailure("connection closed after commit")
            error._add_error_label("UnknownTransactionCommitResult")
            raise error
        if commit_outcome == "aborted_by_the_server":
            error = OperationFailure("the commit hit a write conflict", code=112)
            error._add_error_label("TransientTransactionError")
            _fail_commit(self, error, aborted_on_server=True)
        if commit_outcome == "no_server_at_first_ask":
            from pymongo.errors import ServerSelectionTimeoutError
            error = ServerSelectionTimeoutError("no primary at private-host-17:27017")
            error._add_error_label("UnknownTransactionCommitResult")  # as pymongo labels a commit's network failure
            _fail_commit(self, error, lost=lost, dirty=False)  # the transaction stays open on the server
        error = ConnectionFailure("connection lost during commit")
        error._add_error_label("UnknownTransactionCommitResult")
        _fail_commit(self, error, lost=lost)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorClientSession, "commit_transaction", fails_after_the_cancellation)
    try:
        with caplog.at_level(logging.WARNING, logger="core.provider_messaging"):
            with pytest.raises(BaseException) as raised:
                _send(client, admin, [att], subject="Commit failed", request_id="r2a-commit-failed")
            assert "CancelledError" in type(raised.value).__name__
            if commit_outcome == "no_server_at_first_ask":
                # The transaction is still open on the server: the decline lands once it has ended, when its session
                # is next used (often by the decline itself) or after its lifetime. The test also ends it, in case the
                # session isn't used again first, once the commit stub (still running: the request was cancelled
                # before it failed the commit) has noted it.
                assert _wait_for(lambda: lost, 5), "the commit stub never noted its session"
                for lsid in lost:
                    _end_dead_session(db, lsid)
            from core import provider_messaging
            assert _wait_for(lambda: not provider_messaging._TRANSACTIONS, 20)
        receipt = client.get("/api/messages/send-receipts/r2a-commit-failed", headers=admin).json()
        stored = db.messages.find_one({"subject": "Commit failed"})
        if commit_outcome in ("aborted_by_the_server", "no_server_at_first_ask"):
            assert receipt == NOT_STORED_RECEIPT
        elif commit_outcome == "answer_lost":
            assert receipt == {"state": "pending", "message": "The send outcome is not yet confirmed."}
        else:
            assert stored is not None and receipt == {"state": "completed", "result": {"id": stored["id"]}}
    finally:
        for lsid in lost:
            _end_dead_session(db, lsid)
    noted = any("stored after its request was cancelled" in r.getMessage() for r in caplog.records)
    assert noted == (commit_outcome == "answer_lost_but_applied"), [r.getMessage() for r in caplog.records]
    if commit_outcome != "answer_lost_but_applied":
        assert db.messages.count_documents({"subject": "Commit failed"}) == 0

def test_a_request_cancelled_just_after_its_try_ended_with_nothing_stored_is_declined(client, replica_set, monkeypatch):
    """The cancellation lands after the try has finished (another transaction holds the file, so nothing was stored)
    but before the request picks up its answer: the try ended without seeing it, so the request declines the send."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    from core import provider_messaging
    request = _watch_the_request(monkeypatch)
    original_ended = provider_messaging._ended

    def cancel_as_the_try_ends(stop, done):
        original_ended(stop, done)
        request["task"].cancel()  # runs before the request is woken with the try's answer

    monkeypatch.setattr(provider_messaging, "_ended", cancel_as_the_try_ends)
    with db.client.start_session() as holder:
        holder.start_transaction()
        db.message_attachments.update_one({"id": att}, {"$set": {"message_id": "msg-in-progress"}}, session=holder)
        try:
            with pytest.raises(BaseException) as raised:
                _send(client, admin, [att], subject="Just after", request_id="r2a-just-after")
        finally:
            holder.abort_transaction()
    assert "CancelledError" in type(raised.value).__name__
    assert _wait_for(lambda: client.get("/api/messages/send-receipts/r2a-just-after", headers=admin).json()
                     == NOT_STORED_RECEIPT)
    assert db.messages.count_documents({"subject": "Just after"}) == 0


@pytest.mark.parametrize("failure", ["connection_lost", "refused"])
def test_every_abort_runs_under_a_short_time_limit(client, replica_set, monkeypatch, failure):
    """An abort that meets a database out of reach (after a lost connection, or one lost just after a refusal) would
    wait out server selection (30 s by default) before the sender hears the answer, and hold shutdown's drain as long.
    So every abort runs under a short time limit; if it runs out, the server ends the transaction after its lifetime.
    pymongo ignores an abort's own error either way."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    from pymongo import _csot
    watch = {"lsid": None, "events": []}
    original_insert = motor.motor_asyncio.AsyncIOMotorCollection.insert_one
    original_update = motor.motor_asyncio.AsyncIOMotorCollection.update_many

    def lost_at_insert(self, document, *args, **kwargs):
        if self.name == "messages" and kwargs.get("session") is not None and failure == "connection_lost":
            error = ConnectionFailure("connection to private-host-17:27017 closed")
            error._add_error_label("TransientTransactionError")
            raise error
        return original_insert(self, document, *args, **kwargs)

    def taken_first(self, filter, update, *args, **kwargs):
        if self.name == "message_attachments" and kwargs.get("session") is not None and failure == "refused":
            db.message_attachments.update_one({"id": att}, {"$set": {"message_id": "msg-rival"}})
        return original_update(self, filter, update, *args, **kwargs)

    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "insert_one", lost_at_insert)
    monkeypatch.setattr(motor.motor_asyncio.AsyncIOMotorCollection, "update_many", taken_first)
    _hold_in_the_driver(monkeypatch, watch, "abort", lambda session: watch.update(limit=_csot.get_timeout()))
    answered = _send(client, admin, [att], subject="Aborted")

    assert "abort started" in watch["events"], watch
    if failure == "connection_lost":
        assert answered.status_code == 503 and answered.json()["detail"] == NOT_SENT
    else:
        assert answered.status_code == 422
    assert watch["limit"] is not None and 0 < watch["limit"] <= 2, watch
    assert db.messages.count_documents({"subject": "Aborted"}) == 0


def test_a_request_cancelled_just_after_its_try_stored_the_message_is_logged_as_such(client, replica_set, monkeypatch,
                                                                                     caplog):
    """The commit succeeds before the cancellation lands, and the request is cancelled before it picks up the answer:
    the message, its files and its completed command are stored, its notices are not sent, and the log says so."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    from core import provider_messaging
    request = _watch_the_request(monkeypatch)
    original_ended = provider_messaging._ended

    def cancel_as_the_try_ends(stop, done):
        original_ended(stop, done)
        request["task"].cancel()  # runs before the request is woken with the try's answer

    monkeypatch.setattr(provider_messaging, "_ended", cancel_as_the_try_ends)
    with caplog.at_level(logging.WARNING, logger="core.provider_messaging"):
        with pytest.raises(BaseException) as raised:
            _send(client, admin, [att], subject="Stored just before", request_id="r2a-stored-just-before")
    assert "CancelledError" in type(raised.value).__name__
    stored = db.messages.find_one({"subject": "Stored just before"})
    assert stored is not None and db.message_attachments.find_one({"id": att})["message_id"] == stored["id"]
    assert client.get("/api/messages/send-receipts/r2a-stored-just-before", headers=admin).json() == {
        "state": "completed", "result": {"id": stored["id"]}}
    assert any("stored after its request was cancelled" in r.getMessage() for r in caplog.records)


def test_every_safeguarding_gate_runs_before_the_transaction_stores_the_message():
    from core import provider_messaging
    source = _code_only(inspect.getsource(provider_messaging.compose_message))
    store = source.index("_store_with_attachments(")
    for gate in ("require_sender_for_minors", "message_minor_communication_gate", "message_guardian_minor_safeguarding_gate",
                 "apply_message_minor_recipient_rules", "delivery_policy_record"):
        assert source.index(gate) < store, gate


def test_a_message_stored_with_its_files_still_records_its_outcomes_and_notice(client, replica_set, monkeypatch):
    """A message stored with its files in the transaction still has its outcomes recorded and its readers' notice
    queued afterwards, as today."""
    db = replica_set
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    att = _confirmed(client, admin)
    from core import message_notices, message_outcomes
    calls = []
    original_record, original_emit = message_outcomes.record_send, message_notices.emit

    async def record_send(db_, message, readers):
        calls.append(("outcomes", message["id"]))
        return await original_record(db_, message, readers)

    async def emit(db_, message, sender, audience=None):
        calls.append(("notice", message["id"]))
        return await original_emit(db_, message, sender, audience=audience)

    monkeypatch.setattr(message_outcomes, "record_send", record_send)
    monkeypatch.setattr(message_notices, "emit", emit)
    sent = _send(client, admin, [att], subject="Noticed")
    assert sent.status_code == 200, sent.text
    stored = db.messages.find_one({"subject": "Noticed"})
    assert stored is not None and db.message_attachments.find_one({"id": att})["message_id"] == stored["id"]
    assert calls == [("outcomes", stored["id"]), ("notice", stored["id"])], calls


def test_a_message_without_attachments_is_stored_as_before(client, isolated_app_database, monkeypatch):
    """A pin of unchanged behaviour: no files, no transaction, one plain insert, on any server (a standalone too, which
    is why this test doesn't ask for a replica set)."""
    db = isolated_app_database
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    calls = _record_writes(monkeypatch)
    sent = _send(client, admin, [], subject="No files")
    assert sent.status_code == 200, sent.text
    assert _shape(calls) == [("insert", sent.json()["id"], False)]


# --- refusals keep today's receipt -------------------------------------------------------------------------------


def test_a_refused_send_is_declined_with_the_usual_receipt(client, isolated_app_database, monkeypatch):
    """A send refused because a file can't be claimed records its command as declined with no reason, and its receipt
    keeps today's wording."""
    db = isolated_app_database
    _seed(db)
    admin = _headers("r2a_admin", "admin")
    refused = _send(client, admin, ["att-that-does-not-exist"], subject="Refused", request_id="r2a-refused")
    assert refused.status_code == 422
    command = db.message_send_commands.find_one({"actor_id": "r2a_admin"}, {"_id": 0})
    assert {k: command.get(k) for k in ("state", "status_code", "reason", "resource_id")} == {
        "state": "rejected", "status_code": 422, "reason": None, "resource_id": None}
    # FF-31-R012 PR 2 (Q4): the claim also records when it was made and the files it asked for.
    assert set(command) == {"barn_id", "actor_id", "fingerprint", "state", "status_code", "claimed_at", "attachment_ids"}
    assert client.get("/api/messages/send-receipts/r2a-refused", headers=admin).json() == {
        "state": "rejected",
        "message": "The send was declined. Review the current recipient and guardian requirements before sending again."}

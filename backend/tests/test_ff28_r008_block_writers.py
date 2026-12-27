"""FF-28-R008 PR 2: block and unblock, the shared contact gate, and the check inside a send's transaction (test-first).

The acting lead's Cedar decision (#1817, 7 Dec 2026): Communications owns the shared participant gate and its unique
barn/user index, the block and unblock writers, and the session-aware contact read. A send writes both participants'
gates in sorted order, rereads the block inside its transaction, and commits; a block writes the same two gates in the
transaction that changes the block row. So whichever commits second sees the first: a block that commits first refuses
the send, and a send that commits first is kept while the block waits on the gate. Synthetic people only."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import motor.motor_asyncio
import pytest
from fastapi import HTTPException
from pymongo import monitoring
from pymongo.errors import DuplicateKeyError, OperationFailure, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core import contact_blocks, contact_gates
from test_ff28_r008_contact_blocks import (BARN, OTHER_BARN, _NoReads, _seed, switched_off,  # noqa: F401
                                           switched_on)


class _Seen(monitoring.CommandListener):
    def __init__(self):
        self.commands = []

    def started(self, event):
        self.commands.append((event.command_name, event.command))

    def succeeded(self, event):
        pass

    def failed(self, event):
        pass


@pytest.fixture(autouse=True)
def first_use(isolated_app_database):
    """Review 1: conftest clears rows but keeps collections and indexes, so each test here starts from the store's
    first use: no gate or block collection."""
    isolated_app_database.drop_collection(contact_gates.COLLECTION)
    isolated_app_database.drop_collection(contact_blocks.BLOCKS)
    yield


def _run(db, call, seen=None, prepared=True):
    """``call(client, mdb)`` on a Motor client of its own. Like every caller that writes gates, it first prepares the
    store (the indexes, made outside any transaction) unless told not to."""
    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"],
                                                        event_listeners=[seen] if seen else [])
        try:
            if prepared:
                await contact_blocks.ensure_indexes(client[db.name])
            return await call(client, client[db.name])
        finally:
            client.close()
    return asyncio.run(run())


async def _in_txn(client, work):
    async with await client.start_session() as session:
        async with session.start_transaction(read_concern=ReadConcern("snapshot"),
                                             write_concern=WriteConcern("majority")):
            return await work(session)


def _gates(db):
    return {(r["barn_id"], r["user_id"]): r.get("revision") for r in db.contact_gates.find({}, {"_id": 0})}


def _allowed(db, sender, recipient):
    return _run(db, lambda c, m: contact_blocks.contact_allowed(m, barn_id=BARN, sender_id=sender,
                                                                recipient_id=recipient))


def _block(db, blocker, blocked, barn=BARN):
    return _run(db, lambda c, m: contact_blocks.record_block(m, barn_id=barn, blocker_user_id=blocker,
                                                             blocked_user_id=blocked))


# ---------------- The shared participant gate ----------------

def test_touch_writes_one_gate_per_person_in_sorted_order_inside_the_transaction(isolated_app_database):
    db = _seed(isolated_app_database)
    seen = _Seen()

    async def work(client, m):
        async def touch(s):
            await contact_gates.touch(m, BARN, ["groom_g", "admin_a", "groom_g"], session=s)
            return s.session_id
        return await _in_txn(client, touch)
    lsid = _run(db, work, seen)
    updates = [c for name, c in seen.commands if name == "update" and c["update"] == contact_gates.COLLECTION]
    assert [u["updates"][0]["q"]["user_id"] for u in updates] == ["admin_a", "groom_g"]
    assert all(u["lsid"] == lsid and u.get("txnNumber") is not None and u.get("autocommit") is False for u in updates)
    assert _gates(db) == {(BARN, "admin_a"): 1, (BARN, "groom_g"): 1}
    _run(db, lambda c, m: _in_txn(c, lambda s: contact_gates.touch(m, BARN, ["groom_g"], session=s)))
    assert _gates(db) == {(BARN, "admin_a"): 1, (BARN, "groom_g"): 2}
    rows = list(db.contact_gates.find({}, {"_id": 0}))
    assert all(set(r) == {"barn_id", "user_id", "revision"} for r in rows)          # who and where, nothing else


def test_touch_refuses_without_a_transaction_and_writes_nothing(isolated_app_database):
    db = _seed(isolated_app_database)

    async def outside(client, m):
        with pytest.raises(contact_gates.GateUnavailable):
            await contact_gates.touch(m, BARN, ["groom_g"], session=None)
        async with await client.start_session() as plain:
            with pytest.raises(contact_gates.GateUnavailable):
                await contact_gates.touch(m, BARN, ["groom_g"], session=plain)
    _run(db, outside)
    assert db.contact_gates.count_documents({}) == 0


@pytest.mark.parametrize("barn,people", [(BARN, [" groom_g"]), (BARN, [""]), (BARN, [None]), (BARN, []),
                                         (BARN, [["groom_g"]]), (BARN + " ", ["groom_g"]), (None, ["groom_g"]),
                                         (BARN, ["g" * 101])],
                         ids=["padded", "empty", "none", "nobody", "list", "padded-barn", "no-barn", "too-long"])
def test_touch_refuses_an_id_it_cannot_read(isolated_app_database, barn, people):
    db = _seed(isolated_app_database)
    with pytest.raises(ValueError):
        _run(db, lambda c, m: _in_txn(c, lambda s: contact_gates.touch(m, barn, people, session=s)))
    assert db.contact_gates.count_documents({}) == 0


def test_touch_refuses_until_the_store_is_prepared_and_makes_nothing_inside_a_transaction(isolated_app_database):
    """Review 1: a collection made inside an open transaction fails that transaction at commit, so touch never makes
    its index there. A caller prepares the store first (contact_blocks.ensure_indexes) or gets no gate."""
    db = _seed(isolated_app_database)
    with pytest.raises(contact_gates.GateUnavailable):
        _run(db, lambda c, m: _in_txn(c, lambda s: contact_gates.touch(m, BARN, ["groom_g"], session=s)),
             prepared=False)
    assert contact_gates.COLLECTION not in db.list_collection_names()


def test_touch_refuses_a_gate_collection_dropped_since_it_was_prepared(isolated_app_database):
    """Review 2: nothing is remembered about the index, so a collection dropped after preparing is noticed. Otherwise
    the transaction would make it again without its unique index, and two first gates would no longer conflict."""
    db = _seed(isolated_app_database)
    _run(db, lambda c, m: _in_txn(c, lambda s: contact_gates.touch(m, BARN, ["groom_g"], session=s)))
    db.drop_collection(contact_gates.COLLECTION)
    with pytest.raises(contact_gates.GateUnavailable):
        _run(db, lambda c, m: _in_txn(c, lambda s: contact_gates.touch(m, BARN, ["groom_g"], session=s)),
             prepared=False)
    assert contact_gates.COLLECTION not in db.list_collection_names()


def test_a_block_refuses_a_block_collection_dropped_since_it_was_prepared(isolated_app_database):
    """Review 3: block() reads its own unique index too, not only the gate's."""
    db = _seed(isolated_app_database)
    _block(db, "owner_o", "groom_g")
    db.drop_collection(contact_blocks.BLOCKS)
    with pytest.raises(contact_gates.GateUnavailable):
        _run(db, lambda c, m: _in_txn(c, lambda s: contact_blocks.block(
            m, barn_id=BARN, blocker_user_id="owner_o", blocked_user_id="groom_g", session=s)), prepared=False)
    assert contact_blocks.BLOCKS not in db.list_collection_names()


async def _until_waiting_or_done(db, name, drop):
    """Until this database's drop has finished, or the server shows it waiting for a lock (review 4: only this
    database's, so another run's drop on the same server can't end the wait)."""
    async def poll():
        while not drop.done():
            ops = (await asyncio.to_thread(db.client.admin.command,
                                           {"currentOp": 1, "command.drop": name, "command.$db": db.name}))["inprog"]
            if any(op.get("waitingForLock") for op in ops):
                return
            await asyncio.sleep(0.01)
    await asyncio.wait_for(poll(), timeout=60)


@pytest.mark.parametrize("writer", ["touch", "block"])
def test_a_drop_after_the_index_check_waits_for_the_writers_transaction(isolated_app_database, monkeypatch, writer):
    """Review 3: the writer reads through the session before it checks the index, so its transaction already holds
    the collection. A drop that comes after the check waits for the transaction, which writes while the unique index
    is still there. Without that read the drop finished first and the transaction made the collection again without
    its unique index."""
    db = _seed(isolated_app_database)
    real = contact_gates.has_unique_index
    drops = []

    async def check_then_drop(collection, name):
        answer = await real(collection, name)
        if not drops:
            drops.append((collection.name, asyncio.ensure_future(asyncio.to_thread(db.drop_collection,
                                                                                   collection.name))))
            await _until_waiting_or_done(db, collection.name, drops[0][1])
        return answer
    monkeypatch.setattr(contact_gates, "has_unique_index", check_then_drop)
    write = {"touch": lambda m, s: contact_gates.touch(m, BARN, ["groom_g"], session=s),
             "block": lambda m, s: contact_blocks.block(m, barn_id=BARN, blocker_user_id="owner_o",
                                                        blocked_user_id="groom_g", session=s)}[writer]

    async def run(c, m):
        await _in_txn(c, lambda s: write(m, s))
        await drops[0][1]
    _run(db, run)
    name = drops[0][0]
    assert name not in db.list_collection_names() or db[name].index_information().get(
        {contact_gates.COLLECTION: contact_gates.INDEX_NAME, contact_blocks.BLOCKS: contact_blocks.INDEX_NAME}[name],
        {}).get("unique") is True


def test_touch_refuses_a_gate_index_that_is_not_unique(isolated_app_database):
    """Mutant G11: an index of the gate's name that isn't unique (made by hand, say) is no gate: two first gates for
    one person would not conflict. Preparing can't fix it (the options differ), so touch refuses."""
    db = _seed(isolated_app_database)
    db.contact_gates.create_index([("barn_id", 1), ("user_id", 1)], name=contact_gates.INDEX_NAME)
    with pytest.raises(contact_gates.GateUnavailable):
        _run(db, lambda c, m: _in_txn(c, lambda s: contact_gates.touch(m, BARN, ["groom_g"], session=s)),
             prepared=False)
    assert db.contact_gates.count_documents({}) == 0


def test_the_first_block_on_a_fresh_store_commits_first_time(isolated_app_database):
    """Review 1: the writers' own transaction prepares the store before it starts."""
    db = _seed(isolated_app_database)
    attempts = []

    async def work(s, m):
        attempts.append(1)
        return await contact_blocks.block(m, barn_id=BARN, blocker_user_id="owner_o", blocked_user_id="groom_g",
                                          session=s)
    row = _run(db, lambda c, m: contact_blocks.in_transaction(m, lambda s: work(s, m)), prepared=False)
    assert attempts == [1] and db.contact_blocks.find_one({}, {"_id": 0})["id"] == row["id"]
    assert _gates(db) == {(BARN, "groom_g"): 1, (BARN, "owner_o"): 1}


def _commit_fails(monkeypatch, error, times=1, after_the_server=False):
    """Make the server's commitTransaction fail ``times`` times with ``error``, under pymongo's own session state
    handling (review 2: a failed commit leaves the session COMMITTED, not in a transaction). With
    ``after_the_server`` the commit reaches the server first and the error comes back after it, as a timeout does, so
    no transaction is left open to hold its locks."""
    from pymongo.client_session import ClientSession
    real, commits = ClientSession._finish_transaction_with_retry, []

    def finish(self, command_name):
        if command_name == "commitTransaction":
            commits.append(1)
            if len(commits) <= times:
                if after_the_server:
                    real(self, command_name)
                raise error
        return real(self, command_name)
    monkeypatch.setattr(ClientSession, "_finish_transaction_with_retry", finish)
    return commits


def _counted_block(db):
    attempts = []

    async def work(s, m):
        attempts.append(1)
        return await contact_blocks.block(m, barn_id=BARN, blocker_user_id="owner_o", blocked_user_id="groom_g",
                                          session=s)
    return attempts, lambda c, m: contact_blocks.in_transaction(m, lambda s: work(s, m))


def test_a_transient_error_at_commit_retries_the_whole_transaction(isolated_app_database, monkeypatch):
    """Review 1: Motor 3.3.1's with_transaction commits inside its context manager, so a transient error at commit
    escapes it. The writers' transaction retries it whole."""
    db = _seed(isolated_app_database)
    commits = _commit_fails(monkeypatch, OperationFailure("synthetic write conflict at commit", 112,
                                                          {"errorLabels": ["TransientTransactionError"]}))
    attempts, call = _counted_block(db)
    _run(db, call)
    assert len(attempts) == 2 and len(commits) == 2
    assert db.contact_blocks.count_documents({}) == 1


def test_an_unknown_commit_result_retries_only_the_commit(isolated_app_database, monkeypatch):
    db = _seed(isolated_app_database)
    commits = _commit_fails(monkeypatch, OperationFailure("synthetic shutdown at commit", 91, {}))
    attempts, call = _counted_block(db)
    _run(db, call)
    assert len(attempts) == 1 and len(commits) == 2
    assert db.contact_blocks.count_documents({}) == 1


def test_a_commit_that_ran_out_of_time_is_not_retried(isolated_app_database, monkeypatch):
    """Review 2: pymongo stops retrying a commit that hit MaxTimeMSExpired, though it carries the unknown-result
    label. The time limit is cut here so a missing rule fails rather than spins."""
    db = _seed(isolated_app_database)
    monkeypatch.setattr(contact_blocks, "_RETRY_SECONDS", 1)
    commits = _commit_fails(monkeypatch, OperationFailure("synthetic max time at commit", 50, {}), times=10 ** 9,
                            after_the_server=True)
    attempts, call = _counted_block(db)
    with pytest.raises(OperationFailure) as raised:
        _run(db, call)
    assert raised.value.code == 50
    assert len(attempts) == 1 and len(commits) == 1


def test_there_is_one_gate_per_barn_and_person(isolated_app_database):
    db = _seed(isolated_app_database)
    _run(db, lambda c, m: _in_txn(c, lambda s: contact_gates.touch(m, BARN, ["groom_g"], session=s)))
    _run(db, lambda c, m: _in_txn(c, lambda s: contact_gates.touch(m, OTHER_BARN, ["groom_g"], session=s)))
    assert _gates(db) == {(BARN, "groom_g"): 1, (OTHER_BARN, "groom_g"): 1}
    index = db.contact_gates.index_information()[contact_gates.INDEX_NAME]
    assert index["key"] == [("barn_id", 1), ("user_id", 1)] and index["unique"] is True
    with pytest.raises(DuplicateKeyError):
        db.contact_gates.insert_one({"barn_id": BARN, "user_id": "groom_g", "revision": 9})


def test_a_gate_held_by_one_open_transaction_refuses_another(isolated_app_database):
    """The ordering the decision rests on: the second writer of a gate gets a transient write conflict."""
    db = _seed(isolated_app_database)

    async def race(client, m):
        async with await client.start_session() as first, await client.start_session() as second:
            first.start_transaction()
            await contact_gates.touch(m, BARN, ["groom_g", "owner_o"], session=first)
            second.start_transaction()
            with pytest.raises(OperationFailure) as conflict:
                await contact_gates.touch(m, BARN, ["owner_o"], session=second)
            assert conflict.value.has_error_label("TransientTransactionError")
            await second.abort_transaction()
            await first.commit_transaction()
    _run(db, race)
    assert _gates(db) == {(BARN, "groom_g"): 1, (BARN, "owner_o"): 1}


# ---------------- The block and unblock writers ----------------

def test_a_block_writes_its_row_and_both_gates_in_one_transaction(isolated_app_database):
    db = _seed(isolated_app_database)
    seen = _Seen()

    async def work(client, m):
        async def block(s):
            row = await contact_blocks.block(m, barn_id=BARN, blocker_user_id="owner_o", blocked_user_id="groom_g",
                                             session=s)
            return row, s.session_id
        return await _in_txn(client, block)
    row, lsid = _run(db, work, seen)
    assert (row["barn_id"], row["blocker_user_id"], row["blocked_user_id"]) == (BARN, "owner_o", "groom_g")
    stored = list(db.contact_blocks.find({}, {"_id": 0}))
    assert len(stored) == 1 and set(stored[0]) == {"id", "barn_id", "blocker_user_id", "blocked_user_id", "created_at"}
    assert stored[0]["id"] == row["id"]
    assert _gates(db) == {(BARN, "groom_g"): 1, (BARN, "owner_o"): 1}
    writes = [c for name, c in seen.commands if name in ("update", "insert", "delete")]
    assert {c[next(iter(c))] for c in writes} == {"contact_blocks", "contact_gates"}
    assert all(c["lsid"] == lsid and c.get("txnNumber") is not None for c in writes)


def test_a_block_whose_transaction_fails_leaves_neither_row_nor_gate(isolated_app_database):
    db = _seed(isolated_app_database)

    async def work(client, m):
        async def block_then_fail(s):
            await contact_blocks.block(m, barn_id=BARN, blocker_user_id="owner_o", blocked_user_id="groom_g",
                                       session=s)
            raise RuntimeError("synthetic failure after the block")
        with pytest.raises(RuntimeError):
            await _in_txn(client, block_then_fail)
    _run(db, work)
    assert db.contact_blocks.count_documents({}) == 0 and db.contact_gates.count_documents({}) == 0


def test_an_unblock_removes_the_row_and_touches_both_gates(isolated_app_database):
    db = _seed(isolated_app_database)
    _block(db, "owner_o", "groom_g")
    row = db.contact_blocks.find_one({}, {"_id": 0})

    def unblock():
        return _run(db, lambda c, m: _in_txn(c, lambda s: contact_blocks.unblock(
            m, barn_id=BARN, blocker_user_id="owner_o", block_id=row["id"], session=s)))
    assert unblock() is True
    assert db.contact_blocks.count_documents({}) == 0
    assert _gates(db) == {(BARN, "groom_g"): 2, (BARN, "owner_o"): 2}
    assert unblock() is False                                              # already gone: nothing to remove


def test_only_the_blocker_can_remove_their_block(isolated_app_database):
    db = _seed(isolated_app_database)
    _block(db, "owner_o", "groom_g")
    row = db.contact_blocks.find_one({}, {"_id": 0})
    for who, barn in [("groom_g", BARN), ("manager_m", BARN), ("owner_o", OTHER_BARN)]:
        assert _run(db, lambda c, m: _in_txn(c, lambda s: contact_blocks.unblock(
            m, barn_id=barn, blocker_user_id=who, block_id=row["id"], session=s))) is False
    assert db.contact_blocks.count_documents({}) == 1


def test_blocking_twice_keeps_one_row_and_the_index_holds_it(isolated_app_database):
    db = _seed(isolated_app_database)
    first, second = _block(db, "owner_o", "groom_g"), _block(db, "owner_o", "groom_g")
    assert first == second and db.contact_blocks.count_documents({}) == 1
    index = db.contact_blocks.index_information()[contact_blocks.INDEX_NAME]
    assert index["key"] == [("barn_id", 1), ("blocker_user_id", 1), ("blocked_user_id", 1)] and index["unique"] is True
    with pytest.raises(DuplicateKeyError):
        db.contact_blocks.insert_one({"id": "cb_dup", "barn_id": BARN, "blocker_user_id": "owner_o",
                                      "blocked_user_id": "groom_g", "created_at": "2026-12-07T00:00:00+00:00"})


def test_the_internal_writer_goes_through_the_gate_too(isolated_app_database):
    db = _seed(isolated_app_database)
    _block(db, "owner_o", "groom_g")
    assert _gates(db) == {(BARN, "groom_g"): 1, (BARN, "owner_o"): 1}


def test_the_writers_refuse_outside_a_transaction(isolated_app_database):
    db = _seed(isolated_app_database)

    async def outside(client, m):
        with pytest.raises(contact_gates.GateUnavailable):
            await contact_blocks.block(m, barn_id=BARN, blocker_user_id="owner_o", blocked_user_id="groom_g",
                                       session=None)
        with pytest.raises(contact_gates.GateUnavailable):
            await contact_blocks.unblock(m, barn_id=BARN, blocker_user_id="owner_o", block_id="cb_x", session=None)
    _run(db, outside)
    assert db.contact_blocks.count_documents({}) == 0 and db.contact_gates.count_documents({}) == 0


@pytest.mark.parametrize("blocker,blocked", [("owner_o", "owner_o"), ("owner_o", " groom_g"), (" owner_o", "groom_g"),
                                             ("owner_o", "")],
                         ids=["self", "padded-blocked", "padded-blocker", "empty"])
def test_a_block_names_someone_else_by_an_id_it_can_read(isolated_app_database, blocker, blocked):
    db = _seed(isolated_app_database)
    with pytest.raises(HTTPException) as refused:
        _block(db, blocker, blocked)
    assert refused.value.status_code == 422
    assert db.contact_blocks.count_documents({}) == 0 and db.contact_gates.count_documents({}) == 0


# ---------------- The check inside the send's transaction ----------------

def test_the_check_reads_inside_the_senders_transaction(isolated_app_database, switched_on):
    """A block row written earlier in the same transaction is seen by the check given that session, and by no other."""
    db = _seed(isolated_app_database)

    async def work(client, m):
        async def inside(s):
            await m.contact_blocks.insert_one({"id": "cb_t", "barn_id": BARN, "blocker_user_id": "owner_o",
                                               "blocked_user_id": "groom_g", "created_at": "2026-12-07T00:00:00Z"},
                                              session=s)
            within = await contact_blocks.contact_allowed(m, barn_id=BARN, sender_id="groom_g", recipient_id="owner_o",
                                                          session=s)
            outside = await contact_blocks.contact_allowed(m, barn_id=BARN, sender_id="groom_g",
                                                           recipient_id="owner_o")
            raise _Answer((within, outside))
        with pytest.raises(_Answer) as answer:
            await _in_txn(client, inside)
        return answer.value.args[0]
    assert _run(db, work) == (False, True)


class _Answer(Exception):
    pass


@pytest.mark.parametrize("ground", ["manager", "enrollment"])
def test_the_check_reads_one_snapshot_through_the_shared_helpers(isolated_app_database, switched_on, ground):
    """A ground committed after the transaction's snapshot isn't seen inside it: the role (facility_maintenance) and
    an enrollment (training) are both read through the send's session."""
    db = _seed(isolated_app_database)
    _block(db, "owner_o", "trainer_x")
    from training_fixtures import with_request_id

    def gain():
        if ground == "manager":
            db.users.update_one({"id": "trainer_x"}, {"$set": {"role": "barn_manager"}})
        else:
            db.training_enrollments.insert_one(with_request_id({
                "id": "ten-s", "barn_id": BARN, "horse_id": "h1", "program_id": "prog-t",
                "trainer_user_id": "trainer_x", "state": "accepted", "live_key": "live",
                "effective_from": "2026-01-01", "effective_to": None, "version": 1}))

    async def work(client, m):
        async def inside(s):
            await contact_gates.touch(m, BARN, ["owner_o", "trainer_x"], session=s)     # the snapshot is set here
            await asyncio.to_thread(gain)                                               # committed outside it
            within = await contact_blocks.contact_allowed(m, barn_id=BARN, sender_id="trainer_x",
                                                          recipient_id="owner_o", session=s)
            outside = await contact_blocks.contact_allowed(m, barn_id=BARN, sender_id="trainer_x",
                                                           recipient_id="owner_o")
            return within, outside
        return await _in_txn(client, inside)
    assert _run(db, work) == (False, True)


def test_a_session_outside_a_transaction_is_refused(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)

    async def outside(client, m):
        async with await client.start_session() as plain:
            with pytest.raises(contact_gates.GateUnavailable):
                await contact_blocks.contact_allowed(m, barn_id=BARN, sender_id="groom_g", recipient_id="owner_o",
                                                     session=plain)
            with pytest.raises(contact_gates.GateUnavailable):
                await contact_blocks.refuse_if_blocked(m, barn_id=BARN, sender_id="groom_g", recipient_ids=["owner_o"],
                                                       session=plain)
    _run(db, outside)


def test_with_the_switch_off_a_session_changes_nothing(switched_off):
    no = _NoReads()
    run = asyncio.run
    session = object()
    assert run(contact_blocks.contact_allowed(no, barn_id=BARN, sender_id="a", recipient_id="b", session=session))
    assert run(contact_blocks.blocked_among(no, barn_id=BARN, sender_id="a", recipient_ids=["b"],
                                            session=session)) == []


def test_the_transaction_view_only_reads(isolated_app_database):
    db = _seed(isolated_app_database)

    async def work(client, m):
        async def inside(s):
            view = contact_blocks.reads_in(m, s)
            assert (await view.users.find_one({"id": "owner_o"}, {"_id": 0, "id": 1})) == {"id": "owner_o"}
            assert (await view["users"].count_documents({"barn_id": BARN})) == 7
            for write in ("insert_one", "update_one", "update_many", "delete_one", "delete_many", "replace_one",
                          "find_one_and_update", "bulk_write", "create_index", "drop"):
                with pytest.raises(RuntimeError):
                    getattr(view.users, write)
        await _in_txn(client, inside)
    _run(db, work)


# ---------------- Both commit orders, with the real writers ----------------

def _send(m, client, sender, recipient, *, attempts, after_snapshot=None, before_commit=None):
    """The Cedar contract's send, as Providers will write it: gates, then the check, then the message, one transaction
    retried whole. Hooks run on the first attempt only."""
    async def work(s):
        attempts.append(len(attempts) + 1)
        await m.barns.find_one({"id": BARN}, session=s)                       # the transaction's snapshot starts here
        if after_snapshot and len(attempts) == 1:
            await after_snapshot()
        await contact_gates.touch(m, BARN, [sender, recipient], session=s)
        if not await contact_blocks.contact_allowed(m, barn_id=BARN, sender_id=sender, recipient_id=recipient,
                                                    session=s):
            return "refused"
        await m.messages.insert_one({"id": f"msg-{len(attempts)}", "barn_id": BARN, "from_user_id": sender,
                                     "to_user_id": recipient, "body": "Synthetic"}, session=s)
        if before_commit and len(attempts) == 1:
            await before_commit()
        return "sent"

    async def run():
        async with await client.start_session() as s:
            return await s.with_transaction(work, read_concern=ReadConcern("snapshot"),
                                            write_concern=WriteConcern("majority"))
    return run()


def _blocking(m, blocker, blocked, attempts):
    async def work(s):
        attempts.append(len(attempts) + 1)
        return await contact_blocks.block(m, barn_id=BARN, blocker_user_id=blocker, blocked_user_id=blocked, session=s)
    return contact_blocks.in_transaction(m, work)


def test_a_block_committed_after_the_send_began_refuses_the_send(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    sends, blocks = [], []

    async def race(client, m):
        async def block_now():
            await _blocking(m, "owner_o", "groom_g", blocks)                    # commits inside the send's window
        return await _send(m, client, "groom_g", "owner_o", attempts=sends, after_snapshot=block_now)
    assert _run(db, race) == "refused"
    assert len(sends) == 2 and len(blocks) == 1                              # the send's gate write conflicted once
    assert db.messages.count_documents({}) == 0
    assert db.contact_blocks.count_documents({}) == 1


def test_a_send_committed_first_is_kept_and_the_block_waits_on_the_gate(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    sends, blocks = [], []

    async def race(client, m):
        go = asyncio.Event()
        blocker = None

        async def hold_until_the_block_has_waited():
            nonlocal blocker
            blocker = asyncio.ensure_future(_blocking(m, "owner_o", "groom_g", blocks))

            async def met_the_held_gate():                                  # its first attempt conflicted
                while len(blocks) < 2:
                    await asyncio.sleep(0)
            await asyncio.wait_for(met_the_held_gate(), timeout=60)         # a bound, never a hang (review 1)
            go.set()
            await go.wait()
        sent = await _send(m, client, "groom_g", "owner_o", attempts=sends,
                           before_commit=hold_until_the_block_has_waited)
        await blocker
        return sent
    assert _run(db, race) == "sent"
    assert len(sends) == 1 and len(blocks) >= 2
    assert db.messages.count_documents({"from_user_id": "groom_g"}) == 1       # the earlier item stays
    assert db.contact_blocks.count_documents({}) == 1
    assert _allowed(db, "groom_g", "owner_o") is False                         # and new contact is refused


def test_an_unblock_committed_after_the_send_began_lets_its_retry_through(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    _block(db, "owner_o", "groom_g")
    row = db.contact_blocks.find_one({}, {"_id": 0})
    sends = []

    async def race(client, m):
        async def unblock_now():
            await contact_blocks.in_transaction(m, lambda s: contact_blocks.unblock(
                m, barn_id=BARN, blocker_user_id="owner_o", block_id=row["id"], session=s))
        return await _send(m, client, "groom_g", "owner_o", attempts=sends, after_snapshot=unblock_now)
    assert _run(db, race) == "sent"
    assert len(sends) == 2 and db.messages.count_documents({}) == 1


def test_a_block_committed_before_the_send_began_refuses_it(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    _block(db, "owner_o", "groom_g")
    sends = []
    assert _run(db, lambda c, m: _send(m, c, "groom_g", "owner_o", attempts=sends)) == "refused"
    assert sends == [1] and db.messages.count_documents({}) == 0


def test_an_unblockable_sender_is_not_refused_by_a_block_inside_the_transaction(isolated_app_database, switched_on):
    db = _seed(isolated_app_database)
    _block(db, "owner_o", "manager_m")
    sends = []
    assert _run(db, lambda c, m: _send(m, c, "manager_m", "owner_o", attempts=sends)) == "sent"


# ---------------- Participant replies join the gate ----------------

def _reply_world(client, isolated_app_database):
    from test_participant_inbox_reads import headers, seed
    db = seed(isolated_app_database)
    view = client.get("/api/messages/conversations/incoming-owner", headers=headers("owner", "horse_owner"))
    assert view.status_code == 200, view.text
    body = {"request_id": "reply-r8-pr2-0001", "parent_message_id": "incoming-owner",
            "expected_context_version": view.json()["context_version"], "body": "Synthetic reply", "attachment_ids": []}
    return db, body, headers("owner", "horse_owner")


REPLIES = "/api/messages/conversations/incoming-owner/replies"


def _version(client, actor):
    view = client.get("/api/messages/conversations/incoming-owner", headers=actor)
    assert view.status_code == 200, view.text
    return view.json()["context_version"]


INBOX_BARN = "participant_inbox_audit"


def test_a_reply_touches_both_gates_with_the_switch_on_and_none_with_it_off(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", contact_blocks.GATE)
    db, body, owner = _reply_world(client, isolated_app_database)
    assert client.post(REPLIES, headers=owner, json=body).status_code == 201
    assert _gates(db) == {(INBOX_BARN, "owner"): 1, (INBOX_BARN, "trainer"): 1}
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    db.contact_gates.delete_many({})
    again = client.post(REPLIES, headers=owner, json={**body, "request_id": "reply-r8-pr2-0002",
                                                      "expected_context_version": _version(client, owner)})
    assert again.status_code == 201, again.text
    assert db.contact_gates.count_documents({}) == 0


def test_a_reply_reads_the_block_inside_its_own_transaction(client, isolated_app_database, switched_on, monkeypatch):
    """CodeRabbit on #1905: the reply's block check reads in the reply's own transaction, the one its gate writes are
    in, so a reply that stopped passing its session on would fail here."""
    db, body, owner = _reply_world(client, isolated_app_database)
    seen, real = [], contact_blocks.refuse_if_blocked

    async def watched(*args, session=None, **kwargs):
        seen.append(session is not None and session.in_transaction)
        return await real(*args, session=session, **kwargs)
    monkeypatch.setattr(contact_blocks, "refuse_if_blocked", watched)
    assert client.post(REPLIES, headers=owner, json=body).status_code == 201
    assert seen and all(seen)


def test_a_send_path_gates_everyone_it_reaches_by_their_stored_ids(isolated_app_database, switched_on, monkeypatch):
    """gate_send matches people the way the check does (trimmed), skips what is no id, and writes nothing while the
    switch is off or for a barn id that can't be a block's barn (review 1: never a 500 there)."""
    db = _seed(isolated_app_database)

    def gate(barn, people):
        _run(db, lambda c, m: _in_txn(c, lambda s: contact_blocks.gate_send(
            m, barn_id=barn, user_ids=people, session=s)))
    gate(BARN, ["owner_o", " groom_g ", None, ["x"], "y" * 101, ""])
    assert _gates(db) == {(BARN, "groom_g"): 1, (BARN, "owner_o"): 1}
    gate(BARN + " ", ["owner_o"])
    gate("b" * 101, ["owner_o"])
    gate(BARN, [None, ""])
    assert _gates(db) == {(BARN, "groom_g"): 1, (BARN, "owner_o"): 1}
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    gate(BARN, ["owner_o"])
    assert _gates(db) == {(BARN, "groom_g"): 1, (BARN, "owner_o"): 1}


def test_a_reply_answers_unavailable_when_the_store_cannot_be_prepared(client, isolated_app_database, switched_on,
                                                                       monkeypatch):
    db, body, owner = _reply_world(client, isolated_app_database)

    async def unavailable(m):
        raise contact_gates.GateUnavailable("synthetic: no index")
    monkeypatch.setattr(contact_gates, "ensure_indexes", unavailable)
    sent = client.post(REPLIES, headers=owner, json=body)
    assert sent.status_code == 503, sent.text
    assert sent.json()["detail"]["code"] == "CONTACT_UNAVAILABLE"
    assert db.messages.count_documents({"from_user_id": "owner"}) == 0
    assert db.message_send_commands.count_documents({}) == 0


def test_a_completed_reply_still_replays_when_the_store_cannot_be_prepared(client, isolated_app_database,
                                                                           switched_on, monkeypatch):
    """Review 2: a lost acknowledgement must not be answered "nothing was sent"."""
    db, body, owner = _reply_world(client, isolated_app_database)
    assert client.post(REPLIES, headers=owner, json=body).status_code == 201
    db.drop_collection(contact_gates.COLLECTION)

    async def unavailable(m):
        raise contact_gates.GateUnavailable("synthetic: no index")
    monkeypatch.setattr(contact_gates, "ensure_indexes", unavailable)
    replay = client.post(REPLIES, headers=owner, json=body)
    assert replay.status_code == 201, replay.text
    assert replay.json()["replayed"] is True
    fresh = client.post(REPLIES, headers=owner, json={**body, "request_id": "reply-r8-pr2-0009",
                                                      "expected_context_version": _version(client, owner)})
    assert fresh.status_code == 503 and fresh.json()["detail"]["code"] == "CONTACT_UNAVAILABLE"
    assert db.messages.count_documents({"from_user_id": "owner"}) == 1


def test_a_reply_after_the_gate_collection_was_dropped_makes_it_again(client, isolated_app_database, switched_on):
    db, body, owner = _reply_world(client, isolated_app_database)
    assert client.post(REPLIES, headers=owner, json=body).status_code == 201
    db.drop_collection(contact_gates.COLLECTION)
    again = client.post(REPLIES, headers=owner, json={**body, "request_id": "reply-r8-pr2-0010",
                                                      "expected_context_version": _version(client, owner)})
    assert again.status_code == 201, again.text
    assert db.contact_gates.index_information()[contact_gates.INDEX_NAME]["unique"] is True


def test_a_block_committed_after_a_reply_began_refuses_the_reply(client, isolated_app_database, switched_on,
                                                                 monkeypatch):
    db, body, owner = _reply_world(client, isolated_app_database)
    real, calls = contact_gates.touch, []

    async def touch(m, barn_id, user_ids, *, session):
        calls.append(sorted(user_ids))
        if len(calls) == 1:                                            # the reply has its snapshot; the block commits
            await contact_blocks.record_block(m, barn_id=INBOX_BARN, blocker_user_id="trainer", blocked_user_id="owner")
        return await real(m, barn_id, user_ids, session=session)
    monkeypatch.setattr(contact_gates, "touch", touch)
    sent = client.post(REPLIES, headers=owner, json=body)
    assert sent.status_code == 422, sent.text
    assert sent.json()["detail"]["code"] == "NO_ELIGIBLE_RECIPIENT"
    reply_touches = [c for c in calls if c == ["owner", "trainer"]]
    assert len(reply_touches) >= 3                     # the reply's twice (a conflict, then the retry), and the block's
    assert db.messages.count_documents({"from_user_id": "owner"}) == 0
    assert db.message_send_commands.count_documents({}) == 0


def test_a_reply_committed_first_is_kept_and_a_block_meanwhile_meets_the_held_gate(client, isolated_app_database,
                                                                                   switched_on, monkeypatch):
    db, body, owner = _reply_world(client, isolated_app_database)
    real, outcome = contact_blocks.refuse_if_blocked, []

    async def check_then_try_a_block(m, **kwargs):
        await real(m, **kwargs)
        if not outcome:                                                # the reply holds both gates, uncommitted
            async with await m.client.start_session() as other:
                other.start_transaction()
                try:
                    await contact_blocks.block(m, barn_id=INBOX_BARN, blocker_user_id="trainer",
                                               blocked_user_id="owner", session=other)
                    outcome.append("block went through")
                except OperationFailure as conflict:
                    outcome.append(conflict.has_error_label("TransientTransactionError"))
                finally:
                    await other.abort_transaction()
    monkeypatch.setattr(contact_blocks, "refuse_if_blocked", check_then_try_a_block)
    sent = client.post(REPLIES, headers=owner, json=body)
    assert sent.status_code == 201, sent.text
    assert outcome == [True]
    monkeypatch.setattr(contact_blocks, "refuse_if_blocked", real)
    _block(db, "trainer", "owner", barn=INBOX_BARN)                    # the block waited; now it commits
    assert db.messages.count_documents({"from_user_id": "owner"}) == 1
    replay = client.post(REPLIES, headers=owner, json=body)
    assert replay.status_code == 201 and replay.json()["replayed"] is True
    fresh = client.post(REPLIES, headers=owner, json={**body, "request_id": "reply-r8-pr2-0003",
                                                      "expected_context_version": _version(client, owner)})
    assert fresh.status_code == 422, fresh.text                        # new contact is refused
    assert fresh.json()["detail"]["code"] == "NO_ELIGIBLE_RECIPIENT"


# ---------------- The routes: list, block from a message you received, unblock ----------------

def _inbox(isolated_app_database):
    from test_participant_inbox_reads import headers, membership, row, seed
    db = seed(isolated_app_database)
    db.users.insert_one({"id": "manager", "barn_id": INBOX_BARN, "role": "barn_manager", "full_name": "Manager",
                         "email": "manager@example.invalid", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    membership(db, "manager", "barn_manager")
    db.messages.insert_many([row("from-manager", "owner", from_user_id="manager"),
                             row("outgoing-owner", "trainer", from_user_id="owner")])
    return db, headers


def test_with_the_switch_off_the_block_routes_are_not_found(client, isolated_app_database, switched_off):
    db, headers = _inbox(isolated_app_database)
    owner = headers("owner", "horse_owner")
    assert client.get("/api/contact-blocks", headers=owner).status_code == 404
    assert client.post("/api/contact-blocks", headers=owner,
                       json={"conversation_id": "incoming-owner", "message_id": "incoming-owner"}).status_code == 404
    assert client.delete("/api/contact-blocks/cb_x", headers=owner).status_code == 404
    assert db.contact_blocks.count_documents({}) == 0 and db.contact_gates.count_documents({}) == 0


def test_with_the_switch_off_even_an_anonymous_or_malformed_request_finds_no_route(client, isolated_app_database,
                                                                                   switched_off):
    """Review 1: the switch is read before sign-in and before the body, so nothing tells the routes exist."""
    db, headers = _inbox(isolated_app_database)
    owner = headers("owner", "horse_owner")
    assert client.get("/api/contact-blocks").status_code == 404
    assert client.delete("/api/contact-blocks/cb_x").status_code == 404
    assert client.post("/api/contact-blocks", json={"conversation_id": "x", "message_id": "x"}).status_code == 404
    assert client.post("/api/contact-blocks", headers=owner, json={}).status_code == 404
    assert client.post("/api/contact-blocks", headers=owner,
                       json={"conversation_id": "c" * 300, "message_id": "m"}).status_code == 404
    assert client.post("/api/contact-blocks", headers={**owner, "Content-Type": "application/json"},
                       content=b"{not json").status_code == 404
    assert contact_gates.COLLECTION not in db.list_collection_names()
    for method, path in [("PUT", "/api/contact-blocks"), ("PATCH", "/api/contact-blocks"),
                         ("DELETE", "/api/contact-blocks"), ("GET", "/api/contact-blocks/cb_x"),
                         ("PATCH", "/api/contact-blocks/cb_x"), ("GET", "/api/contact-blocks/"),
                         ("POST", "/api/contact-blocks/"), ("TRACE", "/api/contact-blocks"),
                         ("FOO", "/api/contact-blocks/cb_x"), ("PROPFIND", "/api/contact-blocks")]:
        for who in ({}, owner):
            answer = client.request(method, path, headers=who, follow_redirects=False)
            assert answer.status_code == 404, (method, path, answer.status_code, answer.headers.get("allow"))


def test_with_the_switch_on_an_unknown_method_is_not_found_and_nothing_beyond_the_prefix_is_claimed(
        client, isolated_app_database, switched_on):
    """Review 3: any method a route doesn't take answers 404, never a 405 naming the methods. The catch-all claims
    only /contact-blocks and what lies under it."""
    db, headers = _inbox(isolated_app_database)
    owner = headers("owner", "horse_owner")
    for method in ("PUT", "TRACE", "FOO"):
        answer = client.request(method, "/api/contact-blocks", headers=owner)
        assert answer.status_code == 404 and "allow" not in answer.headers, method
    assert client.get("/api/contact-blocks-x").status_code == 404                   # anonymous: no 401 from the gate
    assert client.get("/api/contact-blocksfoo").status_code == 404


@pytest.mark.parametrize("on", [True, False])
def test_the_router_puts_its_routes_in_the_schema_only_when_the_switch_is_on_at_boot(monkeypatch, on):
    """The router's own flags (review 4 checked the app's schema both ways by hand)."""
    from core import contact_block_routes
    if on:
        monkeypatch.setenv("COMMS_FEATURES", contact_blocks.GATE)
    else:
        monkeypatch.delenv("COMMS_FEATURES", raising=False)
    router = contact_block_routes.build_router(db=None, get_current_user=lambda: None)
    shown = {(r.path, tuple(sorted(r.methods))) for r in router.routes if r.include_in_schema}
    expected = {("/contact-blocks", ("GET",)), ("/contact-blocks", ("POST",)),
                ("/contact-blocks/{block_id}", ("DELETE",))}
    assert shown == (expected if on else set())


def test_an_adult_blocks_the_author_of_a_message_they_received(client, isolated_app_database, switched_on):
    db, headers = _inbox(isolated_app_database)
    made = client.post("/api/contact-blocks", headers=headers("owner", "horse_owner"),
                       json={"conversation_id": "incoming-owner", "message_id": "incoming-owner"})
    assert made.status_code == 200, made.text
    block = made.json()["block"]
    assert set(block) == {"id", "name", "blocked_at", "in_effect"}
    assert block["name"] == "Trainer" and block["in_effect"] is True
    assert made.headers["cache-control"] == "no-store, private"
    row = db.contact_blocks.find_one({}, {"_id": 0})
    assert (row["id"], row["barn_id"], row["blocker_user_id"], row["blocked_user_id"]) == (
        block["id"], INBOX_BARN, "owner", "trainer")
    assert _gates(db) == {(INBOX_BARN, "owner"): 1, (INBOX_BARN, "trainer"): 1}
    again = client.post("/api/contact-blocks", headers=headers("owner", "horse_owner"),
                        json={"conversation_id": "incoming-owner", "message_id": "incoming-owner"})
    assert again.status_code == 200 and again.json()["block"]["id"] == block["id"]
    assert db.contact_blocks.count_documents({}) == 1


@pytest.mark.parametrize("conversation,message,status", [
    ("incoming-rider", "incoming-rider", 404),      # someone else's conversation
    ("missing", "missing", 404),
    ("incoming-owner", "from-manager", 404),        # a message outside this conversation
    ("outgoing-owner", "outgoing-owner", 422),      # their own message
], ids=["not-theirs", "unknown", "other-conversation", "own-message"])
def test_a_block_names_only_someone_who_wrote_to_you(client, isolated_app_database, switched_on, conversation, message,
                                                     status):
    db, headers = _inbox(isolated_app_database)
    made = client.post("/api/contact-blocks", headers=headers("owner", "horse_owner"),
                       json={"conversation_id": conversation, "message_id": message})
    assert made.status_code == status, made.text
    if status == 422:
        assert made.json()["detail"] == "You can't block yourself."
    assert "trainer" not in made.text.lower() and "rider" not in made.text.lower()
    assert db.contact_blocks.count_documents({}) == 0 and db.contact_gates.count_documents({}) == 0


def test_barn_management_cannot_be_blocked_and_the_answer_says_why(client, isolated_app_database, switched_on):
    db, headers = _inbox(isolated_app_database)
    made = client.post("/api/contact-blocks", headers=headers("owner", "horse_owner"),
                       json={"conversation_id": "from-manager", "message_id": "from-manager"})
    assert made.status_code == 409, made.text
    detail = made.json()["detail"]
    assert detail["code"] == "CONTACT_BLOCK_NOT_ALLOWED"
    assert "barn owners and managers" in detail["message"].lower()
    assert db.contact_blocks.count_documents({}) == 0 and db.contact_gates.count_documents({}) == 0


@pytest.mark.parametrize("age", [{"minor_status": "unknown", "birthdate": "1990-01-01"}, {"minor_status": False},
                                 {"minor_status": 0}],
                         ids=["unknown-status", "false-status", "zero-status"])
def test_an_account_the_inbox_reads_but_not_as_an_adult_cannot_block(client, isolated_app_database, switched_on, age):
    """Review 2: the inbox's context lets these through, so the route holds the account to billing's adult rule."""
    db, headers = _inbox(isolated_app_database)
    db.users.update_one({"id": "owner"}, {"$set": age})
    made = client.post("/api/contact-blocks", headers=headers("owner", "horse_owner"),
                       json={"conversation_id": "incoming-owner", "message_id": "incoming-owner"})
    assert made.status_code == 403, made.text
    assert made.json()["detail"] == "Blocking is available to adult accounts."     # the route's own check
    assert db.contact_blocks.count_documents({}) == 0


@pytest.mark.parametrize("who", ["teen", "ageless-rider", "adult-but-minor-birthdate"])
def test_only_an_adult_can_block(client, isolated_app_database, switched_on, who):
    """The inbox's own context (participant_inbox.current_context) turns away a minor or a rider with no age on file,
    as it does for reading."""
    db, headers = _inbox(isolated_app_database)
    from test_participant_inbox_reads import row
    if who == "teen":
        db.messages.insert_one(row("incoming-teen", "teen"))
        actor = headers("teen", "rider")
    elif who == "adult-but-minor-birthdate":
        db.users.update_one({"id": "owner"}, {"$set": {"minor_status": "adult", "birthdate": "2015-01-01"}})
        actor = headers("owner", "horse_owner")
    else:
        db.users.update_one({"id": "rider"}, {"$unset": {"minor_status": "", "birthdate": ""}})
        actor = headers("rider", "rider")
    target = {"teen": "incoming-teen", "adult-but-minor-birthdate": "incoming-owner"}.get(who, "incoming-rider")
    made = client.post("/api/contact-blocks", headers=actor, json={"conversation_id": target, "message_id": target})
    assert made.status_code == 403, made.text
    assert made.json()["detail"] == "This conversation is unavailable."      # the inbox's own minor gate
    assert db.contact_blocks.count_documents({}) == 0 and db.contact_gates.count_documents({}) == 0


def test_the_list_shows_your_own_blocks_here_with_whether_each_applies(client, isolated_app_database, switched_on):
    db, headers = _inbox(isolated_app_database)
    owner = headers("owner", "horse_owner")
    # It names the barn it lists (the active one), in the inbox's own words for it, so the page can say which.
    assert client.get("/api/contact-blocks", headers=owner).json() == {"blocks": [], "complete": True,
                                                                       "barn": "Synthetic barn"}
    made = client.post("/api/contact-blocks", headers=owner,
                       json={"conversation_id": "incoming-owner", "message_id": "incoming-owner"}).json()["block"]
    db.contact_blocks.insert_one({"id": "cb_elsewhere", "barn_id": "other-barn", "blocker_user_id": "owner",
                                  "blocked_user_id": "peer", "created_at": "2026-12-07T00:00:00+00:00"})
    listed = client.get("/api/contact-blocks", headers=owner)
    assert listed.status_code == 200 and listed.headers["cache-control"] == "no-store, private"
    assert listed.json() == {"blocks": [made], "complete": True, "barn": "Synthetic barn"}
    # The blocked person learns nothing from their own list.
    assert client.get("/api/contact-blocks", headers=headers("rider", "rider")).json() == {"blocks": [], "complete": True,
                                                                                           "barn": "Synthetic barn"}
    # A ground gained since: the row stays, and the list says the block doesn't apply now.
    db.users.update_one({"id": "trainer"}, {"$set": {"role": "barn_manager"}})
    db.account_memberships.update_one({"user_id": "trainer"}, {"$set": {"role": "barn_manager"}})
    assert client.get("/api/contact-blocks", headers=owner).json()["blocks"][0]["in_effect"] is False


def test_the_list_says_when_it_shows_only_the_newest_blocks(client, isolated_app_database, switched_on, monkeypatch):
    """CodeRabbit on #1905: the list never stops short without saying so. It shows the newest 500, and ``complete``
    says whether that is all of them."""
    from core import contact_block_routes
    db, headers = _inbox(isolated_app_database)
    owner = headers("owner", "horse_owner")

    async def plain(db_, barn_id, user_id, row):
        return {"id": row["id"]}
    monkeypatch.setattr(contact_block_routes, "_view", plain)
    db.contact_blocks.insert_many([
        {"id": f"cb_{n:04d}", "barn_id": INBOX_BARN, "blocker_user_id": "owner", "blocked_user_id": f"p_{n:04d}",
         "created_at": f"2026-11-01T{n // 3600:02d}:{n // 60 % 60:02d}:{n % 60:02d}+00:00"} for n in range(500)])
    listed = client.get("/api/contact-blocks", headers=owner).json()
    assert listed["complete"] is True and len(listed["blocks"]) == 500
    db.contact_blocks.insert_one({"id": "cb_oldest", "barn_id": INBOX_BARN, "blocker_user_id": "owner",
                                  "blocked_user_id": "p_oldest", "created_at": "2026-10-01T00:00:00+00:00"})
    listed = client.get("/api/contact-blocks", headers=owner).json()
    assert listed["complete"] is False and len(listed["blocks"]) == 500
    assert listed["blocks"][0]["id"] == "cb_0499" and "cb_oldest" not in {b["id"] for b in listed["blocks"]}


def test_only_the_blocker_can_unblock(client, isolated_app_database, switched_on):
    db, headers = _inbox(isolated_app_database)
    owner = headers("owner", "horse_owner")
    made = client.post("/api/contact-blocks", headers=owner,
                       json={"conversation_id": "incoming-owner", "message_id": "incoming-owner"}).json()["block"]
    other = client.delete(f"/api/contact-blocks/{made['id']}", headers=headers("guardian", "parent"))
    assert other.status_code == 404 and db.contact_blocks.count_documents({}) == 1
    gone = client.delete(f"/api/contact-blocks/{made['id']}", headers=owner)
    assert gone.status_code == 200 and gone.json() == {"unblocked": True}
    assert db.contact_blocks.count_documents({}) == 0
    assert _gates(db) == {(INBOX_BARN, "owner"): 2, (INBOX_BARN, "trainer"): 2}
    assert client.delete(f"/api/contact-blocks/{made['id']}", headers=owner).status_code == 404


def test_a_store_failure_answers_without_claiming_a_change(client, isolated_app_database, switched_on, monkeypatch):
    db, headers = _inbox(isolated_app_database)

    async def unavailable(m, work):
        raise PyMongoError("synthetic store failure")
    monkeypatch.setattr(contact_blocks, "in_transaction", unavailable)
    made = client.post("/api/contact-blocks", headers=headers("owner", "horse_owner"),
                       json={"conversation_id": "incoming-owner", "message_id": "incoming-owner"})
    assert made.status_code == 503, made.text
    assert made.json()["detail"]["code"] == "CONTACT_BLOCK_UNCONFIRMED"
    assert db.contact_blocks.count_documents({}) == 0


def test_a_store_failure_after_the_block_commits_answers_unconfirmed(client, isolated_app_database, switched_on,
                                                                      monkeypatch):
    """CodeRabbit on #1905: the block committed, then reading it back for the answer failed. The answer is the same
    503, which says the change isn't confirmed (never that it was undone), and the block stays."""
    from core import contact_block_routes
    db, headers = _inbox(isolated_app_database)

    async def unreadable(*args, **kwargs):
        raise PyMongoError("synthetic store failure after the commit")
    monkeypatch.setattr(contact_block_routes, "_view", unreadable)
    made = client.post("/api/contact-blocks", headers=headers("owner", "horse_owner"),
                       json={"conversation_id": "incoming-owner", "message_id": "incoming-owner"})
    assert made.status_code == 503, made.text
    assert made.json()["detail"]["code"] == "CONTACT_BLOCK_UNCONFIRMED"
    assert db.contact_blocks.count_documents({}) == 1


# ---------------- The composer's picker ----------------

def _picker(client, isolated_app_database):
    db = _seed(isolated_app_database)
    for uid, role in [("groom_g", "groom"), ("owner_o", "horse_owner")]:
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "barn_id": BARN, "account_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.users.update_many({}, {"$set": {"minor_status": "adult"}})
    db.tasks.insert_one({"id": "task-r8", "barn_id": BARN, "linked_horse_ids": ["h1"], "assignee_user_id": "groom_g",
                         "status": "scheduled"})
    from test_ff28_r008_contact_blocks import _headers

    def offered():
        scope = client.get("/api/messages/recipients", params={"horse_id": "h1"}, headers=_headers("groom_g", "groom"))
        assert scope.status_code == 200, scope.text
        return [c["user_id"] for c in scope.json()["contacts"]]
    return db, offered


def test_the_composer_does_not_offer_someone_who_has_blocked_the_sender(client, isolated_app_database, switched_on,
                                                                        monkeypatch):
    db, offered = _picker(client, isolated_app_database)
    assert "owner_o" in offered()
    _block(db, "owner_o", "groom_g")
    assert "owner_o" not in offered()
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    assert "owner_o" in offered()                                           # switch off: as on main


# ---------------- The thread view: Block from a message you received ----------------

def _thread(client, headers, conversation="incoming-owner", who=("owner", "horse_owner")):
    answer = client.get("/api/messages/conversation", headers=headers(*who), params={"conversation_id": conversation})
    assert answer.status_code == 200, answer.text
    return answer.json()


def _marks(thread):
    return [m["author"].get("blocked") for m in thread["messages"]]


def test_with_the_switch_off_a_thread_offers_no_block_and_reads_no_blocks(client, isolated_app_database, switched_off):
    from core import contact_block_routes
    db, headers = _inbox(isolated_app_database)
    db.contact_blocks.insert_one({"id": "cb_1", "barn_id": INBOX_BARN, "blocker_user_id": "owner",
                                  "blocked_user_id": "trainer", "created_at": "2026-12-07T00:00:00+00:00"})
    thread = _thread(client, headers)
    assert "block" not in thread["capabilities"] and _marks(thread) == [None]
    shown = {"capabilities": {"reply": True}, "messages": [{"id": "m", "author": {"name": "Trainer", "is_self": False}}]}
    before = json.dumps(shown)
    asyncio.run(contact_block_routes.mark_thread(_NoReads(), {"id": "owner"}, {"barn_id": INBOX_BARN}, shown))
    assert json.dumps(shown) == before


def test_an_adult_is_offered_block_and_a_thread_says_whom_they_blocked(client, isolated_app_database, switched_on):
    db, headers = _inbox(isolated_app_database)
    thread = _thread(client, headers)
    assert thread["capabilities"].get("block") is True and _marks(thread) == [None]
    made = client.post("/api/contact-blocks", headers=headers("owner", "horse_owner"),
                       json={"conversation_id": "incoming-owner", "message_id": "incoming-owner"})
    assert made.status_code == 200, made.text
    assert _marks(_thread(client, headers)) == [True]
    # Only the author they blocked, and never their own message.
    assert _marks(_thread(client, headers, "from-manager")) == [None]
    assert _marks(_thread(client, headers, "outgoing-owner")) == [None]
    # The blocked person's own view of a thread says nothing of it.
    from test_participant_inbox_reads import row
    db.messages.insert_one(row("from-peer", "owner", from_user_id="peer"))
    made = client.post("/api/contact-blocks", headers=headers("owner", "horse_owner"),
                       json={"conversation_id": "from-peer", "message_id": "from-peer"})
    assert made.status_code == 200, made.text
    assert _marks(_thread(client, headers, "from-peer")) == [True]
    peer_view = _thread(client, headers, "from-peer", who=("peer", "horse_owner"))
    assert _marks(peer_view) == [None] and "blocked" not in json.dumps(peer_view)


def test_a_block_in_another_barn_marks_nothing_here(client, isolated_app_database, switched_on):
    db, headers = _inbox(isolated_app_database)
    db.contact_blocks.insert_one({"id": "cb_elsewhere", "barn_id": "other-barn", "blocker_user_id": "owner",
                                  "blocked_user_id": "trainer", "created_at": "2026-12-07T00:00:00+00:00"})
    assert _marks(_thread(client, headers)) == [None]


def test_a_thread_whose_blocks_cannot_be_read_still_reads_without_block(client, isolated_app_database, switched_on,
                                                                         monkeypatch):
    """CodeRabbit on #2075: the block state is extra on a thread. If it can't be read, the thread still reads, with no
    Block and no mark, so an unknown state never shows as "not blocked". Sends check blocks themselves."""
    from motor.motor_asyncio import AsyncIOMotorCollection
    from pymongo.errors import OperationFailure
    db, headers = _inbox(isolated_app_database)
    db.contact_blocks.insert_one({"id": "cb_1", "barn_id": INBOX_BARN, "blocker_user_id": "owner",
                                  "blocked_user_id": "trainer", "created_at": "2026-12-07T00:00:00+00:00"})
    real = AsyncIOMotorCollection.find

    def find(self, *args, **kwargs):
        if self.name == contact_blocks.BLOCKS:
            raise OperationFailure("the block store is unavailable")
        return real(self, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "find", find)
    try:
        thread = _thread(client, headers)
    except OperationFailure:      # the test client raises what the route let through
        thread = None
    assert thread is not None, "the thread didn't read"
    assert thread["messages"][0]["id"] == "incoming-owner"
    assert "block" not in thread["capabilities"] and _marks(thread) == [None]


def test_someone_elses_block_marks_nothing_for_you(client, isolated_app_database, switched_on):
    db, headers = _inbox(isolated_app_database)
    db.contact_blocks.insert_one({"id": "cb_peer", "barn_id": INBOX_BARN, "blocker_user_id": "peer",
                                  "blocked_user_id": "trainer", "created_at": "2026-12-07T00:00:00+00:00"})
    assert _marks(_thread(client, headers)) == [None]


@pytest.mark.parametrize("age", [{"minor_status": "unknown", "birthdate": "1990-01-01"}, {"minor_status": False},
                                 {"minor_status": 0}],
                         ids=["unknown-status", "false-status", "zero-status"])
def test_an_account_the_inbox_reads_but_not_as_an_adult_is_offered_no_block(client, isolated_app_database, switched_on,
                                                                             age):
    """The thread offers Block only to an account POST /contact-blocks would take (review 2's adult rule)."""
    db, headers = _inbox(isolated_app_database)
    db.contact_blocks.insert_one({"id": "cb_1", "barn_id": INBOX_BARN, "blocker_user_id": "owner",
                                  "blocked_user_id": "trainer", "created_at": "2026-12-07T00:00:00+00:00"})
    db.users.update_one({"id": "owner"}, {"$set": age})
    thread = _thread(client, headers)
    assert "block" not in thread["capabilities"] and _marks(thread) == [None]


# The thread screen's test data is saved from these real routes, so a route that changes shape fails here and the Jest
# tests move with it (as test_ff28_r009_ack_required.py does). To regenerate after a deliberate change:
#   UPDATE_CONTACT_BLOCK_THREAD_FIXTURE=1 python -m pytest backend/tests/test_ff28_r008_block_writers.py -k fixture
THREAD_FIXTURE = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "__fixtures__"
                  / "contact_block_thread_routes.json")


def _shape(value):
    if isinstance(value, dict):
        return {key: _shape(item) for key, item in sorted(value.items())}
    if isinstance(value, list):
        return [_shape(value[0])] if value else []
    return type(value).__name__ if value is not None else "null"


def _acts_on(response):
    """The values the screen acts on, not only their types."""
    if "messages" in response:
        return {"block": response["capabilities"].get("block"),
                "authors": [(m["author"]["is_self"], m["author"].get("blocked")) for m in response["messages"]]}
    detail = response.get("detail")
    return {"code": detail.get("code") if isinstance(detail, dict) else detail,
            "block": sorted(response.get("block") or {}), "provider": response.get("provider")}


def test_the_thread_screens_fixture_is_what_the_routes_return(client, isolated_app_database, switched_on):
    db, headers = _inbox(isolated_app_database)
    owner = headers("owner", "horse_owner")
    captured = {"conversation_offered": _thread(client, headers)}
    made = client.post("/api/contact-blocks", headers=owner,
                       json={"conversation_id": "incoming-owner", "message_id": "incoming-owner"})
    assert made.status_code == 200, made.text
    captured["blocked"] = made.json()
    captured["conversation_blocked"] = _thread(client, headers)
    staff = client.post("/api/contact-blocks", headers=owner,
                        json={"conversation_id": "from-manager", "message_id": "from-manager"})
    assert staff.status_code == 409, staff.text
    captured["refused_staff"] = staff.json()
    # A service provider's own message about the owner's horse (G-096, as core/provider_messaging.send_provider_message
    # stores it): blocking its author answers provider: true, so the screen says the visit and invoice updates go on.
    db.users.insert_one({"id": "vet", "barn_id": "other-barn", "role": "veterinarian", "full_name": "Val Vet",
                         "email": "vet@example.invalid", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    from test_participant_inbox_reads import row
    db.messages.insert_one(row("from-vet", "owner", from_user_id="vet", visibility="provider", provider_message=True,
                               provider_user_id="vet", horse_id="h-vet", horse_name="Comet",
                               participant_user_ids=["owner", "vet"]))
    provider = client.post("/api/contact-blocks", headers=owner,
                           json={"conversation_id": "from-vet", "message_id": "from-vet"})
    assert provider.status_code == 200, provider.text
    captured["blocked_provider"] = provider.json()
    assert captured["blocked_provider"]["provider"] is True and "provider" not in captured["blocked"]
    if os.environ.get("UPDATE_CONTACT_BLOCK_THREAD_FIXTURE"):
        THREAD_FIXTURE.write_text(json.dumps(captured, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    recorded = json.loads(THREAD_FIXTURE.read_text(encoding="utf-8"))
    assert set(recorded) == set(captured)
    for name, response in captured.items():
        assert _shape(response) == _shape(recorded[name]), name
        assert _acts_on(response) == _acts_on(recorded[name]), name

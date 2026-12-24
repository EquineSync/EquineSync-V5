"""FF-43-R004 PR 3b: a message correction writes its common correction record (core/corrections.py), the first kind to
move onto it (the owner's answers, 20 Dec, #1672 7880560922).

With ``IDENTITY_FEATURES=audit_context,correction_record_message`` on, the new wording and the record are written in
one transaction: both or neither. It runs as a send with files runs (core/provider_messaging): in a task of its own
that a cancelled request never stops mid-operation, tried again only on a write conflict, and with a commit whose
answer was lost asked again, then read back at majority. The record names versions in the message's own
``correction_versions``, never the text; its retry key is the request's id; its authority is the author's own
(``self``). The audit row, written after the commit, names the record, and the record names the row by its id
(``audit_action_id``). With either switch off, a correction is exactly as before: no record, no transaction.

Real MongoDB through the real route, behind ``COMMS_FEATURES=message_corrections`` (test_message_corrections.py's
fixture). The tests that run a transaction need a replica set, as CI runs: they are skipped locally on a standalone
server and fail in CI without one.
"""
import asyncio
import logging
import os

import pytest
from bson import ObjectId
from pymongo.errors import OperationFailure, PyMongoError, ServerSelectionTimeoutError

from core import audit, corrections
from test_message_corrections import compose, correct, on_mongo  # noqa: F401  (on_mongo is a fixture)

BOTH = "audit_context,correction_record_message"
# The real audit.record, taken before on_mongo replaces it, for the tests that read the rows the store keeps.
REAL_AUDIT_RECORD = audit.record
SAVED_AGAIN = ("The correction may not have been saved. Save it again: a correction that was saved isn't made "
               "twice.")


@pytest.fixture
def replica_set(mongo_url, _require_mongo):
    """With both switches on a correction runs a transaction, which needs a replica set: skipped locally on a
    standalone server, a failure in CI, which starts one. Once the test is done, every transaction it started has
    ended (provider_messaging._TRANSACTIONS, which the shutdown drain waits for)."""
    from pymongo import MongoClient

    from core.mongo import mongo_client_kwargs
    client = MongoClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
    try:
        replica = client.admin.command("hello").get("setName")
    finally:
        client.close()
    if not replica:
        if os.environ.get("GITHUB_ACTIONS") or os.environ.get("CI"):
            pytest.fail("These tests need a MongoDB replica set; CI starts one.")
        pytest.skip("Needs a MongoDB replica set: a standalone server refuses transactions.")
    yield
    from core import provider_messaging
    assert not provider_messaging._TRANSACTIONS


@pytest.fixture
def audited(on_mongo, monkeypatch):
    """on_mongo with the real audit.record, so a test reads the audit rows the store keeps (``audit_log``)."""
    monkeypatch.setattr(audit, "record", REAL_AUDIT_RECORD)
    return on_mongo


def _features(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    else:
        monkeypatch.setenv("IDENTITY_FEATURES", value)


async def _records(db):
    return await db[corrections.COLLECTION].find({}, {"_id": 0}).sort("after.version", 1).to_list(None)


def _corrected(audits):
    return [a for a in audits if a.get("action") == "message.corrected"]


async def _audit_rows(db):
    return await db.audit_log.find({"action": "message.corrected"}).sort("ts", 1).to_list(None)


def _write_conflict():
    return OperationFailure("synthetic write conflict", 112,
                            {"errorLabels": ["TransientTransactionError"], "code": 112, "codeName": "WriteConflict"})


def test_with_both_switches_on_each_correction_writes_its_record_and_each_names_the_other(audited, replica_set,
                                                                                           monkeypatch):
    _features(monkeypatch, BOTH)

    async def scenario(db, as_, seed, audits):
        await corrections.ensure_indexes(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        first = await correct(as_("trainer-1"), mid, reason="  Wrong time  ")
        assert first.status_code == 200, first.text
        second = await correct(as_("trainer-1"), mid, body="Lesson moves to 11:30am.", expected=2,
                               request_id="cor-000002")
        assert second.status_code == 200, second.text
        message = await db.messages.find_one({"id": mid}, {"_id": 0})
        [one, two] = await _records(db)
        trainer = next(u for u in seed["users"] if u["id"] == "trainer-1")
        operator = {"user_id": "trainer-1", "role": trainer["role"], "platform_role": trainer.get("platform_role")}
        assert one == {
            "id": one["id"], "kind": "message",
            "target": {"resource_type": "message", "id": mid, "barn_id": message["barn_id"]},
            "fields": ["body"], "before": {"version": 1}, "after": {"version": 2},
            "reason": {"text": "Wrong time"}, "operator": operator,
            "authority": {"kind": "self", "ref": "trainer-1"}, "at": one["at"], "correlation_id": None,
            "retry_key": "cor-000001", "audit_action_id": one["audit_action_id"]}
        # A message's record names versions in its own history, never the text; an author may leave the reason out.
        assert (two["before"], two["after"], two["reason"], two["retry_key"]) == (
            {"version": 2}, {"version": 3}, None, "cor-000002")
        assert [v["version"] for v in message["correction_versions"]] == [1, 2, 3]
        assert "Lesson moves" not in str(one) + str(two)
        # The audit row is written after the commit; the record names it by its id, given before the commit (the
        # lead's list, #1672 7880609029), and the row names the record.
        rows = await _audit_rows(db)
        assert [r["id"] for r in rows] == [one["audit_action_id"], two["audit_action_id"]]
        # An ObjectId's text, stored as that ObjectId: the admin portal opens a row by its _id.
        assert all(r["_id"] == ObjectId(r["id"]) for r in rows) and one["audit_action_id"] != two["audit_action_id"]
        assert [r["context"] for r in rows] == [
            {"operator": operator, "authority": {"kind": "self", "ref": "trainer-1"},
             "after": {"resource_type": "correction_record", "id": one["id"], "fields": ["body"]}},
            {"operator": operator, "authority": {"kind": "self", "ref": "trainer-1"},
             "after": {"resource_type": "correction_record", "id": two["id"], "fields": ["body"]}}]
        assert [r["metadata"] for r in rows] == [{"version": 2, "reason_given": True},
                                                 {"version": 3, "reason_given": False}]
        # The reason's words stay in the message's history and its record; the audit row says only that one was given.
        assert "Wrong time" not in str(rows)
    audited(scenario)


@pytest.mark.parametrize("value", [None, "audit_context", "correction_record_message",
                                   "audit_context,correction_record_dose"])
def test_with_either_switch_off_a_correction_is_as_before_with_no_record_and_no_transaction(audited, monkeypatch,
                                                                                             value):
    """The lead's point 5: with either switch off the kind behaves exactly as today. No session is even opened, and
    the audit row is the one the store kept before: no context, and an id of its own."""
    _features(monkeypatch, value)

    async def scenario(db, as_, seed, audits):
        opened, real_session = [], type(db.client).start_session

        def counted(self, *args, **kwargs):
            opened.append(True)
            return real_session(self, *args, **kwargs)
        monkeypatch.setattr(type(db.client), "start_session", counted)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        r = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert r.status_code == 200, r.text
        assert r.json()["correction_version"] == 2 and opened == []   # no session, so no transaction
        assert await db[corrections.COLLECTION].count_documents({}) == 0
        [row] = await _audit_rows(db)
        assert "context" not in row and str(row["_id"]) != row["id"]
        assert row["metadata"] == {"version": 2, "reason_given": True}
        # A replay with either switch off reads no correction record and writes no audit row, as before.
        read = _reads_of(monkeypatch)
        again = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert again.status_code == 200 and corrections.COLLECTION not in read
        assert len(await _audit_rows(db)) == 1
    audited(scenario)


def test_a_correction_made_with_a_switch_off_replays_with_both_on_and_writes_nothing_more(audited, monkeypatch):
    _features(monkeypatch, "audit_context")

    async def scenario(db, as_, seed, audits):
        await corrections.ensure_indexes(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        first = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert first.status_code == 200, first.text
        _features(monkeypatch, BOTH)
        again = await _answered(correct(as_("trainer-1"), mid, reason="Wrong time"))
        assert again.status_code == 200 and again.json()["correction_version"] == 2
        assert await db[corrections.COLLECTION].count_documents({}) == 0 and len(await _audit_rows(db)) == 1
    audited(scenario)


class _Raised:
    """What a test reads when the app raised instead of answering: no answer it could accept."""
    status_code = None


async def _answered(call):
    """The route's answer; the test's own client raises the app's errors, so one is read as no answer, and the test's
    assertion on the answer is what fails."""
    try:
        return await call
    except Exception:
        return _Raised()


def _reads_of(monkeypatch):
    """The collections find_one reads from here on."""
    from motor.motor_asyncio import AsyncIOMotorCollection
    real = AsyncIOMotorCollection.find_one
    names = []

    def find_one(self, *args, **kwargs):
        names.append(self.name)
        return real(self, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "find_one", find_one)
    return names


def test_a_retried_request_replays_and_writes_no_second_record_or_audit_row(audited, replica_set, monkeypatch):
    _features(monkeypatch, BOTH)

    async def scenario(db, as_, seed, audits):
        await corrections.ensure_indexes(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        first = await correct(as_("trainer-1"), mid, reason="Wrong time")
        again = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert (first.status_code, again.status_code) == (200, 200)
        assert again.json()["correction_version"] == 2
        [record] = await _records(db)
        assert [row["id"] for row in await _audit_rows(db)] == [record["audit_action_id"]]
        # The same request id for other wording is refused, as before, and writes nothing.
        reused = await correct(as_("trainer-1"), mid, body="Something else.", reason="Wrong time")
        assert reused.status_code == 409 and len(await _records(db)) == 1 and len(await _audit_rows(db)) == 1
    audited(scenario)


def test_the_record_is_built_after_every_check_and_before_anything_is_written(on_mongo, replica_set, monkeypatch):
    """A correction a check refuses builds no record, and the record is built once the last check (contact blocks)
    has passed, before the transaction's session is started."""
    _features(monkeypatch, BOTH)
    from core import contact_blocks
    events = []
    real_build, real_blocks = corrections.build, contact_blocks.refuse_if_blocked

    def build(**kwargs):
        events.append("build")
        return real_build(**kwargs)

    async def blocks(*args, **kwargs):
        events.append("blocks")
        return await real_blocks(*args, **kwargs)
    monkeypatch.setattr(corrections, "build", build)
    monkeypatch.setattr(contact_blocks, "refuse_if_blocked", blocks)

    async def scenario(db, as_, seed, audits):
        await corrections.ensure_indexes(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        real_session = type(db.client).start_session

        def session(self, *args, **kwargs):
            events.append("session")
            return real_session(self, *args, **kwargs)
        monkeypatch.setattr(type(db.client), "start_session", session)
        events.clear()   # the send checks contact blocks too
        stale = await correct(as_("trainer-1"), mid, expected=2, reason="Wrong time")
        assert stale.status_code == 409 and events == []
        r = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert r.status_code == 200, r.text
        assert events == ["blocks", "build", "session"]
    on_mongo(scenario)


def test_a_record_that_cannot_be_made_refuses_the_correction_before_anything_is_written(on_mongo, monkeypatch):
    """The lead's point 3: a record that doesn't validate is refused before anything is written."""
    _features(monkeypatch, BOTH)

    def refuse(**kwargs):
        raise corrections.CorrectionRecordInvalid("synthetic: the record is incomplete")
    monkeypatch.setattr(corrections, "build", refuse)

    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        before = await db.messages.find_one({"id": mid}, {"_id": 0})
        r = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert r.status_code == 503 and r.json()["detail"] == {
            "code": "correction_record_invalid", "why": "synthetic: the record is incomplete",
            "message": "The record of this correction was incomplete, so the correction wasn't saved."}
        assert await db.messages.find_one({"id": mid}, {"_id": 0}) == before
        assert await db[corrections.COLLECTION].count_documents({}) == 0 and not _corrected(audits)
    on_mongo(scenario)


def test_a_record_the_store_refuses_takes_the_new_wording_with_it(on_mongo, replica_set, monkeypatch):
    """One transaction: when the record isn't stored, the new wording isn't either, and nothing says it changed."""
    _features(monkeypatch, BOTH)

    async def scenario(db, as_, seed, audits):
        await corrections.ensure_indexes(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        before = await db.messages.find_one({"id": mid}, {"_id": 0})
        tries = []

        async def store_fails(db_, row, *, session=None):
            assert session is not None and session.in_transaction   # written inside the message's transaction
            tries.append(row["id"])
            raise PyMongoError("synthetic store failure")
        monkeypatch.setattr(corrections, "write", store_fails)
        r = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert r.status_code == 503
        assert r.json()["detail"] == {"code": "message_correction_not_saved",
                                      "message": "The correction wasn't saved. Try again."}
        assert await db.messages.find_one({"id": mid}, {"_id": 0}) == before
        assert await db[corrections.COLLECTION].count_documents({}) == 0 and not _corrected(audits)
        assert len(tries) == 1   # only a write conflict is tried again
    on_mongo(scenario)


def test_a_message_changed_meanwhile_is_refused_and_writes_no_record(on_mongo, replica_set, monkeypatch):
    """The update is a compare-and-set: when the message changed between the read and the write, it matches nothing,
    and the record isn't written either."""
    _features(monkeypatch, BOTH)
    from core import contact_blocks

    async def scenario(db, as_, seed, audits):
        await corrections.ensure_indexes(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")

        async def changed_meanwhile(db_, **kwargs):
            await db.messages.update_one({"id": mid}, {"$set": {"body": "Edited elsewhere."}})
        monkeypatch.setattr(contact_blocks, "refuse_if_blocked", changed_meanwhile)
        r = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert r.status_code == 409
        assert await db[corrections.COLLECTION].count_documents({}) == 0 and not _corrected(audits)
    on_mongo(scenario)


def test_a_server_that_cannot_run_a_transaction_stores_nothing(on_mongo, monkeypatch):
    """A server that isn't a replica set refuses transactions: with both switches on, the correction isn't made."""
    _features(monkeypatch, BOTH)

    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        before = await db.messages.find_one({"id": mid}, {"_id": 0})

        async def refused(*args, **kwargs):
            raise PyMongoError("synthetic: Transaction numbers are only allowed on a replica set member or mongos")
        monkeypatch.setattr(type(db.client), "start_session", refused)
        r = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert r.status_code == 503 and r.json()["detail"]["code"] == "message_correction_not_saved"
        assert await db.messages.find_one({"id": mid}, {"_id": 0}) == before
    on_mongo(scenario)


def _conflicted(monkeypatch, times, error=_write_conflict):
    """corrections.write raises ``error()`` the first ``times`` times it is called; the tries' record ids."""
    real = corrections.write
    tries = []

    async def write(db, row, *, session=None):
        tries.append(row["id"])
        if len(tries) <= times:
            raise error()
        return await real(db, row, session=session)
    monkeypatch.setattr(corrections, "write", write)
    return tries


def test_a_write_conflict_is_tried_again_and_the_correction_lands_once(on_mongo, replica_set, monkeypatch):
    _features(monkeypatch, BOTH)
    tries = _conflicted(monkeypatch, 1)

    async def scenario(db, as_, seed, audits):
        await corrections.ensure_indexes(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        r = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert r.status_code == 200, r.text
        assert len(tries) == 2 and len(set(tries)) == 1   # the same record, tried again
        assert len(await _records(db)) == 1
        message = await db.messages.find_one({"id": mid}, {"_id": 0})
        assert message["correction_version"] == 2 and len(message["correction_requests"]) == 1
    on_mongo(scenario)


def test_a_transient_error_that_is_not_a_write_conflict_is_not_tried_again(on_mongo, replica_set, monkeypatch):
    """The driver labels a network error inside a transaction transient too; only a write conflict is tried again."""
    _features(monkeypatch, BOTH)

    def network_error():
        error = PyMongoError("synthetic: a network error inside the transaction")
        error._add_error_label("TransientTransactionError")
        return error
    tries = _conflicted(monkeypatch, 1, network_error)

    async def scenario(db, as_, seed, audits):
        await corrections.ensure_indexes(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        before = await db.messages.find_one({"id": mid}, {"_id": 0})
        r = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert r.status_code == 503 and r.json()["detail"]["code"] == "message_correction_not_saved"
        assert len(tries) == 1 and await db.messages.find_one({"id": mid}, {"_id": 0}) == before
    on_mongo(scenario)


class _OwnAsyncio:
    """A stand-in for one module's ``asyncio``: its own ``sleep``, and the real module for everything else."""

    def __init__(self, sleep):
        self.sleep = sleep

    def __getattr__(self, name):
        return getattr(asyncio, name)


def test_a_write_conflict_on_every_try_is_tried_three_times_with_short_pauses(on_mongo, replica_set, monkeypatch):
    _features(monkeypatch, BOTH)
    tries = _conflicted(monkeypatch, 99)
    from core import message_corrections
    real_sleep, pauses = asyncio.sleep, []

    async def sleep(delay, *args, **kwargs):
        if delay:
            pauses.append(delay)
        return await real_sleep(delay, *args, **kwargs)
    # Only this module's own pauses are counted: the stand-in is its asyncio, and the shared module is left alone. The
    # app this session runs has other sleepers (the notifications dispatcher polls every NOTIFY_POLL_SECONDS).
    monkeypatch.setattr(message_corrections, "asyncio", _OwnAsyncio(sleep))

    async def scenario(db, as_, seed, audits):
        await corrections.ensure_indexes(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        before = await db.messages.find_one({"id": mid}, {"_id": 0})
        pauses.clear()
        elsewhere = asyncio.ensure_future(asyncio.sleep(0.01))   # another coroutine pausing while the tries run
        await asyncio.sleep(0)
        r = await correct(as_("trainer-1"), mid, reason="Wrong time")
        elsewhere.cancel()
        assert r.status_code == 503 and r.json()["detail"]["code"] == "message_correction_not_saved"
        assert len(tries) == 3 and pauses == [0.05, 0.2]
        assert asyncio.sleep is real_sleep
        assert await db.messages.find_one({"id": mid}, {"_id": 0}) == before
        assert await db[corrections.COLLECTION].count_documents({}) == 0 and not _corrected(audits)
    on_mongo(scenario)


def _abort_the_first_commit(monkeypatch, error):
    """The server aborts the first commit with ``error()``: nothing is stored."""
    from motor.motor_asyncio import AsyncIOMotorClientSession
    real_commit = AsyncIOMotorClientSession.commit_transaction
    asked = []

    async def commit(self, *args, **kwargs):
        asked.append(True)
        if len(asked) == 1:
            await self.abort_transaction()
            raise error()
        return await real_commit(self, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorClientSession, "commit_transaction", commit)
    return asked


def test_a_commit_the_server_aborts_on_a_write_conflict_is_tried_again_and_lands(on_mongo, replica_set, monkeypatch):
    _features(monkeypatch, BOTH)
    asked = _abort_the_first_commit(monkeypatch, _write_conflict)

    async def scenario(db, as_, seed, audits):
        await corrections.ensure_indexes(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        r = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert r.status_code == 200, r.text
        assert len(asked) == 2 and len(await _records(db)) == 1
    on_mongo(scenario)


def test_a_commit_the_server_aborts_for_another_reason_is_answered_not_saved(on_mongo, replica_set, monkeypatch):
    _features(monkeypatch, BOTH)

    def no_such_transaction():
        return OperationFailure("synthetic: the transaction was aborted", 251,
                                {"errorLabels": ["TransientTransactionError"], "code": 251,
                                 "codeName": "NoSuchTransaction"})
    asked = _abort_the_first_commit(monkeypatch, no_such_transaction)

    async def scenario(db, as_, seed, audits):
        await corrections.ensure_indexes(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        before = await db.messages.find_one({"id": mid}, {"_id": 0})
        r = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert r.status_code == 503 and r.json()["detail"]["code"] == "message_correction_not_saved"
        assert asked == [True] and await db.messages.find_one({"id": mid}, {"_id": 0}) == before
        assert await db[corrections.COLLECTION].count_documents({}) == 0 and not _corrected(audits)
    on_mongo(scenario)


def _lose_the_commits_answers(monkeypatch, *, committed, asks):
    """The answers to the first ``asks`` asks of a commit are lost; the first ask commits when ``committed``. One that
    doesn't commit is aborted first, so the server holds no transaction: pymongo never aborts after a commit that
    failed, and a real server would hold it until its lifetime ends (about 60 s, the limit in
    message_corrections._update_with_record's docstring)."""
    from motor.motor_asyncio import AsyncIOMotorClientSession
    real_commit = AsyncIOMotorClientSession.commit_transaction
    lost = []

    async def commit(self, *args, **kwargs):
        if len(lost) >= asks:
            return await real_commit(self, *args, **kwargs)
        if committed and not lost:
            await real_commit(self, *args, **kwargs)
        elif not lost:
            await self.abort_transaction()
        lost.append(True)
        error = PyMongoError("synthetic: the commit's answer was lost")
        error._add_error_label("UnknownTransactionCommitResult")
        raise error
    monkeypatch.setattr(AsyncIOMotorClientSession, "commit_transaction", commit)
    return lost


def _reads_at(monkeypatch, *, fail=False):
    """The read concerns asked of the correction records (where a lost commit is read back); with ``fail``, such a
    read fails."""
    from motor.motor_asyncio import AsyncIOMotorCollection
    real = AsyncIOMotorCollection.with_options
    levels = []

    def with_options(self, *args, **kwargs):
        concern = kwargs.get("read_concern")
        if concern is not None and self.name == corrections.COLLECTION:
            levels.append(concern.level)
            if fail:
                raise PyMongoError("synthetic: the store can't be read")
        return real(self, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "with_options", with_options)
    return levels


def test_a_commit_whose_answer_is_lost_once_is_asked_again_and_lands(audited, replica_set, monkeypatch):
    _features(monkeypatch, BOTH)
    lost = _lose_the_commits_answers(monkeypatch, committed=True, asks=1)
    levels = _reads_at(monkeypatch)

    async def scenario(db, as_, seed, audits):
        await corrections.ensure_indexes(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        r = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert r.status_code == 200, r.text
        assert lost == [True] and levels == []   # answered by the commit asked again, with no read
        [record] = await _records(db)
        assert [row["id"] for row in await _audit_rows(db)] == [record["audit_action_id"]]
    audited(scenario)


def test_a_commit_whose_answers_are_lost_is_read_back_at_majority_and_answered_when_it_landed(audited, replica_set,
                                                                                               monkeypatch):
    """As a send with files does (core/provider_messaging): the commit is asked again, then the store is read at
    majority. The correction landed, so it is answered as made, with its audit row, and nothing is made twice."""
    _features(monkeypatch, BOTH)
    lost = _lose_the_commits_answers(monkeypatch, committed=True, asks=3)
    levels = _reads_at(monkeypatch)

    async def scenario(db, as_, seed, audits):
        await corrections.ensure_indexes(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        r = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert r.status_code == 200, r.text
        assert r.json()["correction_version"] == 2
        assert len(lost) == 3 and levels == ["majority"]
        [record] = await _records(db)
        assert [row["id"] for row in await _audit_rows(db)] == [record["audit_action_id"]]
    audited(scenario)


def test_a_commit_whose_answers_are_lost_and_did_not_land_asks_for_the_correction_again(audited, replica_set,
                                                                                         monkeypatch):
    _features(monkeypatch, BOTH)
    _lose_the_commits_answers(monkeypatch, committed=False, asks=3)

    async def scenario(db, as_, seed, audits):
        await corrections.ensure_indexes(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        r = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert r.status_code == 503
        assert r.json()["detail"] == {"code": "message_correction_unconfirmed", "message": SAVED_AGAIN}
        assert await db[corrections.COLLECTION].count_documents({}) == 0 and not await _audit_rows(db)
        again = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert again.status_code == 200 and again.json()["correction_version"] == 2
        [record] = await _records(db)
        assert [row["id"] for row in await _audit_rows(db)] == [record["audit_action_id"]]
    audited(scenario)


def test_a_correction_saved_but_unconfirmed_gets_its_audit_row_when_it_is_saved_again(audited, replica_set,
                                                                                      monkeypatch):
    """The commit landed, but its answers were lost and the store couldn't be read: the author is asked to save it
    again. That replays the stored correction, and its audit row, which the first request never wrote, is written
    then, under the id its record names (not an earlier correction's). Once only: a further replay writes no second
    row."""
    _features(monkeypatch, BOTH)

    async def scenario(db, as_, seed, audits):
        await corrections.ensure_indexes(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        earlier = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert earlier.status_code == 200, earlier.text
        _lose_the_commits_answers(monkeypatch, committed=True, asks=3)
        levels = _reads_at(monkeypatch, fail=True)
        r = await correct(as_("trainer-1"), mid, body="Lesson moves to 11:30am.", expected=2,
                          request_id="cor-000002")
        assert r.status_code == 503 and r.json()["detail"]["code"] == "message_correction_unconfirmed"
        assert levels == ["majority"]
        [first, record] = await _records(db)
        assert [row["id"] for row in await _audit_rows(db)] == [first["audit_action_id"]]
        for _ in range(2):
            again = await correct(as_("trainer-1"), mid, body="Lesson moves to 11:30am.", expected=2,
                                  request_id="cor-000002")
            assert again.status_code == 200 and again.json()["correction_version"] == 3
            [_, row] = await _audit_rows(db)
            assert row["id"] == str(row["_id"]) == record["audit_action_id"]
            assert row["context"]["after"]["id"] == record["id"]
            assert row["metadata"] == {"version": 3, "reason_given": False}
        assert len(await _records(db)) == 2
    audited(scenario)


def test_a_cancelled_request_leaves_its_transaction_to_end_in_its_own_task_storing_nothing(on_mongo, replica_set,
                                                                                            monkeypatch):
    """As a send with files (core/provider_messaging): the transaction runs in a task of its own, held where the
    shutdown drain finds it (provider_messaging.drain_transactions). A cancelled request lets the operation in flight
    finish, the try stops at its next step, and its own task aborts and ends its session: nothing is stored."""
    _features(monkeypatch, BOTH)
    from core import message_corrections, provider_messaging

    async def scenario(db, as_, seed, audits):
        await corrections.ensure_indexes(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        before = await db.messages.find_one({"id": mid}, {"_id": 0})
        entered, release = asyncio.Event(), asyncio.Event()
        real = corrections.write

        async def held(db_, row, *, session=None):
            entered.set()
            await release.wait()
            return await real(db_, row, session=session)
        monkeypatch.setattr(corrections, "write", held)
        author = next(u for u in seed["users"] if u["id"] == "trainer-1")
        request = asyncio.ensure_future(message_corrections.correct(db, author, mid, {
            "body": "Lesson moves to 11am.", "reason": "Wrong time", "expected_version": 1,
            "request_id": "cor-000001"}))
        await entered.wait()
        [running] = provider_messaging._TRANSACTIONS
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        assert not running.done()   # it outlives its request
        release.set()
        await provider_messaging.drain_transactions(10)
        assert not provider_messaging._TRANSACTIONS and running.result() is None
        assert await db.messages.find_one({"id": mid}, {"_id": 0}) == before
        assert await db[corrections.COLLECTION].count_documents({}) == 0 and not _corrected(audits)
    on_mongo(scenario)


def test_a_retry_that_finds_the_same_correction_saved_meanwhile_writes_its_audit_row(audited, replica_set,
                                                                                     monkeypatch):
    """Two requests with one id (the author saved again while the first was slow): the second read the message before
    the first committed, so its update matches nothing and it replays the first's correction. When the first request
    never wrote its audit row (it was answered unconfirmed, or cancelled), the replay writes it, under the id the
    record names."""
    _features(monkeypatch, BOTH)
    from core import contact_blocks, message_corrections
    real_blocks = contact_blocks.refuse_if_blocked

    async def scenario(db, as_, seed, audits):
        await corrections.ensure_indexes(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        author = next(u for u in seed["users"] if u["id"] == "trainer-1")
        started = []

        async def the_first_request_lands_meanwhile(db_, **kwargs):
            await real_blocks(db_, **kwargs)
            if started:
                return   # the first request's own check
            started.append(True)
            real_record = audit.record

            async def lost_row(**kw):   # the first request never writes its audit row
                return None
            monkeypatch.setattr(audit, "record", lost_row)
            try:
                await message_corrections.correct(db_, author, mid, {
                    "body": "Lesson moves to 11am.", "reason": "Wrong time", "expected_version": 1,
                    "request_id": "cor-000001"})
            finally:
                monkeypatch.setattr(audit, "record", real_record)
        monkeypatch.setattr(contact_blocks, "refuse_if_blocked", the_first_request_lands_meanwhile)
        r = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert r.status_code == 200, r.text
        assert r.json()["correction_version"] == 2
        [record] = await _records(db)
        [row] = await _audit_rows(db)
        assert row["id"] == record["audit_action_id"] and row["context"]["after"]["id"] == record["id"]
    audited(scenario)


def test_a_lost_commit_is_read_back_by_its_own_record_not_by_the_request_id(audited, replica_set, monkeypatch):
    """Two requests with one id: the second's commit didn't apply and its answers are lost, while the first saved the
    correction meanwhile. The read-back finds the first's record, not the second's, so the second is unconfirmed
    rather than answered as made with an audit row naming a record that was never stored. Saved again, it replays
    the first's correction, whose audit row is already written: one row."""
    _features(monkeypatch, BOTH)
    from motor.motor_asyncio import AsyncIOMotorClientSession

    from core import message_corrections
    real_commit = AsyncIOMotorClientSession.commit_transaction
    state = {"second": None}

    async def scenario(db, as_, seed, audits):
        await corrections.ensure_indexes(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        author = next(u for u in seed["users"] if u["id"] == "trainer-1")

        async def commit(self, *args, **kwargs):
            if state["second"] is None:
                state["second"] = self
                await self.abort_transaction()
                first = await message_corrections.correct(db, author, mid, {
                    "body": "Lesson moves to 11am.", "reason": "Wrong time", "expected_version": 1,
                    "request_id": "cor-000001"})
                assert first["correction_version"] == 2
            if self is state["second"]:
                error = PyMongoError("synthetic: the commit's answer was lost")
                error._add_error_label("UnknownTransactionCommitResult")
                raise error
            return await real_commit(self, *args, **kwargs)
        monkeypatch.setattr(AsyncIOMotorClientSession, "commit_transaction", commit)
        r = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert r.status_code == 503 and r.json()["detail"]["code"] == "message_correction_unconfirmed"
        [record] = await _records(db)
        assert [row["id"] for row in await _audit_rows(db)] == [record["audit_action_id"]]
        again = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert again.status_code == 200 and len(await _audit_rows(db)) == 1
    audited(scenario)


def _commit_asks(monkeypatch, answers):
    """Each ask of a commit raises the next of ``answers`` (an exception, or "commit" to commit and lose the answer),
    then commits for real; the asks made."""
    from motor.motor_asyncio import AsyncIOMotorClientSession
    real_commit = AsyncIOMotorClientSession.commit_transaction
    asks = []

    async def commit(self, *args, **kwargs):
        asks.append(True)
        if len(asks) > len(answers):
            return await real_commit(self, *args, **kwargs)
        answer = answers[len(asks) - 1]
        if answer == "commit":
            await real_commit(self, *args, **kwargs)
            answer = _lost()
        raise answer
    monkeypatch.setattr(AsyncIOMotorClientSession, "commit_transaction", commit)
    return asks


def _lost():
    error = PyMongoError("synthetic: the commit's answer was lost")
    error._add_error_label("UnknownTransactionCommitResult")
    return error


def test_a_commit_that_finds_no_server_is_not_asked_again_or_read_back(on_mongo, replica_set, monkeypatch):
    """No server could be reached to ask for the commit, so none was sent: "not saved", with no second ask and no
    read, each of which would wait out server selection again."""
    _features(monkeypatch, BOTH)
    asks = _commit_asks(monkeypatch, [ServerSelectionTimeoutError("synthetic: no server")])
    levels = _reads_at(monkeypatch)

    async def scenario(db, as_, seed, audits):
        await corrections.ensure_indexes(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        before = await db.messages.find_one({"id": mid}, {"_id": 0})
        r = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert r.status_code == 503 and r.json()["detail"]["code"] == "message_correction_not_saved"
        assert asks == [True] and levels == []
        assert await db.messages.find_one({"id": mid}, {"_id": 0}) == before
    on_mongo(scenario)


def test_a_lost_answer_then_no_server_is_unconfirmed_without_a_read(on_mongo, replica_set, monkeypatch):
    """The first ask's answer was lost; asked again, no server could be reached: the outcome stays unknown, with no
    read that would wait out server selection again."""
    _features(monkeypatch, BOTH)
    asks = _commit_asks(monkeypatch, ["commit", ServerSelectionTimeoutError("synthetic: no server")])
    levels = _reads_at(monkeypatch)

    async def scenario(db, as_, seed, audits):
        await corrections.ensure_indexes(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        r = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert r.status_code == 503 and r.json()["detail"]["code"] == "message_correction_unconfirmed"
        assert asks == [True, True] and levels == []
    on_mongo(scenario)


def test_a_lost_answer_once_the_commits_time_is_spent_is_unconfirmed_without_a_read(on_mongo, replica_set,
                                                                                     monkeypatch):
    _features(monkeypatch, BOTH)
    from core import provider_messaging
    asks = _commit_asks(monkeypatch, ["commit"])
    levels = _reads_at(monkeypatch)

    async def scenario(db, as_, seed, audits):
        await corrections.ensure_indexes(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        times = iter([0.0])   # the deadline is set at 0 s; every later reading is past it
        monkeypatch.setattr(provider_messaging, "_now", lambda: next(times, 100.0))
        r = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert r.status_code == 503 and r.json()["detail"]["code"] == "message_correction_unconfirmed"
        assert asks == [True] and levels == []
    on_mongo(scenario)


def test_a_server_that_refuses_the_transaction_at_its_first_write_stores_nothing(on_mongo, monkeypatch, caplog):
    """As a standalone server does: the session starts, and the first write in the transaction is refused
    (IllegalOperation, code 20). Nothing is stored, and it is logged as an error, a fault to fix."""
    _features(monkeypatch, BOTH)
    from motor.motor_asyncio import AsyncIOMotorCollection
    real_update = AsyncIOMotorCollection.update_one

    def update_one(self, *args, **kwargs):
        if self.name == "messages" and kwargs.get("session") is not None:
            raise OperationFailure("Transaction numbers are only allowed on a replica set member or mongos", 20,
                                   {"code": 20, "codeName": "IllegalOperation"})
        return real_update(self, *args, **kwargs)

    async def scenario(db, as_, seed, audits):
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        before = await db.messages.find_one({"id": mid}, {"_id": 0})
        monkeypatch.setattr(AsyncIOMotorCollection, "update_one", update_one)
        with caplog.at_level(logging.ERROR, logger="core.provider_messaging"):
            r = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert r.status_code == 503 and r.json()["detail"]["code"] == "message_correction_not_saved"
        assert await db.messages.find_one({"id": mid}, {"_id": 0}) == before
        assert any(f"message {mid} correction not saved: OperationFailure code=20" in e.getMessage()
                   for e in caplog.records if e.levelno == logging.ERROR)
    on_mongo(scenario)


def test_a_correction_saved_after_its_request_was_cancelled_is_logged_and_gets_its_audit_row_when_saved_again(
        audited, replica_set, monkeypatch, caplog):
    """The commit was under way when the request was cancelled: it lands, in its own task, but the request is gone,
    so its audit row isn't written then. That is logged with the row's id; saved again, the correction replays and
    the row is written under that id."""
    _features(monkeypatch, BOTH)
    from motor.motor_asyncio import AsyncIOMotorClientSession

    from core import message_corrections, provider_messaging
    real_commit = AsyncIOMotorClientSession.commit_transaction

    async def scenario(db, as_, seed, audits):
        await corrections.ensure_indexes(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        entered, release = asyncio.Event(), asyncio.Event()

        async def held_commit(self, *args, **kwargs):
            entered.set()
            await release.wait()
            return await real_commit(self, *args, **kwargs)
        monkeypatch.setattr(AsyncIOMotorClientSession, "commit_transaction", held_commit)
        author = next(u for u in seed["users"] if u["id"] == "trainer-1")
        request = asyncio.ensure_future(message_corrections.correct(db, author, mid, {
            "body": "Lesson moves to 11am.", "reason": "Wrong time", "expected_version": 1,
            "request_id": "cor-000001"}))
        await entered.wait()
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        with caplog.at_level(logging.WARNING, logger="core.message_corrections"):
            release.set()
            await provider_messaging.drain_transactions(10)
        [record] = await _records(db)
        assert not await _audit_rows(db)
        assert any(record["audit_action_id"] in e.getMessage() and "cancelled" in e.getMessage()
                   for e in caplog.records if e.name == "core.message_corrections")
        monkeypatch.setattr(AsyncIOMotorClientSession, "commit_transaction", real_commit)
        again = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert again.status_code == 200 and again.json()["correction_version"] == 2
        assert [row["id"] for row in await _audit_rows(db)] == [record["audit_action_id"]]
    audited(scenario)


def test_an_audit_row_given_its_id_is_stored_once_under_it(audited):
    """audit.record's ``row_id`` (FF-43-R004 PR 3b), an ObjectId's text: the row's id, and its ``_id`` as that
    ObjectId, so a record can name the row before it is written, the admin portal opens it by its reference, and a
    second write of it finds it stored, which isn't a failure."""
    from routes.admin_portal._helpers import _admin_ref, _resolve_admin_ref
    given = str(ObjectId())

    async def scenario(db, as_, seed, audits):
        author = next(u for u in seed["users"] if u["id"] == "trainer-1")
        failures = audit.health()["failures_total"]
        for _ in range(2):
            await audit.record(action="message.corrected", user=author, resource_type="message", resource_id="m-1",
                               metadata={"version": 2, "reason_given": False}, row_id=given, _db=db)
        await audit.record(action="message.corrected", user=author, resource_type="message", resource_id="m-2",
                           _db=db)
        rows = await db.audit_log.find({}).sort("resource_id", 1).to_list(None)
        assert [(r["_id"], r["id"]) for r in rows[:1]] == [(ObjectId(given), given)]
        assert _resolve_admin_ref("al", _admin_ref("al", rows[0]["_id"])) == ObjectId(given)
        # Without one, as before: an id of its own, and an _id the store gives it.
        assert len(rows) == 2 and len(rows[1]["id"]) == 36 and str(rows[1]["_id"]) != rows[1]["id"]
        assert audit.health()["failures_total"] == failures
    audited(scenario)


def test_a_record_build_refuses_is_logged_by_its_part_never_its_value(caplog):
    with caplog.at_level(logging.ERROR, logger="core.corrections"):
        with pytest.raises(corrections.CorrectionRecordInvalid):
            corrections.build(kind="message", target={"resource_type": "message", "id": "m-1", "barn_id": "b-1"},
                              fields=[], before={"version": 1}, after={"version": 2}, reason=None,
                              user={"id": "trainer-1", "role": "trainer"}, authority={"kind": "self", "ref": "u-1"},
                              retry_key="cor-000001")
    [entry] = [r for r in caplog.records if r.name == "core.corrections"]
    assert entry.getMessage().startswith("correction record refused (fields:") and "m-1" not in entry.getMessage()

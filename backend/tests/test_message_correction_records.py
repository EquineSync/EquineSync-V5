"""FF-43-R004 PR 3b: a message correction writes its common correction record (core/corrections.py), the first kind to
move onto it (the owner's answers, 20 Dec, #1672 7880560922).

With ``IDENTITY_FEATURES=audit_context,correction_record_message`` on, the new wording and the record are written in
one transaction: both or neither. The record names versions in the message's own ``correction_versions``, never the
text; its retry key is the request's id; its authority is the author's own (``self``). The audit row names it. With
either switch off, a correction is exactly as before: no record, no transaction. Real MongoDB (a replica set, as CI
runs), through the real route, behind ``COMMS_FEATURES=message_corrections`` (test_message_corrections.py's fixture).
"""
import pytest
from pymongo.errors import PyMongoError

from core import corrections
from test_message_corrections import compose, correct, on_mongo  # noqa: F401  (on_mongo is a fixture)

BOTH = "audit_context,correction_record_message"


def _features(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    else:
        monkeypatch.setenv("IDENTITY_FEATURES", value)


async def _records(db):
    return await db[corrections.COLLECTION].find({}, {"_id": 0}).sort("after.version", 1).to_list(None)


def _corrected(audits):
    return [a for a in audits if a.get("action") == "message.corrected"]


def test_with_both_switches_on_each_correction_writes_its_record_and_the_audit_row_names_it(on_mongo, monkeypatch):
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
        assert one == {
            "id": one["id"], "kind": "message",
            "target": {"resource_type": "message", "id": mid, "barn_id": message["barn_id"]},
            "fields": ["body"], "before": {"version": 1}, "after": {"version": 2},
            "reason": {"text": "Wrong time"},
            "operator": {"user_id": "trainer-1", "role": trainer["role"], "platform_role": trainer.get("platform_role")},
            "authority": {"kind": "self", "ref": "trainer-1"}, "at": one["at"], "correlation_id": None,
            "retry_key": "cor-000001", "audit_action_id": None}
        # A message's record names versions in its own history, never the text; an author may leave the reason out.
        assert (two["before"], two["after"], two["reason"], two["retry_key"]) == (
            {"version": 2}, {"version": 3}, None, "cor-000002")
        assert [v["version"] for v in message["correction_versions"]] == [1, 2, 3]
        assert "Lesson moves" not in str(one) + str(two)
        rows = _corrected(audits)
        assert [r["context"] for r in rows] == [
            {"authority": {"kind": "self", "ref": "trainer-1"}, "reason": {"text": "Wrong time"},
             "after": {"resource_type": "correction_record", "id": one["id"], "fields": ["body"]}},
            {"authority": {"kind": "self", "ref": "trainer-1"},
             "after": {"resource_type": "correction_record", "id": two["id"], "fields": ["body"]}}]
        assert [r["metadata"] for r in rows] == [{"version": 2, "reason_given": True},
                                                 {"version": 3, "reason_given": False}]
    on_mongo(scenario)


@pytest.mark.parametrize("value", [None, "audit_context", "correction_record_message",
                                   "audit_context,correction_record_dose"])
def test_with_either_switch_off_a_correction_is_as_before_with_no_record_and_no_transaction(on_mongo, monkeypatch,
                                                                                             value):
    """The lead's point 5: with either switch off the kind behaves exactly as today. No session is even opened."""
    _features(monkeypatch, value)

    async def scenario(db, as_, seed, audits):
        def no_sessions(*args, **kwargs):
            raise AssertionError("a session was opened")
        monkeypatch.setattr(type(db.client), "start_session", no_sessions)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        r = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert r.status_code == 200, r.text
        assert r.json()["correction_version"] == 2
        assert await db[corrections.COLLECTION].count_documents({}) == 0
        [row] = _corrected(audits)
        assert "context" not in row and row["metadata"] == {"version": 2, "reason_given": True}   # the call as before
    on_mongo(scenario)


def test_a_retried_request_replays_and_writes_no_second_record(on_mongo, monkeypatch):
    _features(monkeypatch, BOTH)

    async def scenario(db, as_, seed, audits):
        await corrections.ensure_indexes(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        first = await correct(as_("trainer-1"), mid, reason="Wrong time")
        again = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert (first.status_code, again.status_code) == (200, 200)
        assert again.json()["correction_version"] == 2
        assert len(await _records(db)) == 1 and len(_corrected(audits)) == 1
        # The same request id for other wording is refused, as before, and writes nothing.
        reused = await correct(as_("trainer-1"), mid, body="Something else.", reason="Wrong time")
        assert reused.status_code == 409 and len(await _records(db)) == 1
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
        assert r.status_code == 503 and r.json()["detail"]["code"] == "correction_record_invalid"
        assert await db.messages.find_one({"id": mid}, {"_id": 0}) == before
        assert await db[corrections.COLLECTION].count_documents({}) == 0 and not _corrected(audits)
    on_mongo(scenario)


def test_a_record_the_store_refuses_takes_the_new_wording_with_it(on_mongo, monkeypatch):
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


def test_a_message_changed_meanwhile_is_refused_and_writes_no_record(on_mongo, monkeypatch):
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


def test_a_write_conflict_is_tried_again_and_the_correction_lands_once(on_mongo, monkeypatch):
    _features(monkeypatch, BOTH)
    real = corrections.write
    tries = []

    async def conflicted_once(db, row, *, session=None):
        tries.append(row["id"])
        if len(tries) == 1:
            error = PyMongoError("synthetic write conflict")
            error._add_error_label("TransientTransactionError")
            raise error
        return await real(db, row, session=session)
    monkeypatch.setattr(corrections, "write", conflicted_once)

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


def _lose_the_commits_answer(monkeypatch, *, committed):
    """The first commit's answer is lost: after it committed, or before."""
    from motor.motor_asyncio import AsyncIOMotorClientSession
    real_commit = AsyncIOMotorClientSession.commit_transaction
    lost = []

    async def commit(self, *args, **kwargs):
        if lost:
            return await real_commit(self, *args, **kwargs)
        lost.append(True)
        if committed:
            await real_commit(self, *args, **kwargs)
        error = PyMongoError("synthetic: the commit's answer was lost")
        error._add_error_label("UnknownTransactionCommitResult")
        raise error
    monkeypatch.setattr(AsyncIOMotorClientSession, "commit_transaction", commit)


def test_a_commit_whose_answer_is_lost_is_read_back_and_answered_when_it_landed(on_mongo, monkeypatch):
    """As a send with files does (core/provider_messaging): the store is read. The correction landed, so it is
    answered as made, with its audit row, and nothing is made twice."""
    _features(monkeypatch, BOTH)
    _lose_the_commits_answer(monkeypatch, committed=True)

    async def scenario(db, as_, seed, audits):
        await corrections.ensure_indexes(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        r = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert r.status_code == 200, r.text
        assert r.json()["correction_version"] == 2
        assert len(await _records(db)) == 1 and len(_corrected(audits)) == 1
    on_mongo(scenario)


def test_a_commit_whose_answer_is_lost_and_did_not_land_asks_for_the_same_request_again(on_mongo, monkeypatch):
    _features(monkeypatch, BOTH)
    _lose_the_commits_answer(monkeypatch, committed=False)

    async def scenario(db, as_, seed, audits):
        await corrections.ensure_indexes(db)
        mid = await compose(db, seed, "trainer-1", to_user_id="owner-1")
        r = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert r.status_code == 503
        assert r.json()["detail"] == {
            "code": "message_correction_unconfirmed",
            "message": "The correction may not have been saved. Send it again: a correction that was saved isn't "
                       "made twice."}
        assert await db[corrections.COLLECTION].count_documents({}) == 0 and not _corrected(audits)
        again = await correct(as_("trainer-1"), mid, reason="Wrong time")
        assert again.status_code == 200 and again.json()["correction_version"] == 2
        assert len(await _records(db)) == 1 and len(_corrected(audits)) == 1
    on_mongo(scenario)

"""FF-43-R004 PR 3c: a care-task outcome correction writes its common correction record (core/corrections.py), the
second kind to move onto it (the owner's answers, 20 Dec, #1672 7880560922, answer 3).

With ``IDENTITY_FEATURES=audit_context,correction_record_care_task_outcome`` on, the record is written right after the
correction's claim row (``task_outcome_corrections``) and before the change. Its ``before``, ``after`` and ``reason``
are copied from the claim, so a resend with another reason still replays, as today. Its retry key is the claim's key:
a resume finds it stored and writes no second one, so a correction is never applied without its record. A record that
can't be stored refuses the attempt (503) before the change, and the claim stays applying for a resend. A correction
that ends in conflict never changed the outcome, so its record goes. The audit row names the record, and is written
under the id the record names (``audit_action_id``). With either switch off, a correction is exactly as before.

Real MongoDB, through the real routes, behind ``CARE_TASK_OUTCOMES_ENABLED`` (test_care_task_corrections.py's world).
"""
import asyncio
import copy
import uuid

import httpx
import pytest
from bson import ObjectId
from fastapi import FastAPI
from pymongo.errors import PyMongoError

from core import audit, corrections
from core import care_task_outcomes as outcomes
from core.mongo import mongo_client_kwargs
from routes.care_task_corrections import build_router as build_corrections_router
from task_engine import CompleteBody, TaskEngine

from .test_community_help import GROOM, MANAGER, TRAINER, _seeded_db, _user

KIND = "care_task_outcome"
BOTH = "audit_context,correction_record_care_task_outcome"
# The real audit.record, taken before a test replaces it, to store each row in the test's own database.
REAL_AUDIT_RECORD = audit.record


def _features(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    else:
        monkeypatch.setenv("IDENTITY_FEATURES", value)


@pytest.fixture
def world(mongo_url, _require_mongo, monkeypatch):
    """test_care_task_corrections.py's seeded barn, in a database of its own, with the correction route mounted. Every
    audit call is kept (``calls``) and its row stored in that database through the real audit.record."""
    monkeypatch.setenv(outcomes.ENV, "1")
    from motor.motor_asyncio import AsyncIOMotorClient

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_care_task_records_" + uuid.uuid4().hex]
            calls = []

            async def keep(**kwargs):
                calls.append(kwargs)
                await REAL_AUDIT_RECORD(**{"_db": db, **kwargs})
            monkeypatch.setattr(audit, "record", keep)
            try:
                seeded = object.__getattribute__(_seeded_db(), "_colls")
                for name, coll in seeded.items():
                    if coll.rows:
                        await db[name].insert_many(copy.deepcopy(coll.rows))
                await outcomes.ensure_claim_index(db, strict=True)
                await corrections.ensure_indexes(db)
                acting = {"user": None}

                async def current():
                    return dict(acting["user"])
                app = FastAPI()
                app.include_router(build_corrections_router(db=db, get_current_user=current), prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    def as_(user):
                        acting["user"] = user
                        return api
                    await scenario(db, as_, calls)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


async def _complete(db, task_id, ccid, outcome="done", user=GROOM, **body):
    done = await TaskEngine(db).complete_task(
        task_id, CompleteBody(client_completion_id=ccid, outcome=outcome, **body), user)
    return done["completion"]["id"]


async def _correct(api, task_id, completion_id, outcome, reason="Recorded the wrong outcome", ccid="fix-000001"):
    return await api.post(f"/api/tasks/{task_id}/outcome-corrections", json={
        "client_correction_id": ccid, "completion_id": completion_id, "outcome": outcome, "reason": reason})


async def _records(db):
    return await db[corrections.COLLECTION].find({}, {"_id": 0}).sort("at", 1).to_list(None)


async def _audit_rows(db):
    return await db.audit_log.find({"action": "care.task_outcome.corrected"}).sort("ts", 1).to_list(None)


async def _claim(db):
    [row] = await db[outcomes.CORRECTIONS].find({}).to_list(None)
    return row


async def _completion(db, cid):
    return await db.task_completions.find_one({"id": cid}, {"_id": 0})


class _Raised:
    """What a test reads when the app raised instead of answering."""
    status_code = None


async def _answered(call):
    try:
        return await call
    except Exception:
        return _Raised()


def test_with_both_switches_on_a_correction_writes_its_record_from_the_claim_and_each_names_the_other(world,
                                                                                                      monkeypatch):
    _features(monkeypatch, BOTH)

    async def scenario(db, as_, calls):
        cid = await _complete(db, "task-feed", "groom-done-1", "done", notes="Fed")
        r = await _correct(as_(GROOM), "task-feed", cid, "partial", reason="  Only half the hay  ")
        assert r.status_code == 200, r.text
        claim = await _claim(db)
        [record] = await _records(db)
        assert record == {
            "id": record["id"], "kind": KIND,
            "target": {"resource_type": "task_completion", "id": cid, "barn_id": "barn-1"},
            "fields": ["outcome", outcomes.PROGRESS_FIELD],
            "before": {"outcome": "done", outcomes.PROGRESS_FIELD: False},
            "after": {"outcome": "partial", outcomes.PROGRESS_FIELD: True},
            "reason": {"text": "Only half the hay"},
            "operator": {"user_id": "groom-1", "role": "groom", "platform_role": None},
            "authority": {"kind": "self", "ref": "groom-1"}, "at": record["at"], "correlation_id": None,
            "retry_key": claim["_id"], "audit_action_id": outcomes.audit_row_id(claim["_id"])}
        # Copied from the claim, which is as before: the same before, after and reason.
        assert (record["before"], record["after"], record["reason"]["text"]) == (
            claim["before"], claim["after"], claim["reason"])
        assert (await _completion(db, cid))["outcome"] == "partial"
        # The audit row is written after the change, under the id the record names, and names the record.
        [row] = await _audit_rows(db)
        assert row["id"] == record["audit_action_id"] and row["_id"] == ObjectId(record["audit_action_id"])
        assert row["context"] == {
            "operator": {"user_id": "groom-1", "role": "groom", "platform_role": None},
            "authority": {"kind": "self", "ref": "groom-1"},
            "after": {"resource_type": "correction_record", "id": record["id"],
                      "fields": ["outcome", outcomes.PROGRESS_FIELD]}}
        assert row["metadata"] == {"task_id": "task-feed", "correction_id": claim["_id"], "before": "done",
                                   "after": "partial"}
        assert "Only half the hay" not in str(row)   # the reason stays in the claim and the record
    world(scenario)


@pytest.mark.parametrize("value", [None, "audit_context", "correction_record_care_task_outcome",
                                   "audit_context,correction_record_message"])
def test_with_either_switch_off_a_correction_is_as_before_with_no_record(world, monkeypatch, value):
    """The lead's point 5: with either switch off the kind behaves exactly as today. No record is read or written,
    and the audit call is the one made before (no context, no row id)."""
    _features(monkeypatch, value)

    async def scenario(db, as_, calls):
        cid = await _complete(db, "task-feed", "groom-done-1", "done")
        from motor.motor_asyncio import AsyncIOMotorCollection
        touched, real_find, real_insert = [], AsyncIOMotorCollection.find_one, AsyncIOMotorCollection.insert_one

        def find_one(self, *args, **kwargs):
            touched.append(self.name)
            return real_find(self, *args, **kwargs)

        def insert_one(self, *args, **kwargs):
            touched.append(self.name)
            return real_insert(self, *args, **kwargs)
        monkeypatch.setattr(AsyncIOMotorCollection, "find_one", find_one)
        monkeypatch.setattr(AsyncIOMotorCollection, "insert_one", insert_one)
        r = await _correct(as_(GROOM), "task-feed", cid, "skipped", reason="Horse was at the vet clinic")
        again = await _correct(as_(GROOM), "task-feed", cid, "skipped", reason="Horse was at the vet clinic")
        assert (r.status_code, again.status_code) == (200, 200), r.text
        assert r.json()["task_status"] == "skipped" and again.json()["replayed"] is True
        assert corrections.COLLECTION not in touched
        assert await db[corrections.COLLECTION].count_documents({}) == 0
        [call] = [c for c in calls if c["action"] == "care.task_outcome.corrected"]
        assert call["context"] is None and call["row_id"] is None
        [row] = await _audit_rows(db)
        assert "context" not in row and len(row["id"]) == 36 and str(row["_id"]) != row["id"]
    world(scenario)


def test_a_resend_replays_with_one_record_and_one_audit_row_even_with_another_reason(world, monkeypatch):
    """The owner's answer 3: the record copies the claim's reason, so a resend with another reason still replays, as
    today, and the record keeps the first."""
    _features(monkeypatch, BOTH)

    async def scenario(db, as_, calls):
        cid = await _complete(db, "task-feed", "groom-done-1", "done")
        first = await _correct(as_(GROOM), "task-feed", cid, "issue", reason="Water trough cracked")
        again = await _correct(as_(GROOM), "task-feed", cid, "issue", reason="Trough was leaking")
        assert (first.status_code, again.status_code) == (200, 200) and again.json()["replayed"] is True
        [record] = await _records(db)
        assert record["reason"] == {"text": "Water trough cracked"}
        assert [row["id"] for row in await _audit_rows(db)] == [record["audit_action_id"]]
        reused = await _correct(as_(GROOM), "task-feed", cid, "skipped", reason="Changed my mind")
        assert reused.status_code == 409 and reused.json()["detail"]["code"] == "care_correction_operation_reused"
        assert len(await _records(db)) == 1
    world(scenario)


@pytest.mark.parametrize("who, authority", [
    (GROOM, {"kind": "self", "ref": "groom-1"}),
    (MANAGER, {"kind": "barn_role", "ref": "barn_manager"}),
    (TRAINER, {"kind": "barn_role", "ref": "trainer"}),
])
def test_the_record_names_what_allowed_the_correction(world, monkeypatch, who, authority):
    """The person who recorded it corrects their own (``self``); barn management or a trainer, by their role."""
    _features(monkeypatch, BOTH)

    async def scenario(db, as_, calls):
        cid = await _complete(db, "task-feed", "groom-done-1", "done")
        r = await _correct(as_(who), "task-feed", cid, "skipped", reason="Horse was at the vet clinic")
        assert r.status_code == 200, r.text
        [record] = await _records(db)
        assert record["authority"] == authority and record["operator"]["user_id"] == who["id"]
        [row] = await _audit_rows(db)
        assert row["context"]["authority"] == authority
    world(scenario)


def test_a_dose_is_allowed_by_management_or_by_its_recorder_within_the_day():
    """Founder C59 (core/dose_corrections): on a medication task a trainer is not management. The authority follows the
    same rule as the check: management by role, else the recorder's own."""
    med = {"category": outcomes.MEDICATION_CATEGORY}
    feed = {"category": "feed"}
    assert outcomes._authority(med, MANAGER, is_lead=True) == {"kind": "barn_role", "ref": "barn_manager"}
    assert outcomes._authority(med, TRAINER, is_lead=True) == {"kind": "self", "ref": "trainer-1"}
    assert outcomes._authority(med, GROOM, is_lead=False) == {"kind": "self", "ref": "groom-1"}
    assert outcomes._authority(feed, TRAINER, is_lead=True) == {"kind": "barn_role", "ref": "trainer"}
    assert outcomes._authority(feed, GROOM, is_lead=False) == {"kind": "self", "ref": "groom-1"}
    admin = _user("admin-9", "Admin")
    assert outcomes._authority(med, admin, is_lead=True) == {"kind": "barn_role", "ref": "admin"}


def test_a_record_the_store_refuses_refuses_the_attempt_before_the_change_and_a_resend_writes_both(world,
                                                                                                    monkeypatch):
    """Proposal point 5, the first failure: the claim is stored and the record isn't. The attempt answers 503 and
    changes nothing; the claim stays applying, and a resend resumes it and writes both."""
    _features(monkeypatch, BOTH)
    real_insert = corrections._insert
    tries = []

    async def store_fails_once(db, row, session):
        tries.append(row["id"])
        if len(tries) == 1:
            raise corrections.CorrectionRecordUnavailable()
        return await real_insert(db, row, session)
    monkeypatch.setattr(corrections, "_insert", store_fails_once)

    async def scenario(db, as_, calls):
        cid = await _complete(db, "task-feed", "groom-done-1", "done")
        before = await _completion(db, cid)
        r = await _correct(as_(GROOM), "task-feed", cid, "skipped", reason="Horse was at the vet clinic")
        assert r.status_code == 503 and r.json()["detail"]["code"] == "correction_record_unavailable"
        assert await _completion(db, cid) == before
        assert (await _claim(db))["state"] == "applying"
        assert await db[corrections.COLLECTION].count_documents({}) == 0 and not await _audit_rows(db)
        again = await _correct(as_(GROOM), "task-feed", cid, "skipped", reason="Horse was at the vet clinic")
        assert again.status_code == 200, again.text
        assert (await _completion(db, cid))["outcome"] == "skipped" and (await _claim(db))["state"] == "applied"
        [record] = await _records(db)
        assert [row["id"] for row in await _audit_rows(db)] == [record["audit_action_id"]]
        assert len(tries) == 2
    world(scenario)


def test_a_record_stored_before_a_change_that_failed_is_kept_and_a_resend_finishes_the_change(world, monkeypatch):
    """Proposal point 5, the second failure: the record is stored and the change isn't. The claim stays applying, and
    a resend finishes the change with the same record: never a second one."""
    _features(monkeypatch, BOTH)
    real_settle = outcomes._settle_status
    calls_made = []

    async def dies_once(*args, **kwargs):
        calls_made.append(True)
        if len(calls_made) == 1:
            raise RuntimeError("process died")
        return await real_settle(*args, **kwargs)
    monkeypatch.setattr(outcomes, "_settle_status", dies_once)

    async def scenario(db, as_, calls):
        cid = await _complete(db, "task-feed", "groom-done-1", "done")
        r = await _answered(_correct(as_(GROOM), "task-feed", cid, "partial", reason="Only half the hay"))
        assert r.status_code != 200
        assert (await _claim(db))["state"] == "applying"
        [record] = await _records(db)   # it describes a correction still applying
        again = await _correct(as_(GROOM), "task-feed", cid, "partial", reason="Only half the hay")
        assert again.status_code == 200 and (await _claim(db))["state"] == "applied"
        assert await _records(db) == [record]
        assert [row["id"] for row in await _audit_rows(db)] == [record["audit_action_id"]]
    world(scenario)


def test_a_correction_that_ends_in_conflict_takes_its_record_with_it(world, monkeypatch):
    """The record is written before the change. When the outcome changed meanwhile, the correction never applies (409)
    and the claim says so: its record goes, so no record describes a correction that didn't happen."""
    _features(monkeypatch, BOTH)
    real_write = corrections.write

    async def someone_else_changes_it(db, row, **kwargs):
        stored = await real_write(db, row, **kwargs)
        await db.task_completions.update_one({"id": row["target"]["id"]}, {"$set": {"outcome": "refused"}})
        return stored
    monkeypatch.setattr(corrections, "write", someone_else_changes_it)

    async def scenario(db, as_, calls):
        cid = await _complete(db, "task-feed", "groom-done-1", "done")
        r = await _correct(as_(GROOM), "task-feed", cid, "skipped", reason="Horse was at the vet clinic")
        assert r.status_code == 409 and r.json()["detail"]["code"] == "care_correction_conflict"
        assert (await _claim(db))["state"] == "conflict"
        assert await db[corrections.COLLECTION].count_documents({}) == 0 and not await _audit_rows(db)
    world(scenario)


def test_two_attempts_of_one_correction_at_once_store_one_record(world, monkeypatch):
    """Its retry key is the claim's key: two attempts that both find no record write one between them."""
    _features(monkeypatch, BOTH)

    async def scenario(db, as_, calls):
        cid = await _complete(db, "task-feed", "groom-done-1", "done")
        task = await db.tasks.find_one({"id": "task-feed"}, {"_id": 0})
        key = outcomes.correction_key("task-feed", "barn-1", "groom-1", "fix-000001")
        row = {"id": key, "task_id": "task-feed", "barn_id": "barn-1", "completion_id": cid,
               "before": {"outcome": "done", outcomes.PROGRESS_FIELD: False},
               "after": {"outcome": "skipped", outcomes.PROGRESS_FIELD: False}, "reason": "Horse was away"}
        await asyncio.gather(outcomes._record_the_claim(db, task, row, GROOM, False),
                             outcomes._record_the_claim(db, task, row, GROOM, False))
        [record] = await _records(db)
        assert record["retry_key"] == key and record["audit_action_id"] == outcomes.audit_row_id(key)
    world(scenario)


def test_a_correction_applied_with_a_switch_off_replays_with_both_on_and_writes_nothing_more(world, monkeypatch):
    _features(monkeypatch, "audit_context")

    async def scenario(db, as_, calls):
        cid = await _complete(db, "task-feed", "groom-done-1", "done")
        first = await _correct(as_(GROOM), "task-feed", cid, "skipped", reason="Horse was at the vet clinic")
        assert first.status_code == 200, first.text
        _features(monkeypatch, BOTH)
        again = await _answered(_correct(as_(GROOM), "task-feed", cid, "skipped",
                                         reason="Horse was at the vet clinic"))
        assert again.status_code == 200 and again.json()["replayed"] is True
        assert await db[corrections.COLLECTION].count_documents({}) == 0 and len(await _audit_rows(db)) == 1
    world(scenario)


def test_the_audit_row_id_is_an_objectid_s_text_from_the_claim_s_key():
    key = outcomes.correction_key("task-feed", "barn-1", "groom-1", "fix-000001")
    given = outcomes.audit_row_id(key)
    assert given == outcomes.audit_row_id(key) and str(ObjectId(given)) == given
    assert given != outcomes.audit_row_id(outcomes.correction_key("task-feed", "barn-1", "groom-1", "fix-000002"))


def test_a_record_that_cannot_be_made_refuses_the_correction_before_the_change(world, monkeypatch):
    _features(monkeypatch, BOTH)

    def refuse(**kwargs):
        raise corrections.CorrectionRecordInvalid("synthetic: the record is incomplete")
    monkeypatch.setattr(corrections, "build", refuse)

    async def scenario(db, as_, calls):
        cid = await _complete(db, "task-feed", "groom-done-1", "done")
        before = await _completion(db, cid)
        r = await _correct(as_(GROOM), "task-feed", cid, "skipped", reason="Horse was at the vet clinic")
        assert r.status_code == 503 and r.json()["detail"]["code"] == "correction_record_invalid"
        assert await _completion(db, cid) == before and (await _claim(db))["state"] == "applying"
        assert not await _audit_rows(db)
    world(scenario)


def test_a_store_that_cannot_be_read_for_the_record_refuses_the_attempt(world, monkeypatch):
    """The attempt reads for the claim's record before writing one; a read that fails refuses the attempt, as a store
    refusal does, and changes nothing."""
    _features(monkeypatch, BOTH)

    async def scenario(db, as_, calls):
        cid = await _complete(db, "task-feed", "groom-done-1", "done")
        before = await _completion(db, cid)
        from motor.motor_asyncio import AsyncIOMotorCollection
        real_find = AsyncIOMotorCollection.find_one

        def find_one(self, *args, **kwargs):
            if self.name == corrections.COLLECTION:
                raise PyMongoError("synthetic: the store can't be read")
            return real_find(self, *args, **kwargs)
        monkeypatch.setattr(AsyncIOMotorCollection, "find_one", find_one)
        r = await _answered(_correct(as_(GROOM), "task-feed", cid, "skipped", reason="Horse was at the vet clinic"))
        assert r.status_code == 503 and r.json()["detail"]["code"] == "correction_record_unavailable"
        monkeypatch.setattr(AsyncIOMotorCollection, "find_one", real_find)
        assert await _completion(db, cid) == before and (await _claim(db))["state"] == "applying"
    world(scenario)

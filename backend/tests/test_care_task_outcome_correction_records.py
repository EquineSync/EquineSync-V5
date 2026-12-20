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
        # Copied from the claim: the same before, after and reason, and the correction's own time.
        assert (record["before"], record["after"], record["reason"]["text"], record["at"]) == (
            claim["before"], claim["after"], claim["reason"], claim["corrected_at"])
        # The claim keeps what allowed it, for a resend; no answer shows it.
        assert claim[outcomes.RECORD_BASIS] == {"authority": {"kind": "self", "ref": "groom-1"}, "role": "groom",
                                                "platform_role": None}
        assert outcomes.RECORD_BASIS not in r.json()["correction"]
        listed = await as_(GROOM).get("/api/tasks/task-feed/outcome-corrections")
        assert [outcomes.RECORD_BASIS in item for item in listed.json()["items"]] == [False]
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
        built = []
        monkeypatch.setattr(corrections, "build", lambda **kwargs: built.append(kwargs))
        r = await _correct(as_(GROOM), "task-feed", cid, "skipped", reason="Horse was at the vet clinic")
        again = await _correct(as_(GROOM), "task-feed", cid, "skipped", reason="Horse was at the vet clinic")
        assert (r.status_code, again.status_code) == (200, 200), r.text
        assert r.json()["task_status"] == "skipped" and again.json()["replayed"] is True
        assert corrections.COLLECTION not in touched and built == []
        assert outcomes.RECORD_BASIS not in await _claim(db)   # the claim row as before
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
        again = await _correct(as_(GROOM), "task-feed", cid, "skipped", reason="Horse was at the vet clinic")
        assert again.status_code == 409 and await db[corrections.COLLECTION].count_documents({}) == 0
    world(scenario)


def test_a_correction_that_meets_another_closing_outcome_takes_its_record_with_it(world, monkeypatch):
    """The other conflict: a partial corrected to done while another outcome closed the task meanwhile meets the
    one-closing-completion index (409 ``care_correction_task_closed``), and its record goes."""
    _features(monkeypatch, BOTH)
    real_write = corrections.write

    async def another_closes_it(db, row, **kwargs):
        stored = await real_write(db, row, **kwargs)
        await db.task_completions.insert_one({
            "id": "c-other", "task_id": "task-feed", "barn_id": "barn-1", "tenant_id": "default", "outcome": "done",
            "completed_by_user_id": "manager-1", "voided": False, outcomes.CLAIM_FIELD: "task-feed"})
        return stored
    monkeypatch.setattr(corrections, "write", another_closes_it)

    async def scenario(db, as_, calls):
        pid = await _complete(db, "task-feed", "groom-partial-1", "partial", notes="Half")
        r = await _correct(as_(GROOM), "task-feed", pid, "done", reason="It was all done")
        assert r.status_code == 409 and r.json()["detail"]["code"] == "care_correction_task_closed"
        assert (await _claim(db))["state"] == "conflict"
        assert await db[corrections.COLLECTION].count_documents({}) == 0
    world(scenario)


@pytest.mark.parametrize("value", [None, "audit_context"])
def test_with_a_switch_off_a_conflict_reads_and_removes_no_record(world, monkeypatch, value):
    _features(monkeypatch, value)
    real_record = outcomes._record_the_claim

    async def someone_else_changes_it(db, task, row, user, is_lead):
        await real_record(db, task, row, user, is_lead)
        await db.task_completions.update_one({"id": row["completion_id"]}, {"$set": {"outcome": "refused"}})
    monkeypatch.setattr(outcomes, "_record_the_claim", someone_else_changes_it)

    async def scenario(db, as_, calls):
        cid = await _complete(db, "task-feed", "groom-done-1", "done")
        from motor.motor_asyncio import AsyncIOMotorCollection
        touched, real_delete = [], AsyncIOMotorCollection.delete_one

        def delete_one(self, *args, **kwargs):
            touched.append(self.name)
            return real_delete(self, *args, **kwargs)
        monkeypatch.setattr(AsyncIOMotorCollection, "delete_one", delete_one)
        r = await _correct(as_(GROOM), "task-feed", cid, "skipped", reason="Horse was at the vet clinic")
        assert r.status_code == 409 and corrections.COLLECTION not in touched
    world(scenario)


def test_each_correction_of_one_completion_writes_its_own_record(world, monkeypatch):
    _features(monkeypatch, BOTH)

    async def scenario(db, as_, calls):
        cid = await _complete(db, "task-feed", "groom-done-1", "done")
        first = await _correct(as_(GROOM), "task-feed", cid, "skipped", reason="Horse was at the vet clinic")
        second = await _correct(as_(MANAGER), "task-feed", cid, "done", reason="Vet visit was the day before",
                                ccid="fix-000002")
        assert (first.status_code, second.status_code) == (200, 200), second.text
        records = await _records(db)
        assert [(r["before"]["outcome"], r["after"]["outcome"]) for r in records] == [("done", "skipped"),
                                                                                      ("skipped", "done")]
        assert len({r["retry_key"] for r in records}) == 2
        assert [row["id"] for row in await _audit_rows(db)] == [r["audit_action_id"] for r in records]
    world(scenario)


def test_a_resume_after_the_author_s_role_changed_finishes_with_the_first_record(world, monkeypatch):
    """The record is looked for before one is built: a resume by the same author, whose role changed meanwhile, finds
    the stored record and finishes the change, rather than building one that would differ from it."""
    _features(monkeypatch, BOTH)
    real_settle = outcomes._settle_status
    tries = []

    async def dies_once(*args, **kwargs):
        tries.append(True)
        if len(tries) == 1:
            raise RuntimeError("process died")
        return await real_settle(*args, **kwargs)
    monkeypatch.setattr(outcomes, "_settle_status", dies_once)

    async def scenario(db, as_, calls):
        cid = await _complete(db, "task-feed", "groom-done-1", "done")
        r = await _answered(_correct(as_(GROOM), "task-feed", cid, "skipped", reason="Horse was at the vet clinic"))
        assert r.status_code != 200
        [record] = await _records(db)
        promoted = {**GROOM, "role": "barn_manager"}
        again = await _correct(as_(promoted), "task-feed", cid, "skipped", reason="Horse was at the vet clinic")
        assert again.status_code == 200, again.text
        assert await _records(db) == [record] and record["operator"]["role"] == "groom"
    world(scenario)


def test_an_audit_row_written_twice_is_stored_once_under_the_id_its_record_names(world, monkeypatch):
    """The route audits before it marks the claim audited, so a failure between the two repeats the row; with the
    record on, the repeat is stored under the same id, once."""
    _features(monkeypatch, BOTH)
    real_mark = outcomes.mark_audited
    marks = []

    async def mark_fails_once(db, key):
        marks.append(key)
        if len(marks) == 1:
            raise RuntimeError("process died")
        return await real_mark(db, key)
    monkeypatch.setattr(outcomes, "mark_audited", mark_fails_once)

    async def scenario(db, as_, calls):
        cid = await _complete(db, "task-feed", "groom-done-1", "done")
        r = await _answered(_correct(as_(GROOM), "task-feed", cid, "skipped", reason="Horse was at the vet clinic"))
        assert r.status_code != 200
        again = await _correct(as_(GROOM), "task-feed", cid, "skipped", reason="Horse was at the vet clinic")
        assert again.status_code == 200 and again.json()["replayed"] is True
        [record] = await _records(db)
        assert len([c for c in calls if c["action"] == "care.task_outcome.corrected"]) == 2
        assert [row["id"] for row in await _audit_rows(db)] == [record["audit_action_id"]]
    world(scenario)


def test_a_record_that_cannot_be_read_for_the_audit_row_leaves_the_row_under_its_id(world, monkeypatch):
    """The change is made; the audit row's read of the record fails. The row is still written, under the id the record
    names, without the context that would name it, and the correction is answered as made."""
    _features(monkeypatch, BOTH)

    async def scenario(db, as_, calls):
        cid = await _complete(db, "task-feed", "groom-done-1", "done")
        from motor.motor_asyncio import AsyncIOMotorCollection
        real_find, reads = AsyncIOMotorCollection.find_one, []

        def find_one(self, *args, **kwargs):
            if self.name == corrections.COLLECTION:
                reads.append(True)
                if len(reads) == 2:   # the first is the attempt's own, before the change
                    raise PyMongoError("synthetic: the store can't be read")
            return real_find(self, *args, **kwargs)
        monkeypatch.setattr(AsyncIOMotorCollection, "find_one", find_one)
        r = await _correct(as_(GROOM), "task-feed", cid, "skipped", reason="Horse was at the vet clinic")
        assert r.status_code == 200, r.text
        monkeypatch.setattr(AsyncIOMotorCollection, "find_one", real_find)
        [record] = await _records(db)
        [row] = await _audit_rows(db)
        assert row["id"] == record["audit_action_id"] and "context" not in row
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
        row["corrected_at"] = "2026-12-20T10:00:00+00:00"
        real_read, reads = outcomes._record_of, []

        async def both_miss(db_, row_):
            reads.append(True)
            return None if len(reads) <= 2 else await real_read(db_, row_)   # both attempts find none
        monkeypatch.setattr(outcomes, "_record_of", both_miss)
        real_first, firsts = corrections._first_of_retry, []

        async def first_of_retry(*args, **kwargs):
            firsts.append(True)
            return await real_first(*args, **kwargs)
        monkeypatch.setattr(corrections, "_first_of_retry", first_of_retry)
        await asyncio.gather(outcomes._record_the_claim(db, task, row, GROOM, False),
                             outcomes._record_the_claim(db, task, row, GROOM, False))
        [record] = await _records(db)
        assert record["retry_key"] == key and record["audit_action_id"] == outcomes.audit_row_id(key)
        assert firsts == [True]   # the second met the first's retry key and took it as its own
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


def test_a_resend_after_the_author_s_role_changed_records_the_check_that_passed(world, monkeypatch):
    """The claim keeps what allowed the correction when it was made. A trainer's first attempt stores the claim but not
    the record (503); the trainer is then a groom, and the resend's record still says a trainer was allowed by their
    role, as the check that passed did."""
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
        r = await _correct(as_(TRAINER), "task-feed", cid, "skipped", reason="Horse was at the vet clinic")
        assert r.status_code == 503
        demoted = {**TRAINER, "role": "groom"}
        again = await _correct(as_(demoted), "task-feed", cid, "skipped", reason="Horse was at the vet clinic")
        assert again.status_code == 200, again.text
        [record] = await _records(db)
        assert record["authority"] == {"kind": "barn_role", "ref": "trainer"}
        assert record["operator"] == {"user_id": "trainer-1", "role": "trainer", "platform_role": None}
    world(scenario)


def test_a_record_another_attempt_stored_meanwhile_is_taken_as_this_one_s(world, monkeypatch):
    """A claim made with a switch off carries no basis, so two attempts by one author whose role changed between them
    build different records under one retry key. The second meets the first's (409 retry key reused) and takes it as
    the claim's own record, since the key names this one correction."""
    _features(monkeypatch, BOTH)

    async def scenario(db, as_, calls):
        cid = await _complete(db, "task-feed", "groom-done-1", "done")
        task = await db.tasks.find_one({"id": "task-feed"}, {"_id": 0})
        key = outcomes.correction_key("task-feed", "barn-1", "groom-1", "fix-000001")
        row = {"id": key, "task_id": "task-feed", "barn_id": "barn-1", "completion_id": cid,
               "before": {"outcome": "done", outcomes.PROGRESS_FIELD: False},
               "after": {"outcome": "skipped", outcomes.PROGRESS_FIELD: False}, "reason": "Horse was away",
               "corrected_at": "2026-12-20T10:00:00+00:00"}
        await outcomes._record_the_claim(db, task, row, GROOM, False)
        real_read, reads = outcomes._record_of, []

        async def misses_once(db_, row_):
            reads.append(True)
            return None if len(reads) == 1 else await real_read(db_, row_)
        monkeypatch.setattr(outcomes, "_record_of", misses_once)
        await outcomes._record_the_claim(db, task, row, {**GROOM, "role": "barn_manager"}, True)
        [record] = await _records(db)
        assert record["operator"]["role"] == "groom"
    world(scenario)


def test_a_conflict_after_a_resend_applied_the_correction_keeps_its_record(world, monkeypatch):
    """An attempt that meets another closing outcome marks its claim conflicted only while it is still applying; when
    a resend of the same correction applied it meanwhile, the claim says applied and the record stays."""
    _features(monkeypatch, BOTH)
    real_write = corrections.write

    async def a_resend_finishes_it_then_another_closes(db, row, **kwargs):
        stored = await real_write(db, row, **kwargs)
        await db[outcomes.CORRECTIONS].update_one({"_id": row["retry_key"]}, {"$set": {"state": "applied"}})
        await db.task_completions.insert_one({
            "id": "c-other", "task_id": "task-feed", "barn_id": "barn-1", "tenant_id": "default", "outcome": "done",
            "completed_by_user_id": "manager-1", "voided": False, outcomes.CLAIM_FIELD: "task-feed"})
        return stored
    monkeypatch.setattr(corrections, "write", a_resend_finishes_it_then_another_closes)

    async def scenario(db, as_, calls):
        pid = await _complete(db, "task-feed", "groom-partial-1", "partial", notes="Half")
        r = await _correct(as_(GROOM), "task-feed", pid, "done", reason="It was all done")
        assert r.status_code == 409
        assert (await _claim(db))["state"] == "applied"
        assert await db[corrections.COLLECTION].count_documents({}) == 1
    world(scenario)


def test_a_conflicted_claim_whose_change_is_on_the_completion_keeps_its_record(world, monkeypatch):
    """The record goes only when the change isn't on the completion: one that is (a resend applied it) stays, even if
    the claim was marked conflicted."""
    _features(monkeypatch, BOTH)

    async def scenario(db, as_, calls):
        cid = await _complete(db, "task-feed", "groom-done-1", "done")
        key = outcomes.correction_key("task-feed", "barn-1", "groom-1", "fix-000001")
        row = {"id": key, "barn_id": "barn-1", "completion_id": cid}
        await db[corrections.COLLECTION].insert_one({"id": "cr-1", "kind": KIND, "retry_key": key,
                                                     "target": {"resource_type": "task_completion", "id": cid}})
        await db.task_completions.update_one({"id": cid}, {"$set": {"correction_ids": [key]}})
        await outcomes._forget_the_claim(db, row)
        assert await db[corrections.COLLECTION].count_documents({}) == 1
        await db.task_completions.update_one({"id": cid}, {"$set": {"correction_ids": []}})
        await outcomes._forget_the_claim(db, row)
        assert await db[corrections.COLLECTION].count_documents({}) == 0
    world(scenario)


@pytest.mark.parametrize("who, authority", [
    (MANAGER, {"kind": "barn_role", "ref": "barn_manager"}),
    (GROOM, {"kind": "self", "ref": "groom-1"}),
])
def test_a_dose_s_correction_through_the_route_names_what_allowed_it(world, monkeypatch, who, authority):
    """Founder C59 on a medication task: barn management at any time, or the person who recorded it within the day."""
    _features(monkeypatch, BOTH)

    async def scenario(db, as_, calls):
        from datetime import datetime, timezone
        await db.task_completions.insert_one({
            "id": "c-med", "task_id": "task-med", "barn_id": "barn-1", "tenant_id": "default", "outcome": "done",
            "completed_by_user_id": "groom-1", "server_received_at": datetime.now(timezone.utc).isoformat(),
            "voided": False})
        r = await _correct(as_(who), "task-med", "c-med", "skipped", reason="The dose was not given")
        assert r.status_code == 200, r.text
        [record] = await _records(db)
        assert record["authority"] == authority
        refused = await _correct(as_(TRAINER), "task-med", "c-med", "refused", reason="He would not take it",
                                 ccid="fix-000002")
        assert refused.status_code == 403 and len(await _records(db)) == 1
    world(scenario)

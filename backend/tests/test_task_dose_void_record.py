"""FF-43-R004, dose C: voiding a medication task's recorded dose writes its correction record (core/corrections.py, kind
``dose``), as the lead ruled on #1672 (8126432398, point 2; the owner's answers of 20 Dec, 7880560922, point 4).

With ``IDENTITY_FEATURES=audit_context,correction_record_dose`` on, ``POST /api/tasks/{id}/void`` on a dose writes, in
one transaction with the void itself:
- the record: target the task completion, ``fields: ["voided"]``, ``before: {voided: false}``,
  ``after: {voided: true}``,
  the void's required reason, and what allowed it (barn management by its role, else the recorder within the day);
- the void, as today.

All or none: a record the store won't take leaves the dose as it was and answers 503 with the dose correction's
"wasn't saved" words; a void that loses its race writes no record. With either switch off, a void is exactly as
before. Other care writes no record. Real MongoDB, through the real route (test_care_task_corrections.py's world).
"""
from __future__ import annotations

import asyncio
import copy
import uuid

import httpx
import pytest
from fastapi import FastAPI
from pymongo.errors import OperationFailure

import task_engine
from core import corrections, dose_corrections
from core import care_task_outcomes as outcomes
from core.mongo import mongo_client_kwargs
from task_engine import CompleteBody, TaskEngine

from .test_community_help import GROOM, MANAGER, _seeded_db, _user

BOTH = "audit_context,correction_record_dose"
GROOM_2 = _user("groom-2", "groom")


def _features(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    else:
        monkeypatch.setenv("IDENTITY_FEATURES", value)


@pytest.fixture
def world(mongo_url, _require_mongo, monkeypatch):
    """test_community_help.py's seeded barn, in a database of its own, with the task routes mounted."""
    monkeypatch.setenv(outcomes.ENV, "1")
    from motor.motor_asyncio import AsyncIOMotorClient

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_dose_void_records_" + uuid.uuid4().hex]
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
                app.include_router(task_engine.build_router(db, current), prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    def as_(user):
                        acting["user"] = user
                        return api
                    await scenario(db, as_)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


async def _dose(db, user=GROOM, task_id="task-med", ccid="dose-given-1"):
    done = await TaskEngine(db).complete_task(task_id, CompleteBody(client_completion_id=ccid, outcome="done"), user)
    return done["completion"]["id"]


async def _void(api, task_id="task-med", reason="Recorded on the wrong horse", **extra):
    """The answer, or what the app raised instead (status None), so each test fails on its own assert."""
    try:
        return await api.post(f"/api/tasks/{task_id}/void", json={"reason": reason, **extra})
    except Exception as error:   # noqa: BLE001
        return type("Raised", (), {"status_code": None, "error": error, "json": lambda self: {}, "text": repr(error)})()


async def _records(db):
    return await db[corrections.COLLECTION].find({}, {"_id": 0}).sort("at", 1).to_list(None)


async def _completion(db, cid):
    return await db.task_completions.find_one({"id": cid}, {"_id": 0})


def test_with_both_switches_on_a_dose_void_writes_its_record(world, monkeypatch):
    _features(monkeypatch, BOTH)

    async def scenario(db, as_):
        cid = await _dose(db)
        voided = await _void(as_(MANAGER))
        assert voided.status_code == 200, getattr(voided, "text", voided)
        assert (await _completion(db, cid)).get("voided") is True
        records = await _records(db)
        assert [r.get("kind") for r in records] == ["dose"]
        record = records[0]
        part = {k: record.get(k) for k in ("kind", "target", "fields", "before", "after", "reason", "authority")}
        assert part == {"kind": "dose", "target": {"resource_type": "task_completion", "id": cid,
                                                   "barn_id": (await _completion(db, cid))["barn_id"]},
                        "fields": ["voided"], "before": {"voided": False}, "after": {"voided": True},
                        "reason": {"text": "Recorded on the wrong horse"},
                        "authority": {"kind": "barn_role", "ref": "barn_manager"}}
        assert record["operator"]["user_id"] == MANAGER["id"]
    world(scenario)


def test_the_recorder_within_the_day_is_named_as_their_own_authority(world, monkeypatch):
    _features(monkeypatch, BOTH)

    async def scenario(db, as_):
        await _dose(db, user=GROOM)
        assert (await _void(as_(GROOM))).status_code == 200
        assert [r.get("authority") for r in await _records(db)] == [{"kind": "self", "ref": GROOM["id"]}]
    world(scenario)


@pytest.mark.parametrize("value", [None, "audit_context", "correction_record_dose"],
                         ids=["neither", "audit_context-only", "kind-only"])
def test_with_either_switch_off_a_dose_void_is_as_before_with_no_record(world, monkeypatch, value):
    _features(monkeypatch, value)

    async def scenario(db, as_):
        cid = await _dose(db)
        voided = await _void(as_(MANAGER))
        assert voided.status_code == 200, getattr(voided, "text", voided)
        stored = await _completion(db, cid)
        assert (stored.get("voided"), stored.get("voided_reason"), await _records(db)) == (
            True, "Recorded on the wrong horse", [])
    world(scenario)


def test_a_record_the_store_refuses_leaves_the_dose_as_it_was(world, monkeypatch):
    _features(monkeypatch, BOTH)

    async def refuse(db, row, session):
        raise OperationFailure("synthetic store refusal", code=112)   # a write conflict, inside the transaction
    monkeypatch.setattr(corrections, "_insert", refuse)

    async def scenario(db, as_):
        cid = await _dose(db)
        refused = await _void(as_(MANAGER))
        stored = await _completion(db, cid)
        assert (refused.status_code, bool(stored.get("voided")), await _records(db)) == (503, False, [])
        assert refused.json()["detail"] == dose_corrections.NOT_SAVED
    world(scenario)


def test_a_void_that_loses_its_race_writes_no_record(world, monkeypatch, mongo_url):
    """Another void lands between this void's read and its write: this one changes nothing and records nothing."""
    _features(monkeypatch, BOTH)
    from pymongo import MongoClient
    other = MongoClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
    real_reason = dose_corrections.require_reason

    def then_voided_elsewhere(value):   # runs after the read, before the write
        reason = real_reason(value)
        other[seen["db"]].task_completions.update_one({"id": seen["cid"]}, {"$set": {"voided": True}})
        return reason
    seen = {}
    monkeypatch.setattr(dose_corrections, "require_reason", then_voided_elsewhere)

    async def scenario(db, as_):
        seen.update(db=db.name, cid=await _dose(db))
        raced = await _void(as_(MANAGER))
        assert (raced.status_code, raced.json().get("detail", {}).get("code"), await _records(db)) == (
            409, "care_dose_record_changed", [])
    try:
        world(scenario)
    finally:
        other.close()


def test_a_second_void_of_the_same_dose_writes_no_second_record(world, monkeypatch):
    _features(monkeypatch, BOTH)

    async def scenario(db, as_):
        await _dose(db)
        assert (await _void(as_(MANAGER))).status_code == 200
        again = await _void(as_(MANAGER))
        assert (again.status_code, len(await _records(db))) == (404, 1)
    world(scenario)


def test_someone_who_may_not_void_the_dose_writes_nothing(world, monkeypatch):
    _features(monkeypatch, BOTH)

    async def scenario(db, as_):
        cid = await _dose(db, user=GROOM)
        refused = await _void(as_(GROOM_2))
        assert (refused.status_code, bool((await _completion(db, cid)).get("voided")), await _records(db)) == (
            403, False, [])
    world(scenario)


def test_other_care_writes_no_record(world, monkeypatch):
    _features(monkeypatch, BOTH)

    async def scenario(db, as_):
        body = CompleteBody(client_completion_id="vet-done-1", outcome="done")
        done = await TaskEngine(db).complete_task("task-vet", body, GROOM)
        voided = await _void(as_(MANAGER), task_id="task-vet")
        assert voided.status_code == 200, getattr(voided, "text", voided)
        assert ((await _completion(db, done["completion"]["id"])).get("voided"), await _records(db)) == (True, [])
    world(scenario)


def test_a_record_that_cannot_be_made_refuses_the_void_before_anything_is_written(world, monkeypatch):
    _features(monkeypatch, BOTH)
    monkeypatch.setattr(dose_corrections, "authority", lambda user, recorded_by: {"kind": "unknown", "ref": "x"})

    async def scenario(db, as_):
        cid = await _dose(db)
        refused = await _void(as_(MANAGER))
        stored = await _completion(db, cid)
        assert (refused.status_code, bool(stored.get("voided")), await _records(db)) == (503, False, [])
        assert refused.json()["detail"]["code"] == "correction_record_invalid"
    world(scenario)

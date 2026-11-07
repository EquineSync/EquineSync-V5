"""FF-10-R002 under real concurrency, and on the rows already in a database. The one-event tests force the race by hand;
these press Given at the same moment, through the engine and a real MongoDB, and build the indexes over old duplicates."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone

import pytest
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorCollection
from pymongo.errors import OperationFailure

from core import care_task_outcomes as outcomes
from core.auth import create_token
from task_engine import CompleteBody, SkipBody, TaskEngine

BARN = "barn_dose_race"
TIME = "2026-11-07T08:00:00+00:00"


def _iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _user(uid: str):
    return {"id": uid, "full_name": uid.title(), "role": "barn_manager", "barn_id": BARN}


def _headers(db, uid: str):
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": "barn_manager",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "created_at": _iso()})
    return {"Authorization": f"Bearer {create_token(uid, 'barn_manager', BARN)}"}


def _task(db, task_id, category="medication"):
    db.tasks.insert_one({"id": task_id, "tenant_id": "default", "barn_id": BARN, "title": "Bute", "category": category,
                         "status": "scheduled", "scheduled_at": TIME, "linked_horse_ids": ["h_race"],
                         "priority": "normal", "created_at": _iso(), "updated_at": _iso()})


def _live(db, task_id):
    return list(db.task_completions.find({"task_id": task_id, "voided": {"$ne": True}}))


def _drop(collection, name):
    try:
        collection.drop_index(name)
    except OperationFailure:
        pass


@pytest.fixture
def world(app_database, monkeypatch):
    monkeypatch.delenv(outcomes.ENV, raising=False)
    outcomes._claim_index_ready.clear()
    outcomes._med_occurrence_index_ready.clear()
    _drop(app_database.task_completions, outcomes.CLAIM_INDEX)
    _drop(app_database.medication_logs, outcomes.MED_OCCURRENCE_INDEX)
    app_database.barns.insert_one({"id": BARN, "name": "Race Barn", "status": "active"})
    app_database.horses.insert_one({"id": "h_race", "barn_id": BARN, "name": "Race", "status": "active",
                                    "created_at": _iso(), "owner_id": "race_owner"})
    app_database.medications.insert_one({"id": "med_race", "barn_id": BARN, "horse_id": "h_race", "name": "Bute",
                                         "dosage": "1g", "frequency": "daily", "status": "active", "created_at": _iso()})
    return app_database


async def _press_at_once(name: str, task_ids, presses: int):
    client = AsyncIOMotorClient(os.environ["MONGO_URL"])
    try:
        engine = TaskEngine(client[name])
        await outcomes.ensure_claim_index(client[name])
        calls = [engine.skip_task(task_id, SkipBody(client_completion_id=f"{task_id}-device-{n}", refused=True,
                                                    reason="Horse refused"), _user(f"person_{n}"))
                 if n % 3 == 2 else
                 engine.complete_task(task_id, CompleteBody(client_completion_id=f"{task_id}-device-{n}", outcome="done"),
                                      _user(f"person_{n}"))
                 for task_id in task_ids for n in range(presses)]
        return await asyncio.gather(*calls, return_exceptions=True)
    finally:
        client.close()


def test_people_pressing_given_at_the_same_moment_commit_one_dose(world):
    tasks = [f"dose_{n}" for n in range(6)]
    for task_id in tasks:
        _task(world, task_id)
    results = asyncio.run(_press_at_once(world.name, tasks, 6))
    assert [r for r in results if isinstance(r, Exception)] == []
    for task_id in tasks:
        assert len(_live(world, task_id)) == 1, task_id
        assert world.task_events.count_documents({"task_id": task_id, "event_type": {"$in": ["task.completed", "task.skipped"]}}) == 1
        assert world.task_completions.count_documents({"task_id": task_id}) == 6  # nobody's press is lost


async def _start_up(name: str):
    client = AsyncIOMotorClient(os.environ["MONGO_URL"])
    try:
        await TaskEngine(client[name]).ensure_indexes()
    finally:
        client.close()


def test_startup_builds_both_indexes_with_the_switch_off_over_old_rows(client, world):
    for n in (1, 2):
        world.task_completions.insert_one({"id": f"old_{n}", "task_id": "old_dose", "tenant_id": "default", "barn_id": BARN,
                                           "client_completion_id": f"old-device-{n}", "outcome": "done"})
        world.medication_logs.insert_one({"id": f"old_log_{n}", "barn_id": BARN, "medication_id": "med_race",
                                          "scheduled_time": TIME, "status": "given"})
    asyncio.run(_start_up(world.name))
    assert outcomes.CLAIM_INDEX in world.task_completions.index_information()
    assert outcomes.MED_OCCURRENCE_INDEX in world.medication_logs.index_information()


def test_a_failed_dose_index_doesnt_stop_startup_with_the_switch_off(client, world, monkeypatch):
    real = AsyncIOMotorCollection.create_index
    reached = []

    async def create_index(self, keys, **kwargs):
        if kwargs.get("name") in (outcomes.CLAIM_INDEX, outcomes.MED_OCCURRENCE_INDEX):
            reached.append(kwargs["name"])
            raise OperationFailure("index build failed")
        return await real(self, keys, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "create_index", create_index)
    asyncio.run(_start_up(world.name))
    assert sorted(reached) == sorted([outcomes.CLAIM_INDEX, outcomes.MED_OCCURRENCE_INDEX])


def test_a_failed_claim_index_still_stops_startup_with_the_switch_on(client, world, monkeypatch):
    monkeypatch.setenv(outcomes.ENV, "1")
    real = AsyncIOMotorCollection.create_index

    async def create_index(self, keys, **kwargs):
        if kwargs.get("name") == outcomes.CLAIM_INDEX:
            raise OperationFailure("index build failed")
        return await real(self, keys, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "create_index", create_index)
    with pytest.raises(OperationFailure):
        asyncio.run(_start_up(world.name))


def test_the_claim_index_builds_over_old_duplicate_completions_and_leaves_them(client, world):
    headers = _headers(world, "race_manager")
    _task(world, "old_dose")
    _task(world, "new_dose")
    for n in (1, 2):  # what a double press left behind before this
        world.task_completions.insert_one({"id": f"old_{n}", "task_id": "old_dose", "tenant_id": "default", "barn_id": BARN,
                                           "client_completion_id": f"old-device-{n}", "outcome": "done",
                                           "completed_by_user_id": "someone", "completed_at": _iso()})
    response = client.post("/api/tasks/new_dose/complete", headers=headers,
                           json={"client_completion_id": "new-device", "outcome": "done"})
    assert response.status_code == 200, response.text
    index = world.task_completions.index_information()[outcomes.CLAIM_INDEX]
    assert index["unique"] is True and index["partialFilterExpression"] == {outcomes.CLAIM_FIELD: {"$exists": True}}
    assert len(_live(world, "old_dose")) == 2
    assert not world.task_completions.count_documents({"task_id": "old_dose", outcomes.CLAIM_FIELD: {"$exists": True}})


def test_an_old_completion_with_no_claim_still_answers_a_new_press(client, world):
    headers = _headers(world, "race_manager")
    _task(world, "old_dose")
    world.task_completions.insert_one({"id": "old_1", "task_id": "old_dose", "tenant_id": "default", "barn_id": BARN,
                                       "client_completion_id": "old-device", "outcome": "done",
                                       "completed_by_user_id": "someone", "completed_at": _iso()})
    response = client.post("/api/tasks/old_dose/complete", headers=headers,
                           json={"client_completion_id": "new-device", "outcome": "done"})
    assert response.status_code == 200, response.text
    assert [row["id"] for row in _live(world, "old_dose")] == ["old_1"]


def test_the_log_index_builds_over_old_duplicate_logs_and_leaves_them(client, world):
    headers = _headers(world, "race_manager")
    for n in (1, 2):
        world.medication_logs.insert_one({"id": f"old_log_{n}", "barn_id": BARN, "medication_id": "med_race",
                                          "scheduled_time": TIME, "status": "given", "completed_by": "someone",
                                          "completed_at": _iso()})
    response = client.post("/api/medication-logs", headers=headers,
                           json={"medication_id": "med_race", "scheduled_time": "2026-11-08T08:00:00+00:00",
                                 "status": "given"})
    assert response.status_code == 200, response.text
    index = world.medication_logs.index_information()[outcomes.MED_OCCURRENCE_INDEX]
    assert index["unique"] is True and index["partialFilterExpression"] == {"occurrence_key": {"$type": "string"}}
    assert world.medication_logs.count_documents({"scheduled_time": TIME}) == 2
    assert world.medication_logs.count_documents({"scheduled_time": TIME, "occurrence_key": {"$exists": True}}) == 0



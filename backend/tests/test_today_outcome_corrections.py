"""FF-21-R005 PR 2: Today's read says which record speaks for a task and whether this reader may correct it.

The ``recorded`` block is set only with CARE_TASK_OUTCOMES_ENABLED on, when the correction routes are mounted. Its
``can_correct`` is the route's own rule (care_task_outcomes.correction_refusal), so each test below also sends the
correction and checks that the route agrees. Fake DB, no Mongo.
"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import care_task_outcomes as outcomes
from routes.care_task_corrections import build_router as build_corrections_router
from task_engine import CompleteBody, TaskEngine, build_router as build_task_router

from .test_care_task_outcomes import claim_index  # noqa: F401  (autouse: the fake enforces the claim index)
from .test_community_help import GROOM, MANAGER, TRAINER, _capture_audit, _seeded_db, _user

GROOM_2 = _user("groom-2", "groom")


@pytest.fixture
def honest(monkeypatch):
    monkeypatch.setenv(outcomes.ENV, "1")
    _capture_audit(monkeypatch)


def _client(db, user):
    async def current():
        return dict(user)

    async def active():
        return None

    app = FastAPI()
    app.include_router(build_task_router(db, current, require_active_facility=active), prefix="/api")
    app.include_router(build_corrections_router(db=db, get_current_user=current), prefix="/api")
    return TestClient(app)


def _record(db, task_id, ccid, outcome, user=GROOM, reason=None):
    body = {"payload_actual": {"reason": reason}} if reason else {}
    return asyncio.run(TaskEngine(db).complete_task(
        task_id, CompleteBody(client_completion_id=ccid, outcome=outcome, **body), user))["completion"]["id"]


def _board(db, user, task_id="task-feed"):
    day = next(t for t in db.tasks.rows if t["id"] == task_id)["scheduled_at"]
    r = _client(db, user).get("/api/tasks/today", params={"date": day})
    assert r.status_code == 200, r.text[:300]
    return {t["id"]: t for group in r.json()["groups"].values() for t in group}[task_id]


def _correct(db, user, task_id, completion_id, outcome, ccid="fix-000001"):
    return _client(db, user).post(f"/api/tasks/{task_id}/outcome-corrections", json={
        "client_correction_id": ccid, "completion_id": completion_id, "outcome": outcome,
        "reason": "Recorded the wrong outcome"})


def test_the_person_who_recorded_it_may_correct_it_and_the_route_agrees(honest):
    db = _seeded_db()
    cid = _record(db, "task-feed", "groom-issue-1", "issue", reason="Bucket split")
    block = _board(db, GROOM)[outcomes.RECORDED_BLOCK]
    assert block == {"completion_id": cid, "outcome": "issue", "can_correct": True, "own_record": False,
                     "on_medications": False}
    assert _correct(db, GROOM, "task-feed", cid, "done").status_code == 200


def test_another_groom_may_not_and_the_route_refuses_them(honest):
    db = _seeded_db()
    db.seed("users", [GROOM_2])
    cid = _record(db, "task-feed", "groom-issue-1", "issue", reason="Bucket split")
    assert _board(db, GROOM_2)[outcomes.RECORDED_BLOCK]["can_correct"] is False
    assert _correct(db, GROOM_2, "task-feed", cid, "done").status_code == 403


@pytest.mark.parametrize("lead", [MANAGER, TRAINER], ids=["manager", "trainer"])
def test_barn_management_and_a_trainer_may_correct_anyones(honest, lead):
    db = _seeded_db()
    cid = _record(db, "task-feed", "groom-issue-1", "issue", reason="Bucket split")
    assert _board(db, lead)[outcomes.RECORDED_BLOCK]["can_correct"] is True
    assert _correct(db, lead, "task-feed", cid, "done").status_code == 200


def test_an_open_partial_names_its_progress_record_and_that_record_can_be_corrected(honest):
    db = _seeded_db()
    _record(db, "task-feed", "groom-partial-1", "partial", reason="Fed two of three")
    later = _record(db, "task-feed", "groom-partial-2", "partial", reason="Fed the third half")
    block = _board(db, GROOM)[outcomes.RECORDED_BLOCK]
    assert (block["completion_id"], block["outcome"], block["can_correct"]) == (later, "partial", True)
    assert _correct(db, GROOM, "task-feed", later, "skipped").status_code == 200


@pytest.mark.parametrize("task_id", ["task-turnout", "task-vet"])
def test_a_task_that_keeps_its_own_record_is_never_offered_a_correction(honest, task_id):
    db = _seeded_db()
    next(t for t in db.tasks.rows if t["id"] == task_id)["status"] = "completed"
    db.seed("task_completions", [{"id": "c-own", "task_id": task_id, "barn_id": "barn-1", "tenant_id": "default",
                                  "outcome": "done", "completed_by_user_id": "groom-1", "voided": False,
                                  "server_received_at": "2026-12-01T08:00:00Z"}])
    block = _board(db, MANAGER, task_id)[outcomes.RECORDED_BLOCK]
    assert (block["can_correct"], block["own_record"], block["on_medications"]) == (False, True, False)
    r = _correct(db, MANAGER, task_id, "c-own", "skipped")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "care_correction_not_supported"


def test_a_dose_is_corrected_on_medications_not_from_today(honest):
    db = _seeded_db()
    next(t for t in db.tasks.rows if t["id"] == "task-med")["status"] = "completed"
    db.seed("task_completions", [{"id": "c-med", "task_id": "task-med", "barn_id": "barn-1", "tenant_id": "default",
                                  "outcome": "done", "completed_by_user_id": "groom-1", "voided": False,
                                  "server_received_at": "2026-12-01T08:00:00Z"}])
    block = _board(db, MANAGER, "task-med")[outcomes.RECORDED_BLOCK]
    assert (block["can_correct"], block["own_record"], block["on_medications"]) == (False, False, True)


def test_a_voided_record_gets_no_block(honest):
    db = _seeded_db()
    _record(db, "task-feed", "groom-issue-1", "issue", reason="Wrong horse")
    asyncio.run(TaskEngine(db).void_completion("task-feed", "Recorded on the wrong task", MANAGER))
    assert outcomes.RECORDED_BLOCK not in _board(db, MANAGER)


def test_with_the_switch_off_there_is_no_block(honest, monkeypatch):
    db = _seeded_db()
    _record(db, "task-feed", "groom-issue-1", "issue", reason="Bucket split")
    monkeypatch.delenv(outcomes.ENV)
    task = _board(db, GROOM)
    assert task[outcomes.RECORDED_FIELD] == "issue"   # #2243's field stays whatever the switch says
    assert outcomes.RECORDED_BLOCK not in task


def test_the_history_route_keeps_items_and_adds_the_same_block(honest):
    db = _seeded_db()
    cid = _record(db, "task-feed", "groom-issue-1", "issue", reason="Bucket split")
    assert _correct(db, GROOM, "task-feed", cid, "done").status_code == 200
    body = _client(db, GROOM).get("/api/tasks/task-feed/outcome-corrections").json()
    assert [(i["before"]["outcome"], i["after"]["outcome"]) for i in body["items"]] == [("issue", "done")]
    assert body["recorded"] == _board(db, GROOM)[outcomes.RECORDED_BLOCK]
    assert body["recorded"]["outcome"] == "done"
    assert _client(db, GROOM).get("/api/tasks/no-such-task/outcome-corrections").json() == {"items": [], "recorded": None}

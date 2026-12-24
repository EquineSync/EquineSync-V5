"""FF-21-R005 PR 2: Today's read says which record speaks for a task and whether this reader may correct it.

The ``recorded`` block is set only with CARE_TASK_OUTCOMES_ENABLED on, when the correction routes are mounted. Its
``can_correct`` is the route's own rule (care_task_outcomes.correction_refusal). For each role one test reads Today
and another sends the correction, each against the same expected answer, so a fault in the shared rule is caught on
both sides (Care and Safety review, 24 Dec 2026). ``corrected_by`` names how the record is put right: "correction",
"record_again" (turnout, vet, farrier) or "medications" (a dose). Fake DB, no Mongo.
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
from .test_community_help import ADMIN, GROOM, MANAGER, TRAINER, _capture_audit, _seeded_db, _user

GROOM_2 = _user("groom-2", "groom")
BARN_OWNER = _user("barn-owner-1", "barn_owner")
# Who may correct a recorded outcome that is not a dose (the groom recorded it): the recorder, barn management and a
# trainer; another groom may not.
ROLES = [("recorder", GROOM, True), ("another-groom", GROOM_2, False), ("barn-manager", MANAGER, True),
         ("barn-owner", BARN_OWNER, True), ("admin", ADMIN, True), ("trainer", TRAINER, True)]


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


def _db():
    db = _seeded_db()
    db.seed("users", [GROOM_2, BARN_OWNER])
    return db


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


def test_the_block_names_the_record_how_it_is_put_right_and_whether_this_reader_may(honest):
    db = _db()
    cid = _record(db, "task-feed", "groom-issue-1", "issue", reason="Bucket split")
    assert _board(db, GROOM)[outcomes.RECORDED_BLOCK] == {"completion_id": cid, "outcome": "issue", "can_correct": True,
                                                          "corrected_by": "correction"}


@pytest.mark.parametrize("who,user,may", ROLES, ids=[r[0] for r in ROLES])
def test_today_offers_a_correction_by_role(honest, who, user, may):
    db = _db()
    _record(db, "task-feed", "groom-issue-1", "issue", reason="Bucket split")
    assert _board(db, user)[outcomes.RECORDED_BLOCK]["can_correct"] is may


@pytest.mark.parametrize("who,user,may", ROLES, ids=[r[0] for r in ROLES])
def test_the_route_decides_the_same_by_role(honest, who, user, may):
    db = _db()
    cid = _record(db, "task-feed", "groom-issue-1", "issue", reason="Bucket split")
    r = _correct(db, user, "task-feed", cid, "done")
    assert r.status_code == (200 if may else 403), r.text[:300]


def test_the_block_is_read_for_the_readers_barn_only(honest):
    db = _db()
    cid = _record(db, "task-feed", "groom-issue-1", "issue", reason="Bucket split")
    # Another barn's live record under the same task id, received earlier, never speaks for this barn's task.
    db.seed("task_completions", [{"id": "c-other-barn", "task_id": "task-feed", "barn_id": "barn-2",
                                  "tenant_id": "default", "outcome": "skipped", "completed_by_user_id": "groom-1",
                                  "voided": False, "server_received_at": "2000-01-01T00:00:00Z"}])
    block = _board(db, MANAGER)[outcomes.RECORDED_BLOCK]
    assert (block["completion_id"], block["outcome"]) == (cid, "issue")
    # And a reader in another barn is given no block for this barn's task.
    other = _user("admin-other", "admin", barn_id="barn-2")
    assert _client(db, other).get("/api/tasks/task-feed/outcome-corrections").json() == {"items": [], "recorded": None}


def test_an_open_partial_names_its_progress_record_and_that_record_can_be_corrected(honest):
    db = _db()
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
    assert (block["can_correct"], block["corrected_by"]) == (False, "record_again")
    r = _correct(db, MANAGER, task_id, "c-own", "skipped")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "care_correction_not_supported"


def test_a_dose_is_corrected_on_medications_not_from_today(honest):
    db = _seeded_db()
    next(t for t in db.tasks.rows if t["id"] == "task-med")["status"] = "completed"
    db.seed("task_completions", [{"id": "c-med", "task_id": "task-med", "barn_id": "barn-1", "tenant_id": "default",
                                  "outcome": "done", "completed_by_user_id": "groom-1", "voided": False,
                                  "server_received_at": "2026-12-01T08:00:00Z"}])
    # Read by barn management, whom C59 lets correct a dose at any time: still corrected on Medications, not here.
    block = _board(db, MANAGER, "task-med")[outcomes.RECORDED_BLOCK]
    assert (block["can_correct"], block["corrected_by"]) == (False, "medications")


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

"""FD-27 on the task outcome correction routes (#2282). A reader whose access a horse's owner removed gets, for a task
naming that horse, the answer a task id that isn't here gets, from both routes, so neither confirms the task exists.
The fence is the one Today's read applies (``horse_scope.fence_clause`` on ``linked_horse_ids``), so a task the reader
can't see on Today can't be read or corrected by id either. Fake DB, no Mongo.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import care_task_outcomes as outcomes, hlc_features
from core.horse_ledger_grants import REMOVED_FIELD
from routes.care_task_corrections import build_router as build_corrections_router
from task_engine import CompleteBody, TaskEngine, build_router as build_task_router

from .test_care_task_outcomes import claim_index  # noqa: F401  (autouse: the fake enforces the claim index)
from .test_community_help import GROOM, MANAGER, _capture_audit, _seeded_db, _task, _user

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


def _db():
    db = _seeded_db()
    db.seed("users", [GROOM_2])
    # Two horses, the one the owner removes the groom from second, so a fence on the first horse alone misses it.
    db.seed("tasks", [_task("task-pair", "feed", ["horse-1", "horse-2"])])
    return db


def _record(db, task_id, user=GROOM):
    return asyncio.run(TaskEngine(db).complete_task(
        task_id, CompleteBody(client_completion_id=f"rec-{task_id}", outcome="done"), user))["completion"]["id"]


def _remove(db, user, horse_id="horse-2"):
    """Bella's owner (owner-1) removes this person, as horse_scope reads it."""
    next(h for h in db.horses.rows if h["id"] == horse_id).setdefault(REMOVED_FIELD, []).append(user["id"])


def _correct(db, user, task_id, completion_id, ccid="fix-000001"):
    return _client(db, user).post(f"/api/tasks/{task_id}/outcome-corrections", json={
        "client_correction_id": ccid, "completion_id": completion_id, "outcome": "skipped",
        "reason": "Recorded the wrong outcome"})


def _history(db, user, task_id):
    r = _client(db, user).get(f"/api/tasks/{task_id}/outcome-corrections")
    assert r.status_code == 200, r.text[:300]
    return r.json()


def _today(db, user, task_id):
    day = next(t for t in db.tasks.rows if t["id"] == task_id)["scheduled_at"]
    r = _client(db, user).get("/api/tasks/today", params={"date": day})
    assert r.status_code == 200, r.text[:300]
    return [t["id"] for group in r.json()["groups"].values() for t in group]


UNKNOWN = (404, {"detail": "Task not found"})


@pytest.mark.parametrize("task_id", ["task-water", "task-pair"], ids=["bella", "comet-and-bella"])
def test_a_removed_reader_correcting_gets_the_unknown_task_answer_and_nothing_changes(honest, task_id):
    db = _db()
    cid = _record(db, task_id)
    _remove(db, GROOM)
    assert task_id not in _today(db, GROOM, task_id)   # Today's read leaves it out
    r = _correct(db, GROOM, task_id, cid)
    unknown = _correct(db, GROOM, "task-nobody-has", cid)
    assert (r.status_code, r.json()) == (unknown.status_code, unknown.json()) == UNKNOWN
    assert db[outcomes.CORRECTIONS].rows == []
    assert [(c["id"], c["outcome"]) for c in db.task_completions.rows] == [(cid, "done")]


def _stored_turnout(db, task_id):
    """A turnout completion as turnout's own writer stores it, seeded: that writer needs a transaction this fake lacks."""
    next(t for t in db.tasks.rows if t["id"] == task_id)["status"] = "completed"
    db.seed("task_completions", [{"id": "c-turnout", "task_id": task_id, "barn_id": "barn-1", "tenant_id": "default",
                                  "outcome": "done", "completed_by_user_id": GROOM["id"], "voided": False,
                                  "server_received_at": "2026-12-01T08:00:00Z"}])
    return "c-turnout"


@pytest.mark.parametrize("task_id,horse_id,recorded", [("task-vet", "horse-2", _record),
                                                       ("task-turnout", "horse-3", _stored_turnout)],
                         ids=["vet", "turnout"])
def test_a_removed_reader_correcting_a_task_that_keeps_its_own_record_gets_the_unknown_task_answer(
        honest, monkeypatch, task_id, horse_id, recorded):
    # The own-record refusal (409) reads the named record and this reader's line, so it must never run for a reader
    # the fence refuses: they get what an unknown id gets, and nothing changes.
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.CLINICAL_CORRECTIONS)   # a vet line can name the Health tab
    db = _db()
    cid = recorded(db, task_id)
    _remove(db, GROOM, horse_id)
    kept = [deepcopy(db[name].rows) for name in (outcomes.CORRECTIONS, "task_completions", "vet_records")]
    r = _correct(db, GROOM, task_id, cid)
    unknown = _correct(db, GROOM, "task-nobody-has", cid)
    assert (r.status_code, r.json()) == (unknown.status_code, unknown.json()) == UNKNOWN
    assert [deepcopy(db[name].rows) for name in (outcomes.CORRECTIONS, "task_completions", "vet_records")] == kept
    assert _correct(db, MANAGER, task_id, cid).status_code == 409   # a reader not removed is refused as before


@pytest.mark.parametrize("task_id", ["task-water", "task-pair"], ids=["bella", "comet-and-bella"])
def test_a_removed_reader_reading_the_history_gets_the_unknown_task_answer(honest, task_id):
    db = _db()
    assert _correct(db, MANAGER, task_id, _record(db, task_id)).status_code == 200
    _remove(db, GROOM)
    assert _history(db, GROOM, task_id) == _history(db, GROOM, "task-nobody-has") == {"items": [], "recorded": None}
    for reader in (MANAGER, GROOM_2):   # everyone else reads it as before
        assert [i["after"]["outcome"] for i in _history(db, reader, task_id)["items"]] == ["skipped"]


def test_a_resend_after_the_removal_is_refused_before_the_stored_correction_is_read(honest):
    db = _db()
    cid = _record(db, "task-water")
    assert _correct(db, GROOM, "task-water", cid).status_code == 200
    _remove(db, GROOM)
    r = _correct(db, GROOM, "task-water", cid)   # the same client id: a resend
    assert (r.status_code, r.json()) == UNKNOWN


def test_someone_else_removed_changes_nothing_for_this_reader(honest):
    db = _db()
    cid = _record(db, "task-pair")
    _remove(db, GROOM_2)
    assert "task-pair" in _today(db, GROOM, "task-pair")
    assert _correct(db, GROOM, "task-pair", cid).status_code == 200
    assert len(_history(db, GROOM, "task-pair")["items"]) == 1


def test_a_task_on_a_horse_the_reader_was_not_removed_from_is_corrected_as_before(honest):
    db = _db()
    cid = _record(db, "task-feed")   # Comet only
    _remove(db, GROOM)               # from Bella
    assert _correct(db, GROOM, "task-feed", cid).status_code == 200
    assert len(_history(db, GROOM, "task-feed")["items"]) == 1


def test_removed_or_missing_history_is_empty_while_the_recorder_keeps_the_progress_id(honest):
    db = _db()
    cid = asyncio.run(TaskEngine(db).complete_task(
        "task-pair", CompleteBody(client_completion_id="partial-two-horses", outcome="partial",
                                  payload_actual={"reason": "Only half eaten"}), GROOM))["completion"]["id"]
    issue_id = asyncio.run(TaskEngine(db).complete_task(
        "task-feed", CompleteBody(client_completion_id="issue-neighbor", outcome="issue",
                                  payload_actual={"reason": "Bucket split"}), GROOM))["completion"]["id"]
    _remove(db, GROOM_2)
    missing = _history(db, GROOM_2, "task-nobody-has")
    assert _history(db, GROOM_2, "task-pair") == missing == {"items": [], "recorded": None}
    record = _history(db, GROOM, "task-pair")["recorded"]
    assert (record["completion_id"], record["outcome"], record["can_correct"]) == (cid, "partial", True)
    neighbor = _history(db, GROOM, "task-feed")["recorded"]
    assert (neighbor["completion_id"], neighbor["outcome"]) == (issue_id, "issue")
    assert issue_id != cid
    assert not db[outcomes.CORRECTIONS].rows


def test_unavailable_history_never_reads_corrections_or_recorded_details(honest, monkeypatch):
    db = _db()
    _record(db, "task-pair")
    _remove(db, GROOM_2)
    foreign = dict(GROOM, barn_id="barn-2")
    history = AsyncMock(return_value=[])
    recorded = AsyncMock(return_value=None)
    monkeypatch.setattr(outcomes, "history", history)
    monkeypatch.setattr(outcomes, "recorded_for", recorded)
    for user, task in [(GROOM_2, "task-pair"), (foreign, "task-pair"), (GROOM, "task-nobody-has")]:
        assert _history(db, user, task) == {"items": [], "recorded": None}
    history.assert_not_awaited()
    recorded.assert_not_awaited()

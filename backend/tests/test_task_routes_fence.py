"""FD-27 on the Task Engine's single-task routes (#2282, after #2288's correction routes). A reader whose access a
horse's owner removed gets, on each route that acts on or reads one task by id, the answer that same route gives a
task id that isn't here, so none confirms the task exists, and nothing is written. The check runs before anything
else is read for the request, so a queued offline action resent after the removal is refused the same way and its
earlier stored result is not replayed. The app's queue treats that 404 as final, for a single send and for a bulk row
(lib/writeQueue.js ``isNonRetryableStatus``; writeQueue.test.js pins both). The turnout receipts already read the
task through ``horse_read_filter``, which carries the fence; tests here pin that. Fake DB, no Mongo.
"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import care_task_outcomes as outcomes, care_task_reassignment, recovery_turnout, voice_features
from core.horse_ledger_grants import REMOVED_FIELD
from routes.voice import build_router as build_voice_router
from task_engine import CompleteBody, TaskEngine, build_router as build_task_router

from .test_care_task_outcomes import claim_index  # noqa: F401  (autouse: the fake enforces the claim index)
from .test_community_help import GROOM, TRAINER, TRAINER_2, _capture_audit, _seeded_db, _task, _user

GROOM_2 = _user("groom-2", "groom")
NOWHERE = "task-nobody-has"
RECORDED = "ccid-0001"   # the completion each task carries before the removal; sending it again is a resend


@pytest.fixture
def honest(monkeypatch):
    monkeypatch.setenv(outcomes.ENV, "1")
    monkeypatch.setenv(voice_features.ENV_VAR, voice_features.SIRI)
    _capture_audit(monkeypatch)


def _client(db, user):
    async def current():
        return dict(user)

    async def active():
        return None

    app = FastAPI()
    app.include_router(build_task_router(db, current, require_active_facility=active), prefix="/api")
    app.include_router(build_voice_router(db=db, get_current_user=current), prefix="/api")
    return TestClient(app)


def _db(*, recorded=True):
    db = _seeded_db()
    db.seed("users", [GROOM_2])
    # A feed task on two horses, the one the owner removes the reader from second, so a fence on the first horse
    # alone misses it.
    db.seed("tasks", [_task("task-pair", "feed", ["horse-1", "horse-2"])])
    for task_id in ("task-water", "task-pair") if recorded else ():   # closes the task; a move or an edit needs it open
        asyncio.run(TaskEngine(db).complete_task(task_id, CompleteBody(client_completion_id=RECORDED, outcome="done"),
                                                 GROOM))
    return db


def _remove(db, user, horse_id):
    """The horse's owner removes this person, as horse_scope reads it."""
    next(h for h in db.horses.rows if h["id"] == horse_id).setdefault(REMOVED_FIELD, []).append(user["id"])


ROUTES = {
    "complete": lambda c, t: c.post(f"/api/tasks/{t}/complete",
                                    json={"client_completion_id": "ccid-0101", "outcome": "done"}),
    "complete-resend": lambda c, t: c.post(f"/api/tasks/{t}/complete",
                                           json={"client_completion_id": RECORDED, "outcome": "done"}),
    "complete-turnout-version": lambda c, t: c.post(f"/api/tasks/{t}/complete", json={
        "client_completion_id": "ccid-0102", "outcome": "done", "turnout_source_version": "v1"}),
    "skip": lambda c, t: c.post(f"/api/tasks/{t}/skip", json={"client_completion_id": "ccid-0103", "reason": "Lame"}),
    "skip-resend": lambda c, t: c.post(f"/api/tasks/{t}/skip", json={"client_completion_id": RECORDED}),
    "skip-turnout-version": lambda c, t: c.post(f"/api/tasks/{t}/skip", json={
        "client_completion_id": "ccid-0104", "turnout_source_version": "v1"}),
    "void": lambda c, t: c.post(f"/api/tasks/{t}/void", json={"reason": "Recorded on the wrong day"}),
    "patch": lambda c, t: c.patch(f"/api/tasks/{t}", json={"title": "Evening feed"}),
    "voice-review": lambda c, t: c.get(f"/api/voice/tasks/{t}/review"),
    "completion-receipt": lambda c, t: c.get(f"/api/tasks/{t}/completion-receipts/{RECORDED}"),
    "void-receipt": lambda c, t: c.get(f"/api/tasks/{t}/void-receipts/void-0001"),
}

# (route, task, the horse the owner removes the reader from). Bella (horse-2) alone or second of two; the turnout
# task is Duke's (horse-3). A turnout source version and the turnout receipts are only meaningful on a turnout task.
CASES = [
    *[(route, task, "horse-2") for route in ("complete", "complete-resend", "skip", "skip-resend", "void", "patch",
                                              "voice-review") for task in ("task-water", "task-pair")],
    *[(route, "task-turnout", "horse-3") for route in ("complete", "complete-turnout-version", "skip-turnout-version",
                                                        "void", "completion-receipt", "void-receipt")],
]
IDS = [f"{route}-{task}" for route, task, _ in CASES]


def _answer(response):
    return response.status_code, response.json()


@pytest.mark.parametrize("route,task_id,horse_id", CASES, ids=IDS)
def test_a_removed_reader_gets_the_routes_unknown_task_answer_and_nothing_is_written(honest, route, task_id, horse_id):
    db = _db()
    _remove(db, GROOM, horse_id)
    db.written.clear()
    fenced = _answer(ROUTES[route](_client(db, GROOM), task_id))
    unknown = _answer(ROUTES[route](_client(db, GROOM), NOWHERE))
    assert fenced == unknown and fenced[0] == 404, (fenced, unknown)
    assert db.written == set()


def _turnout_reached(monkeypatch):
    """Turnout's own writers open a MongoDB transaction, which the fake can't run. Each first reads the task through
    ``recovery_turnout.current_task`` (an unknown or fenced task stops there); past it, these stand-ins say so."""
    async def record(engine, task_id, body, user, tenant_id, *, review=None):
        await recovery_turnout.current_task(engine.db, user, task_id)
        return {"reached": "turnout recording"}

    async def void(engine, task_id, reason, user, tenant_id, **_):
        await recovery_turnout.current_task(engine.db, user, task_id)
        return {"reached": "turnout void"}

    monkeypatch.setattr("core.turnout_recording.record", record)
    monkeypatch.setattr("core.turnout_recording.void", void)


@pytest.mark.parametrize("route,task_id,horse_id", CASES, ids=IDS)
def test_a_reader_nobody_removed_gets_past_the_task_on_the_same_route(honest, monkeypatch, route, task_id, horse_id):
    """The control: the same request from another groom, with the first one removed, isn't answered as unknown, so
    each case above is the fence's answer and not the route's answer to everyone."""
    if task_id == "task-turnout":
        _turnout_reached(monkeypatch)
    db = _db()
    _remove(db, GROOM, horse_id)
    client = _client(db, GROOM_2)
    assert _answer(ROUTES[route](client, task_id)) != _answer(ROUTES[route](client, NOWHERE))


def test_a_queued_completion_resent_after_the_removal_gets_no_stored_result_back(honest):
    db = _db()
    _remove(db, GROOM, "horse-2")
    r = ROUTES["complete-resend"](_client(db, GROOM), "task-pair")
    assert _answer(r) == (404, {"detail": "Task not found"})
    assert "completion" not in r.json() and "task" not in r.json()
    assert [(c["task_id"], c["client_completion_id"]) for c in db.task_completions.rows] == [
        ("task-water", RECORDED), ("task-pair", RECORDED)]


@pytest.mark.parametrize("recorded", [False, True], ids=["fresh", "resend"])
@pytest.mark.parametrize("task_id", ["task-water", "task-pair"], ids=["bella", "comet-and-bella"])
def test_a_bulk_row_for_a_removed_reader_reads_as_an_unknown_task_and_the_other_rows_save(honest, task_id, recorded):
    db = _db()
    _remove(db, GROOM, "horse-2")

    def bulk(target):
        return _client(db, GROOM).post("/api/tasks/bulk-complete", json={"items": [
            {"task_id": target, "client_completion_id": RECORDED if recorded else "ccid-0201", "outcome": "done"},
            {"task_id": "task-feed", "client_completion_id": "ccid-0202", "outcome": "done"}]}).json()

    unknown = bulk(NOWHERE)["results"][0]
    first, comet = bulk(task_id)["results"]
    assert first == {**unknown, "task_id": task_id} == {"task_id": task_id, "ok": False, "error": "Task not found"}
    assert comet["ok"] is True   # Comet's own task saves as before
    assert sorted(c["task_id"] for c in db.task_completions.rows) == ["task-feed", "task-pair", "task-water"]


@pytest.mark.parametrize("governed", [False, True], ids=["switch-off", "switch-on"])
def test_reassigning_for_a_removed_trainer_gets_the_unknown_task_answer(honest, monkeypatch, governed):
    if governed:
        monkeypatch.setenv(care_task_reassignment.ENV, "1")
    db = _db(recorded=False)
    _remove(db, TRAINER, "horse-2")
    db.written.clear()

    def reassign(user, target):
        return _answer(_client(db, user).post(f"/api/tasks/{target}/reassign", json={
            "assignee_user_id": "groom-2", "reason": "Covering the evening shift", "client_reassign_id": "move-0001"}))

    assert reassign(TRAINER, "task-pair") == reassign(TRAINER, NOWHERE) == (404, {"detail": "Task not found"})
    assert db.written == set()
    assert reassign(TRAINER_2, "task-pair")[0] == 200   # a trainer nobody removed moves it as before
    assert next(t for t in db.tasks.rows if t["id"] == "task-pair")["assignee_user_id"] == "groom-2"


def test_a_patch_from_a_removed_reader_leaves_the_task_as_it_was_and_another_reader_edits_it(honest):
    db = _db(recorded=False)
    _remove(db, GROOM, "horse-2")
    title = next(t for t in db.tasks.rows if t["id"] == "task-pair")["title"]
    assert ROUTES["patch"](_client(db, GROOM), "task-pair").status_code == 404
    assert next(t for t in db.tasks.rows if t["id"] == "task-pair")["title"] == title
    assert ROUTES["patch"](_client(db, GROOM_2), "task-pair").json()["task"]["title"] == "Evening feed"


def test_siri_reads_a_removed_readers_feed_task_as_unknown_and_never_its_plan(honest):
    db = _db()
    _remove(db, GROOM, "horse-2")
    r = ROUTES["voice-review"](_client(db, GROOM), "task-pair")
    assert _answer(r) == (404, {"detail": "Task not found"})
    assert "current_feed_plans" not in r.json() and "instructions" not in r.json()
    assert ROUTES["voice-review"](_client(db, GROOM_2), "task-pair").json()["task_id"] == "task-pair"


def test_a_task_on_a_horse_the_reader_was_not_removed_from_is_completed_as_before(honest):
    db = _db()
    _remove(db, GROOM, "horse-2")   # from Bella; task-feed is Comet's alone
    r = ROUTES["complete"](_client(db, GROOM), "task-feed")
    assert r.status_code == 200 and r.json()["completion"]["task_id"] == "task-feed"

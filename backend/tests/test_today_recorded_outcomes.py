"""FF-21-R004: Today's read says what each recorded task's record says.

An issue closes a task as "completed", and with CARE_TASK_OUTCOMES_ENABLED off a partial does too, so the status
alone would show either as complete. GET /tasks/today now adds ``recorded_outcome`` to each task a live record speaks
for. Fake DB, no Mongo.
"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import care_task_outcomes as outcomes
from task_engine import CompleteBody, TaskEngine, build_router

from .test_care_task_outcomes import claim_index  # noqa: F401  (autouse: the fake collection's closing-claim index)
from .test_community_help import GROOM, MANAGER, _seeded_db, _user

GROOM_2 = _user("groom-2", "groom")


@pytest.fixture
def honest(monkeypatch):
    monkeypatch.setenv(outcomes.ENV, "1")


@pytest.fixture
def off(monkeypatch):
    monkeypatch.delenv(outcomes.ENV, raising=False)


def _record(db, task_id, ccid, outcome, user=GROOM, reason=None):
    body = {"payload_actual": {"reason": reason}} if reason else {}
    return asyncio.run(TaskEngine(db).complete_task(
        task_id, CompleteBody(client_completion_id=ccid, outcome=outcome, **body), user))


def _board(db, task_id="task-feed"):
    """Today's read, anchored on the task's own day so it is listed whatever the hour."""
    async def current():
        return dict(GROOM)
    app = FastAPI()
    app.include_router(build_router(db, current), prefix="/api")
    day = next(t for t in db.tasks.rows if t["id"] == task_id)["scheduled_at"]
    r = TestClient(app).get("/api/tasks/today", params={"date": day})
    assert r.status_code == 200, r.text[:300]
    return {t["id"]: t for group in r.json()["groups"].values() for t in group}


def test_an_issue_reads_as_an_issue_never_as_complete(honest):
    db = _seeded_db()
    _record(db, "task-feed", "groom-issue-1", "issue", reason="Bucket split, refilled half")
    task = _board(db)["task-feed"]
    assert task["status"] == "completed"
    assert task.get(outcomes.RECORDED_FIELD) == "issue"


def test_a_partial_left_open_reads_as_partial(honest):
    db = _seeded_db()
    _record(db, "task-feed", "groom-partial-1", "partial", reason="Fed two of three")
    task = _board(db)["task-feed"]
    assert task["status"] == "in_progress"
    assert task[outcomes.RECORDED_FIELD] == "partial"


def test_with_the_switch_off_a_partial_still_reads_as_partial(off):
    db = _seeded_db()
    _record(db, "task-feed", "groom-partial-1", "partial")
    task = _board(db)["task-feed"]
    assert task["status"] == "completed"   # off, a partial closes the task, as before
    assert task[outcomes.RECORDED_FIELD] == "partial"


@pytest.mark.parametrize("outcome,status", [("done", "completed"), ("skipped", "skipped"), ("refused", "skipped")])
def test_each_closing_outcome_reads_as_itself(honest, outcome, status):
    db = _seeded_db()
    _record(db, "task-feed", f"groom-{outcome}-1", outcome, reason=None if outcome == "done" else "Horse away")
    task = _board(db)["task-feed"]
    assert (task["status"], task[outcomes.RECORDED_FIELD]) == (status, outcome)


def test_a_later_partial_never_hides_the_outcome_that_closed_the_task(honest):
    db = _seeded_db()
    _record(db, "task-feed", "groom-partial-1", "partial", reason="Fed two of three")
    _record(db, "task-feed", "groom-done-1", "done")
    task = _board(db)["task-feed"]
    assert (task["status"], task[outcomes.RECORDED_FIELD]) == ("completed", "done")


def test_a_duplicate_keeps_the_record_that_closed_the_task(honest):
    db = _seeded_db()
    _record(db, "task-feed", "groom-done-1", "done")
    _record(db, "task-feed", "groom2-issue-1", "issue", user=GROOM_2, reason="Late")   # kept as a voided duplicate
    assert _board(db)["task-feed"][outcomes.RECORDED_FIELD] == "done"


def test_a_voided_record_is_not_shown(honest):
    db = _seeded_db()
    _record(db, "task-feed", "groom-issue-1", "issue", reason="Wrong horse")
    asyncio.run(TaskEngine(db).void_completion("task-feed", "Recorded on the wrong task", MANAGER))
    task = _board(db)["task-feed"]
    assert task["status"] not in ("completed", "skipped")
    assert outcomes.RECORDED_FIELD not in task


def test_a_voided_record_never_speaks_for_the_one_recorded_after_it(honest):
    """The voided issue was received first; only the live record made after it may speak for the task."""
    db = _seeded_db()
    _record(db, "task-feed", "groom-issue-1", "issue", reason="Wrong horse")
    asyncio.run(TaskEngine(db).void_completion("task-feed", "Recorded on the wrong task", MANAGER))
    _record(db, "task-feed", "groom-done-2", "done")
    task = _board(db)["task-feed"]
    assert (task["status"], task[outcomes.RECORDED_FIELD]) == ("completed", "done")


def test_a_task_with_no_live_record_gets_no_field(honest):
    db = _seeded_db()   # task-done is stored completed, with no completion row
    task = _board(db, "task-done")["task-done"]
    assert task["status"] == "completed" and outcomes.RECORDED_FIELD not in task
    assert outcomes.RECORDED_FIELD not in _board(db)["task-feed"]   # nothing recorded yet


def test_an_unknown_stored_outcome_is_never_passed_on(honest):
    db = _seeded_db()
    next(t for t in db.tasks.rows if t["id"] == "task-feed")["status"] = "completed"
    db.task_completions.rows.append({"id": "odd", "task_id": "task-feed", "barn_id": "barn-1", "tenant_id": "default",
                                     "outcome": "__proto__", "voided": False, "server_received_at": "2026-12-01"})
    assert outcomes.RECORDED_FIELD not in _board(db)["task-feed"]


def test_two_live_closing_records_read_as_the_first_received():
    """Records made before the closing-claim index may hold two live closing rows: the first one received closed it."""
    db = _seeded_db()
    next(t for t in db.tasks.rows if t["id"] == "task-feed")["status"] = "completed"
    common = {"task_id": "task-feed", "barn_id": "barn-1", "tenant_id": "default", "voided": False}
    db.task_completions.rows.append({**common, "id": "later", "outcome": "issue", "server_received_at": "2026-12-02T08:00:00Z"})
    db.task_completions.rows.append({**common, "id": "first", "outcome": "done", "server_received_at": "2026-12-01T08:00:00Z"})
    assert _board(db)["task-feed"][outcomes.RECORDED_FIELD] == "done"


def test_another_barns_record_is_never_read():
    tasks = [{"id": "t1", "status": "completed"}]
    stored = [{"task_id": "t1", "outcome": "issue", "barn_id": "barn-1"}]

    class _Rows:
        def __init__(self, query):
            self.query = query

        def sort(self, *_):
            return self

        async def to_list(self, _length):
            # A stand-in that answers the query as asked: a read with no barn in it gets every barn's rows.
            return [r for r in stored if r["barn_id"] == self.query.get("barn_id", r["barn_id"])]

    class _DB:
        class task_completions:   # noqa: N801  (a stand-in collection)
            @staticmethod
            def find(query, _projection):
                return _Rows(query)

    asyncio.run(outcomes.decorate_recorded(_DB, "barn-2", tasks))
    assert outcomes.RECORDED_FIELD not in tasks[0]
    asyncio.run(outcomes.decorate_recorded(_DB, "barn-1", tasks))
    assert tasks[0][outcomes.RECORDED_FIELD] == "issue"

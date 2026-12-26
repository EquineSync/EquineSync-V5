"""G-134: a second person's record of a task whose first record stopped short finishes the first.

TaskEngine.complete_task stores a completion, then sets the task's status, then writes its event, with no
transaction. When the first request stops between those writes, a second person's record of the same task finds the
first as the task's closing record and is stored as a duplicate of it (`_as_duplicate`): found by its read, or by the
closing claim when the first lands between that read and its insert. On `main` it answers naming the first record and
writes neither: the task stays due though its record is stored (a dose given shows as due), and the record's event is
missing until the first person's device resends. Now it finishes the first record's status and event, once, before
it is stored. The answer keeps its shape.
"""
from __future__ import annotations

import asyncio

import pytest

from core import care_task_outcomes as outcomes
from core.care_lifecycle import LIVE_TASK_STATUSES
from task_engine import CompleteBody, TaskEngine

from .test_care_resends_finish_once import (  # noqa: F401  (mongo_keys is the fake's Mongo rules, autouse)
    CLOSING, _complete, _event_write_fails_once, _fails_once, _status_write_fails_once, _task, mongo_keys)
from .test_community_help import GROOM, MANAGER, _seeded_db

FAILS = {"event": _event_write_fails_once, "status": _status_write_fails_once}


def _second(db, task="task-feed", ccid="manager-feed-0301"):
    return asyncio.run(TaskEngine(db).complete_task(
        task, CompleteBody(client_completion_id=ccid, outcome="done"), MANAGER))


async def _first_attempt(monkeypatch, db, write, task="task-feed", ccid="groom-feed-0301"):
    """The first person's record is stored, then their request stops before the given write. Its record's id, and
    whether it stopped."""
    FAILS[write](monkeypatch, db)
    try:
        await TaskEngine(db).complete_task(task, CompleteBody(client_completion_id=ccid, outcome="done"), GROOM)
        stopped = False
    except RuntimeError:
        stopped = True
    first = [c["id"] for c in db.task_completions.rows if c.get("client_completion_id") == ccid]
    return (first or [None])[0], stopped


def _first_stops(monkeypatch, db, write, task="task-feed"):
    return asyncio.run(_first_attempt(monkeypatch, db, write, task=task))


def _second_after_first_lands(monkeypatch, db, write, task="task-feed"):
    """The second person's read finds no record; the first lands, then stops, before the second's insert, which then
    meets the first's closing claim (honest outcomes on). The second's answer and the first record's id."""
    monkeypatch.setenv(outcomes.ENV, "1")
    rows, real, first = db.task_completions, db.task_completions.insert_one, []

    async def insert_one(doc, session=None):
        if not first and doc.get("client_completion_id", "").startswith("manager-"):
            first.append(await _first_attempt(monkeypatch, db, write, task=task))
        return await real(doc, session=session)

    monkeypatch.setattr(rows, "insert_one", insert_one)
    answer = _second(db, task=task)
    (first_id, stopped), = first
    return answer, first_id, stopped


def _record(monkeypatch, db, path, write, task="task-feed"):
    if path == "read":
        first_id, stopped = _first_stops(monkeypatch, db, write, task=task)
        return _second(db, task=task), first_id, stopped
    return _second_after_first_lands(monkeypatch, db, write, task=task)


def _closing_events(db, task="task-feed"):
    return [(e["event_type"], e.get("_id")) for e in db.task_events.rows
            if e.get("task_id") == task and e["event_type"] in CLOSING]


@pytest.mark.parametrize("path", ["read", "claim"])
def test_a_second_record_after_the_first_ones_event_failed_writes_that_event(monkeypatch, path):
    db = _seeded_db()
    answer, first_id, stopped = _record(monkeypatch, db, path, "event")

    assert stopped
    assert _closing_events(db) == [("task.completed", "evt_" + first_id)]
    assert (answer["completion"]["id"], answer["deduped"], answer.get("duplicate_note_appended")) == (
        first_id, False, True)


@pytest.mark.parametrize("path", ["read", "claim"])
def test_a_second_record_after_the_first_ones_status_write_failed_closes_the_task(monkeypatch, path):
    db = _seeded_db()
    answer, first_id, stopped = _record(monkeypatch, db, path, "status")

    assert stopped
    assert (_task(db)["status"], _task(db).get("client_completion_id"), answer["task"]["status"]) == (
        "completed", "groom-feed-0301", "completed")
    assert _closing_events(db) == [("task.completed", "evt_" + first_id)]


def _dose(db):
    return next(t for t in db.tasks.rows if t["id"] == "task-med")


def test_a_dose_a_second_person_records_after_the_first_ones_status_write_failed_is_not_shown_as_due(monkeypatch):
    db = _seeded_db()
    answer, first_id, stopped = _record(monkeypatch, db, "read", "status", task="task-med")

    assert stopped
    assert (_dose(db)["status"], _dose(db)["status"] in LIVE_TASK_STATUSES, answer["task"]["status"]) == (
        "completed", False, "completed")
    assert _closing_events(db, "task-med") == [("task.completed", "evt_" + first_id)]


def test_a_dose_a_second_person_records_after_the_first_ones_event_failed_writes_that_event(monkeypatch):
    db = _seeded_db()
    answer, first_id, stopped = _record(monkeypatch, db, "read", "event", task="task-med")

    assert stopped
    assert _closing_events(db, "task-med") == [("task.completed", "evt_" + first_id)]
    assert (_dose(db)["status"], answer["task"]["status"]) == ("completed", "completed")


def test_a_second_record_whose_own_finish_stopped_is_finished_by_its_resend(monkeypatch):
    """The second request stops while finishing the first record; its resend finishes it."""
    db = _seeded_db()
    first_id, _ = _first_stops(monkeypatch, db, "status")
    _status_write_fails_once(monkeypatch, db)   # the second request's own status write for the first record
    try:
        _second(db)
    except RuntimeError:
        pass
    _second(db)   # the same request, resent

    assert (_task(db)["status"], _closing_events(db)) == ("completed", [("task.completed", "evt_" + first_id)])


def test_guard_a_second_record_and_the_first_ones_resend_write_one_event_between_them(monkeypatch):
    """Passes on main. Catches a second record that writes the first's event under an id of its own."""
    db = _seeded_db()
    first_id, _ = _first_stops(monkeypatch, db, "event")
    _second(db)
    _complete(db, "groom-feed-0301", "done")   # the first person's device resends

    assert _closing_events(db) == [("task.completed", "evt_" + first_id)]


def test_guard_a_second_record_of_a_task_recorded_whole_writes_no_event_and_leaves_it_as_it_was():
    """Passes on main. Catches a second record that writes an event of its own, or moves the task."""
    db = _seeded_db()
    first = _complete(db, "groom-feed-0301", "done")["completion"]
    before = dict(_task(db))

    answer = _second(db)

    assert _closing_events(db) == [("task.completed", "evt_" + first["id"])]
    assert _task(db) == before
    assert (answer["completion"]["id"], answer["deduped"], answer.get("duplicate_note_appended")) == (
        first["id"], False, True)
    duplicate = next(c for c in db.task_completions.rows if c.get("client_completion_id") == "manager-feed-0301")
    assert (duplicate.get("voided"), duplicate.get("voided_reason")) == (True, "duplicate_concurrent_completion")


def test_guard_a_second_record_writes_no_event_for_a_first_record_whose_event_has_an_older_id():
    """Passes on main. Catches a second record that looks the first's event up by the record's own id alone: an event
    written before events took that id is found only by the record it names."""
    db = _seeded_db()
    _complete(db, "groom-feed-0301", "done")
    for row in db.task_events.rows:   # as an event written before events took the completion's id
        if row.get("task_id") == "task-feed":
            row.pop("_id", None)
            row["id"] = "event-written-before-0301"

    _second(db)

    assert [kind for kind, _ in _closing_events(db)] == ["task.completed"]
    assert _task(db)["status"] == "completed"


def test_guard_a_second_record_leaves_a_task_closed_since_as_it_is(monkeypatch):
    """Passes on main. Catches finishing the first record over a status the task has taken since."""
    db = _seeded_db()
    _first_stops(monkeypatch, db, "status")
    next(t for t in db.tasks.rows if t["id"] == "task-feed")["status"] = "skipped"   # closed since by another way

    _second(db)

    assert _task(db)["status"] == "skipped"

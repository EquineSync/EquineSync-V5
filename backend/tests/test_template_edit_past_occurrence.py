"""A recurring task's time edited after that day's occurrence has passed gains no second, overdue task that day.

Without recurrence slots (CARE_RECURRENCE_ENABLED off), a kept task blocks only its own exact time, so the edit's
new time on a day already past was added as a second task, overdue at once (a second "Evening meds" dose). A
template that already has occurrences now never gains one in the past; a new template keeps its look-back.
Clock pinned through task_engine.now_utc. Fake DB, no network, no Mongo.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

import task_engine

from .test_care_task_reassignment import MANAGER, _client, _seeded_db

BODY = {"category": "custom", "title": "Evening meds", "linked_horse_ids": ["horse-1"], "rrule": "FREQ=DAILY",
        "dtstart": "2026-10-20T22:00:00+00:00", "default_assignee_user_id": "groom-1"}  # 18:00 EDT


@pytest.fixture
def clock(monkeypatch):
    state = {"now": datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)}
    monkeypatch.setattr(task_engine, "now_utc", lambda: state["now"])
    return state


def _times(db, tpl_id, before="2026-10-24"):
    return sorted(t["scheduled_at"][:16] for t in db.tasks.rows
                  if t.get("template_id") == tpl_id and t["scheduled_at"] < before)


@pytest.mark.parametrize("recurrence", ["", "1"])
def test_a_late_time_edit_adds_no_second_task_on_a_day_already_past(clock, monkeypatch, recurrence):
    monkeypatch.setenv("CARE_RECURRENCE_ENABLED", recurrence)
    db = _seeded_db()
    c = _client(db, MANAGER)
    tpl = c.post("/api/task-templates", json=BODY).json()["template"]
    clock["now"] = datetime(2026, 10, 21, 23, 30, tzinfo=timezone.utc)  # 19:30 EDT: the 21st's 18:00 has passed
    assert c.patch(f"/api/task-templates/{tpl['id']}", json={**BODY, "dtstart": "2026-10-20T23:00:00+00:00"}).status_code == 200
    times = _times(db, tpl["id"])
    assert [t for t in times if t.startswith("2026-10-21")] == ["2026-10-21T22:00"]  # the day's own task, no ghost
    assert "2026-10-22T23:00" in times and "2026-10-22T22:00" not in times  # later days move to the new time


def test_a_new_template_still_gets_todays_earlier_occurrence(clock, monkeypatch):
    monkeypatch.setenv("CARE_RECURRENCE_ENABLED", "")
    clock["now"] = datetime(2026, 10, 20, 23, 30, tzinfo=timezone.utc)  # after 18:00 EDT today
    db = _seeded_db()
    tpl = _client(db, MANAGER).post("/api/task-templates", json=BODY).json()["template"]
    assert _times(db, tpl["id"])[0] == "2026-10-20T22:00"  # the look-back for a new template is unchanged


def test_an_edit_before_the_days_time_still_moves_that_days_task(clock, monkeypatch):
    monkeypatch.setenv("CARE_RECURRENCE_ENABLED", "")
    db = _seeded_db()
    c = _client(db, MANAGER)
    tpl = c.post("/api/task-templates", json=BODY).json()["template"]
    clock["now"] = datetime(2026, 10, 21, 20, 0, tzinfo=timezone.utc)  # 16:00 EDT: the 21st's 18:00 is ahead
    assert c.patch(f"/api/task-templates/{tpl['id']}", json={**BODY, "dtstart": "2026-10-20T23:00:00+00:00"}).status_code == 200
    assert [t for t in _times(db, tpl["id"]) if t.startswith("2026-10-21")] == ["2026-10-21T23:00"]

"""A recurring task's edited time never gives a day a second dose, and never leaves a day with none.

Without recurrence slots (CARE_RECURRENCE_ENABLED off), a kept task blocks only its own exact time, so the edit's
new time landed beside the day's kept task (a second "Evening meds" dose, overdue at once when the new time had
passed). A barn-local day now holds no more of the template's tasks than the rule has that day; a day the edit
emptied still gets its new time; a new template keeps its look-back.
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


def _on(db, tpl_id, local_day):
    """The template's task times (UTC) on one barn-local date: days are counted in the barn's time zone."""
    from core.barn_clock import zone_for
    tz = zone_for(None)
    return sorted(t["scheduled_at"][:16] for t in db.tasks.rows if t.get("template_id") == tpl_id
                  and task_engine.parse_iso(t["scheduled_at"]).astimezone(tz).date().isoformat() == local_day)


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
    assert _on(db, tpl["id"], "2026-10-21") == ["2026-10-21T23:00"]


@pytest.mark.parametrize("recurrence", ["", "1"])
def test_moving_the_time_earlier_while_the_days_old_time_is_ahead_keeps_one_task(clock, monkeypatch, recurrence):
    monkeypatch.setenv("CARE_RECURRENCE_ENABLED", recurrence)
    db = _seeded_db()
    c = _client(db, MANAGER)
    tpl = c.post("/api/task-templates", json=BODY).json()["template"]
    clock["now"] = datetime(2026, 10, 21, 19, 0, tzinfo=timezone.utc)  # 15:00 EDT: the 21st's 18:00 is ahead
    assert c.patch(f"/api/task-templates/{tpl['id']}", json={**BODY, "dtstart": "2026-10-20T12:00:00+00:00"}).status_code == 200
    assert _on(db, tpl["id"], "2026-10-21") == ["2026-10-21T12:00"]  # one dose, not none


@pytest.mark.parametrize("recurrence", ["", "1"])
def test_a_later_time_on_a_day_whose_dose_has_passed_is_not_a_second_dose(clock, monkeypatch, recurrence):
    monkeypatch.setenv("CARE_RECURRENCE_ENABLED", recurrence)
    db = _seeded_db()
    c = _client(db, MANAGER)
    tpl = c.post("/api/task-templates", json=BODY).json()["template"]
    clock["now"] = datetime(2026, 10, 21, 23, 30, tzinfo=timezone.utc)  # 19:30 EDT: the 21st's 18:00 has passed
    assert c.patch(f"/api/task-templates/{tpl['id']}", json={**BODY, "dtstart": "2026-10-21T01:00:00+00:00"}).status_code == 200  # 21:00
    assert _on(db, tpl["id"], "2026-10-21") == ["2026-10-21T22:00"]
    assert "2026-10-23T01:00" in _times(db, tpl["id"], before="2026-10-24")  # the 22nd's 21:00 EDT


def test_a_rule_that_adds_a_time_of_day_still_gets_it_today(clock, monkeypatch):
    monkeypatch.setenv("CARE_RECURRENCE_ENABLED", "")
    db = _seeded_db()
    c = _client(db, MANAGER)
    tpl = c.post("/api/task-templates", json=BODY).json()["template"]
    clock["now"] = datetime(2026, 10, 21, 19, 0, tzinfo=timezone.utc)  # 15:00 EDT
    two = {**BODY, "rrule": "FREQ=DAILY;BYHOUR=8,18", "dtstart": "2026-10-20T12:00:00+00:00"}
    assert c.patch(f"/api/task-templates/{tpl['id']}", json=two).status_code == 200
    assert _on(db, tpl["id"], "2026-10-21") == ["2026-10-21T12:00", "2026-10-21T22:00"]


@pytest.mark.parametrize("recurrence", ["", "1"])
def test_dropping_a_time_of_day_keeps_the_remaining_dose(clock, monkeypatch, recurrence):
    monkeypatch.setenv("CARE_RECURRENCE_ENABLED", recurrence)
    db = _seeded_db()
    c = _client(db, MANAGER)
    two = {**BODY, "rrule": "FREQ=DAILY;BYHOUR=8,18", "dtstart": "2026-10-20T12:00:00+00:00"}
    tpl = c.post("/api/task-templates", json=two).json()["template"]
    clock["now"] = datetime(2026, 10, 21, 16, 0, tzinfo=timezone.utc)  # 12:00 EDT: 08:00 passed, 18:00 ahead
    assert c.patch(f"/api/task-templates/{tpl['id']}", json={**two, "rrule": "FREQ=DAILY;BYHOUR=18"}).status_code == 200
    assert _on(db, tpl["id"], "2026-10-21") == ["2026-10-21T12:00", "2026-10-21T22:00"]  # the evening dose stays


@pytest.mark.parametrize("recurrence", ["", "1"])
def test_yesterdays_earlier_task_counts_against_yesterday(clock, monkeypatch, recurrence):
    monkeypatch.setenv("CARE_RECURRENCE_ENABLED", recurrence)
    db = _seeded_db()
    c = _client(db, MANAGER)
    morning = {**BODY, "dtstart": "2026-10-19T12:00:00+00:00"}  # 08:00 EDT daily
    clock["now"] = datetime(2026, 10, 19, 11, 0, tzinfo=timezone.utc)
    tpl = c.post("/api/task-templates", json=morning).json()["template"]
    clock["now"] = datetime(2026, 10, 21, 16, 0, tzinfo=timezone.utc)  # 12:00 EDT on the 21st
    assert c.patch(f"/api/task-templates/{tpl['id']}", json={**morning, "dtstart": "2026-10-20T00:00:00+00:00"}).status_code == 200  # 20:00
    assert _on(db, tpl["id"], "2026-10-20") == ["2026-10-20T12:00"]  # no 20:00 ghost on the 20th



@pytest.mark.parametrize("recurrence", ["", "1"])
@pytest.mark.parametrize("new_start", ["2026-10-20T23:00:00+00:00", "2026-10-21T01:00:00+00:00"])  # 19:00, 21:00 EDT
def test_the_next_periodic_run_keeps_the_day_at_one_dose(clock, monkeypatch, recurrence, new_start):
    monkeypatch.setenv("CARE_RECURRENCE_ENABLED", recurrence)
    db = _seeded_db()
    c = _client(db, MANAGER)
    tpl = c.post("/api/task-templates", json=BODY).json()["template"]
    clock["now"] = datetime(2026, 10, 21, 23, 30, tzinfo=timezone.utc)  # 19:30 EDT: the 21st's 18:00 has passed
    assert c.patch(f"/api/task-templates/{tpl['id']}", json={**BODY, "dtstart": new_start}).status_code == 200
    clock["now"] = datetime(2026, 10, 21, 23, 31, tzinfo=timezone.utc)
    assert c.post("/api/tasks/materialize").status_code == 200  # the periodic run, a minute later
    assert _on(db, tpl["id"], "2026-10-21") == ["2026-10-21T22:00"]
    kept = next(t for t in db.tasks.rows if t["scheduled_at"].startswith("2026-10-21T22:00"))
    assert kept["rule_day_count"] == 1  # made under a one-a-day rule



@pytest.mark.parametrize("recurrence", ["", "1"])
@pytest.mark.parametrize("second", [{"title": "Evening meds (renamed)"}, {"rrule": "FREQ=DAILY;BYHOUR=19"}])
def test_a_second_edit_after_dropping_a_time_of_day_keeps_the_remaining_dose(clock, monkeypatch, recurrence, second):
    monkeypatch.setenv("CARE_RECURRENCE_ENABLED", recurrence)
    db = _seeded_db()
    c = _client(db, MANAGER)
    two = {**BODY, "rrule": "FREQ=DAILY;BYHOUR=8,18", "dtstart": "2026-10-20T12:00:00+00:00"}
    tpl = c.post("/api/task-templates", json=two).json()["template"]
    clock["now"] = datetime(2026, 10, 21, 16, 0, tzinfo=timezone.utc)  # 12:00 EDT
    one = {**two, "rrule": "FREQ=DAILY;BYHOUR=18"}
    assert c.patch(f"/api/task-templates/{tpl['id']}", json=one).status_code == 200
    clock["now"] = datetime(2026, 10, 21, 17, 0, tzinfo=timezone.utc)  # 13:00 EDT: a second edit
    assert c.patch(f"/api/task-templates/{tpl['id']}", json={**one, **second}).status_code == 200
    assert c.post("/api/tasks/materialize").status_code == 200
    day = _on(db, tpl["id"], "2026-10-21")
    assert len(day) == 2 and day[0] == "2026-10-21T12:00"  # the morning kept, and one evening dose


def test_tasks_made_before_counts_were_recorded_keep_exact_times(clock, monkeypatch):
    monkeypatch.setenv("CARE_RECURRENCE_ENABLED", "")
    db = _seeded_db()
    c = _client(db, MANAGER)
    tpl = c.post("/api/task-templates", json=BODY).json()["template"]
    for t in db.tasks.rows:
        t.pop("rule_day_count", None)  # as if made before this change
    clock["now"] = datetime(2026, 10, 21, 23, 30, tzinfo=timezone.utc)
    assert c.patch(f"/api/task-templates/{tpl['id']}", json={**BODY, "dtstart": "2026-10-20T23:00:00+00:00"}).status_code == 200
    assert _on(db, tpl["id"], "2026-10-21") == ["2026-10-21T22:00", "2026-10-21T23:00"]  # main's behaviour, unchanged



def test_a_day_entering_the_horizon_is_stamped_with_its_full_count(clock, monkeypatch):
    """The hourly run meets a day's 08:00 fourteen days ahead while its 18:00 is still past the horizon: the 08:00 must
    still say two a day, or dropping a time of day later would lose the evening dose."""
    from datetime import timedelta
    monkeypatch.setenv("CARE_RECURRENCE_ENABLED", "")
    clock["now"] = datetime(2026, 10, 7, 16, 0, tzinfo=timezone.utc)  # 12:00 EDT on 7 Oct
    db = _seeded_db()
    c = _client(db, MANAGER)
    two = {**BODY, "rrule": "FREQ=DAILY;BYHOUR=8,18", "dtstart": "2026-10-07T12:00:00+00:00"}
    tpl = c.post("/api/task-templates", json=two).json()["template"]
    while clock["now"] < datetime(2026, 10, 21, 16, 0, tzinfo=timezone.utc):  # the hourly run for fourteen days
        clock["now"] += timedelta(hours=1)
        assert c.post("/api/tasks/materialize").status_code == 200
    stamps = {t["scheduled_at"][:16]: t.get("rule_day_count") for t in db.tasks.rows if t.get("template_id") == tpl["id"]}
    assert stamps["2026-10-21T12:00"] == 2 and stamps["2026-10-21T22:00"] == 2
    assert c.patch(f"/api/task-templates/{tpl['id']}", json={**two, "rrule": "FREQ=DAILY;BYHOUR=18"}).status_code == 200
    assert _on(db, tpl["id"], "2026-10-21") == ["2026-10-21T12:00", "2026-10-21T22:00"]  # the evening dose stays

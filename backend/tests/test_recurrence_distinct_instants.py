"""One task per real instant (FF-21-R002). On the spring-forward day a rule's skipped 02:30 is the 03:30 instant
itself, so a rule naming both 02:30 and 03:30, or an hourly rule, used to make two tasks at once. Clock pinned through
task_engine.now_utc. Fake DB, no network, no Mongo.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

import task_engine

from .test_care_task_reassignment import MANAGER, _client, _seeded_db


def _day(db, tpl_id, local_day):
    from core.barn_clock import zone_for
    tz = zone_for(None)
    return sorted(t["scheduled_at"][:16] for t in db.tasks.rows if t.get("template_id") == tpl_id
                  and task_engine.parse_iso(t["scheduled_at"]).astimezone(tz).date().isoformat() == local_day)


@pytest.mark.parametrize("recurrence", ["1", ""])
def test_a_skipped_hour_and_the_next_make_one_task_at_their_shared_instant(monkeypatch, recurrence):
    monkeypatch.setenv("CARE_RECURRENCE_ENABLED", recurrence)
    monkeypatch.setattr(task_engine, "now_utc", lambda: datetime(2027, 3, 10, 12, 0, tzinfo=timezone.utc))
    db = _seeded_db()
    body = {"category": "custom", "title": "Night checks", "linked_horse_ids": ["horse-1"],
            "rrule": "FREQ=DAILY;BYHOUR=2,3;BYMINUTE=30", "dtstart": "2027-03-10T07:30:00+00:00",  # 02:30 EST
            "default_assignee_user_id": "groom-1"}
    tpl = _client(db, MANAGER).post("/api/task-templates", json=body).json()["template"]
    assert _day(db, tpl["id"], "2027-03-14") == ["2027-03-14T07:30"]  # 03:30 EDT once, not twice
    assert _day(db, tpl["id"], "2027-03-15") == ["2027-03-15T06:30", "2027-03-15T07:30"]  # an ordinary day: both


@pytest.mark.parametrize("recurrence", ["1", ""])
def test_a_periodic_run_after_does_not_add_the_twin(monkeypatch, recurrence):
    monkeypatch.setenv("CARE_RECURRENCE_ENABLED", recurrence)
    clock = {"now": datetime(2027, 3, 10, 12, 0, tzinfo=timezone.utc)}
    monkeypatch.setattr(task_engine, "now_utc", lambda: clock["now"])
    db = _seeded_db()
    c = _client(db, MANAGER)
    body = {"category": "custom", "title": "Night checks", "linked_horse_ids": ["horse-1"],
            "rrule": "FREQ=DAILY;BYHOUR=2,3;BYMINUTE=30", "dtstart": "2027-03-10T07:30:00+00:00",
            "default_assignee_user_id": "groom-1"}
    tpl = c.post("/api/task-templates", json=body).json()["template"]
    clock["now"] = datetime(2027, 3, 10, 13, 0, tzinfo=timezone.utc)
    assert c.post("/api/tasks/materialize").status_code == 200
    times = [t["scheduled_at"] for t in db.tasks.rows if t.get("template_id") == tpl["id"]]
    assert len(times) == len(set(times))


def test_distinct_keeps_order_and_drops_only_repeats():
    from core.care_recurrence import _distinct
    a, b = datetime(2027, 3, 14, 7, 30, tzinfo=timezone.utc), datetime(2027, 3, 14, 22, 30, tzinfo=timezone.utc)
    assert _distinct([a, a, b, a]) == [a, b]

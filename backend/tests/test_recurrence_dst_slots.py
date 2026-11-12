"""Recurrence slots across daylight-saving changes (FF-21-R002).

A slot is a barn-local date and a place among that day's occurrences. On the spring-forward day a rule's 02:30 does
not exist on the clock and lands at 03:30; its place must still be first, not counted after a phantom 02:30, or the
day's second occurrence takes the same place and is never made (a lost evening dose). On the fall-back day 01:30
happens twice on the clock but is still one occurrence. Clock pinned through task_engine.now_utc. Fake DB.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

import task_engine

from .test_care_task_reassignment import MANAGER, _client, _seeded_db


def _on(db, tpl_id, local_day):
    from core.barn_clock import zone_for
    tz = zone_for(None)
    return sorted((t["scheduled_at"][:16], t.get("occurrence_slot"))
                  for t in db.tasks.rows if t.get("template_id") == tpl_id
                  and task_engine.parse_iso(t["scheduled_at"]).astimezone(tz).date().isoformat() == local_day)


@pytest.fixture
def at(monkeypatch):
    def pin(when):
        monkeypatch.setattr(task_engine, "now_utc", lambda: when)
    return pin


@pytest.mark.parametrize("recurrence", ["1", ""])
def test_the_spring_forward_day_keeps_both_doses(at, monkeypatch, recurrence):
    monkeypatch.setenv("CARE_RECURRENCE_ENABLED", recurrence)
    at(datetime(2027, 3, 10, 12, 0, tzinfo=timezone.utc))
    db = _seeded_db()
    body = {"category": "custom", "title": "Meds", "linked_horse_ids": ["horse-1"],
            "rrule": "FREQ=DAILY;BYHOUR=2,18;BYMINUTE=30", "dtstart": "2027-03-10T07:30:00+00:00",  # 02:30 EST
            "default_assignee_user_id": "groom-1"}
    tpl = _client(db, MANAGER).post("/api/task-templates", json=body).json()["template"]
    day = _on(db, tpl["id"], "2027-03-14")
    assert [t for t, _ in day] == ["2027-03-14T07:30", "2027-03-14T22:30"]  # 03:30 EDT (the skipped 02:30) and 18:30
    if recurrence:
        assert [s for _, s in day] == ["2027-03-14#0", "2027-03-14#1"]


@pytest.mark.parametrize("recurrence", ["1", ""])
def test_the_fall_back_day_makes_its_repeated_hour_once(at, monkeypatch, recurrence):
    monkeypatch.setenv("CARE_RECURRENCE_ENABLED", recurrence)
    at(datetime(2026, 10, 28, 12, 0, tzinfo=timezone.utc))
    db = _seeded_db()
    body = {"category": "custom", "title": "Meds", "linked_horse_ids": ["horse-1"],
            "rrule": "FREQ=DAILY;BYHOUR=1,18;BYMINUTE=30", "dtstart": "2026-10-28T05:30:00+00:00",  # 01:30 EDT
            "default_assignee_user_id": "groom-1"}
    tpl = _client(db, MANAGER).post("/api/task-templates", json=body).json()["template"]
    day = _on(db, tpl["id"], "2026-11-01")
    assert len(day) == 2 and day[1][0] == "2026-11-01T23:30"  # one 01:30 and the 18:30 EST
    if recurrence:
        assert [s for _, s in day] == ["2026-11-01#0", "2026-11-01#1"]


def test_slots_rank_occurrences_by_their_real_instant():
    from core import care_recurrence
    from core.barn_clock import zone_for
    tz = zone_for(None)
    tpl = {"rrule": "FREQ=DAILY;BYHOUR=2,18;BYMINUTE=30", "dtstart": "2027-03-10T07:30:00+00:00"}
    occ = [datetime(2027, 3, 14, 7, 30, tzinfo=timezone.utc), datetime(2027, 3, 14, 22, 30, tzinfo=timezone.utc)]
    assert care_recurrence.slots_for(tpl, occ, tz) == [("2027-03-14#0", 2), ("2027-03-14#1", 2)]



def test_the_evening_dose_entering_the_horizon_later_is_still_made(at, monkeypatch):
    """The periodic run meets 14 Mar's 03:30 before its 18:30: the 18:30 must not find its place already taken."""
    monkeypatch.setenv("CARE_RECURRENCE_ENABLED", "1")
    at(datetime(2027, 2, 28, 8, 0, tzinfo=timezone.utc))  # horizon 14 Mar 08:00Z: the 07:30Z occurrence is in, 22:30Z not
    db = _seeded_db()
    c = _client(db, MANAGER)
    body = {"category": "custom", "title": "Meds", "linked_horse_ids": ["horse-1"],
            "rrule": "FREQ=DAILY;BYHOUR=2,18;BYMINUTE=30", "dtstart": "2027-02-28T07:30:00+00:00",
            "default_assignee_user_id": "groom-1"}
    tpl = c.post("/api/task-templates", json=body).json()["template"]
    assert [t for t, _ in _on(db, tpl["id"], "2027-03-14")] == ["2027-03-14T07:30"]
    at(datetime(2027, 2, 28, 23, 0, tzinfo=timezone.utc))  # the 18:30 now inside the horizon
    assert c.post("/api/tasks/materialize").status_code == 200
    assert _on(db, tpl["id"], "2027-03-14") == [("2027-03-14T07:30", "2027-03-14#0"), ("2027-03-14T22:30", "2027-03-14#1")]

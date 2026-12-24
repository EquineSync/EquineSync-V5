"""Deleting a care plan keeps a dose already missed on record (G-092).

Deleting a template (task_engine.delete_template) stops its plan: every instance still stored as scheduled is
cancelled, and a cancelled task is offered as work nowhere (G-090). That cancel also took instances whose window had
already closed. The missed-care sweep (core.care_lifecycle.sweep_missed_care, every fifteen minutes) records a task
only an hour after its window closes, the grace that leaves room for a late record, so a dose it had not yet reached
was never recorded as missed, and nobody was told.

Now the delete runs the same sweep over the plan's own instances first, with no grace (the delete takes away the
room the grace leaves), then cancels. Every instance whose window has closed is recorded as missed and announced to
the same people, once, by the same missed_at claim, even with a sweep running at the same moment. An instance still
in its window or still to come is cancelled with no record: the plan stopped before it was missed. A dose already
recorded is not recorded again, and another plan's instances are left to the sweep. The cancel never depends on
the sweep: if the sweep fails, the delete still cancels every instance and answers success. A miss lost then is a
smaller harm than a stopped dose offered as work.
Real app, normal JWTs, real MongoDB; the clock is pinned as in test_pulse_today_barn_day_ff01_r003.py.
"""
from __future__ import annotations

import asyncio

import httpx
import pytest

import task_engine
from tests.test_pulse_today_barn_day_ff01_r003 import (  # noqa: F401  (clock is a fixture)
    BARN, CENTRAL, _moment, _on_the_barns_clock, _task, _today, _world, clock)

PLAN = "g092_evening_dose"
OTHER_PLAN = "g092_other_dose"
MANAGER = "ff01r003pulse_manager"   # the manager _world signs in


def _at(hour, minute=0):
    return _on_the_barns_clock(_moment("evening"), CENTRAL, 0, hour, minute)


def _listed_today(client, headers):
    return {t["id"] for tasks in _today(client, headers)[0]["groups"].values() for t in tasks}


def _misses(db, task_id):
    return list(db.care_misses.find({"task_id": task_id}, {"_id": 0}))


def _notices(db, task_id):
    """The manager's missed-care notices that name this task (each notice lists the titles of its sweep's misses)."""
    return [n for n in db.notifications.find({"user_id": MANAGER, "event_type": "care.missed"}, {"_id": 0})
            if f"Synthetic {task_id}" in n["summary"]]


@pytest.fixture
def evening_doses(isolated_app_database, clock):  # noqa: F811
    """7 PM at the barn. The plan's doses: one whose window closed at 6:40 PM, twenty minutes ago, inside the
    sweep's hour of grace; one still in its window until 7:15 PM; one the sweep already recorded as missed; and one
    still to come tonight. Another plan has a dose whose window closed at 4:30 PM, that no sweep has reached yet."""
    db = isolated_app_database
    clock(_moment("evening"))
    headers = _world(db)
    for plan in (PLAN, OTHER_PLAN):
        db.task_templates.insert_one({"id": plan, "tenant_id": "default", "barn_id": BARN, "active": True,
                                      "title": f"Synthetic {plan}", "category": "medication"})
    for tid, plan, due, closes in (("closed", PLAN, _at(18, 10), _at(18, 40)),
                                   ("in_window", PLAN, _at(18, 45), _at(19, 15)),
                                   ("recorded", PLAN, _at(14), _at(14, 30)),
                                   ("future", PLAN, _at(21), _at(21, 30)),
                                   ("other_plan", OTHER_PLAN, _at(16), _at(16, 30))):
        _task(db, tid, due, category="medication")
        db.tasks.update_one({"id": tid}, {"$set": {"template_id": plan, "window_end": task_engine.iso(closes)}})
    stamped = task_engine.iso(_at(15, 45))
    db.tasks.update_one({"id": "recorded"}, {"$set": {"missed_at": stamped}})
    db.care_misses.insert_one({"id": "miss_g092_recorded", "tenant_id": "default", "barn_id": BARN,
                               "task_id": "recorded", "category": "medication", "missed_at": stamped,
                               "acknowledged_at": None})
    return db, headers, stamped


def _delete_the_plan(client, headers):
    response = client.delete(f"/api/task-templates/{PLAN}", headers=headers)
    assert response.status_code == 200, response.text[:300]


def _cancelled_with(db, task_id):
    task = db.tasks.find_one({"id": task_id})
    return task["status"], task.get("missed_at")


def test_a_dose_whose_window_closed_twenty_minutes_ago_is_recorded_once_and_off_today(client, evening_doses):
    """Inside the sweep's grace, but the delete takes away the room for a late record: one miss, one notice, however
    often the delete runs, and Today offers the dose nowhere."""
    db, headers, _ = evening_doses
    assert {"closed", "in_window", "future"} <= _listed_today(client, headers)

    _delete_the_plan(client, headers)
    _delete_the_plan(client, headers)

    [miss] = _misses(db, "closed")
    assert _cancelled_with(db, "closed") == ("cancelled", miss["missed_at"])
    assert (miss["barn_id"], miss["category"], miss["acknowledged_at"]) == (BARN, "medication", None)
    assert [n["event_id"] for n in _notices(db, "closed")] == [miss["id"]]
    assert "closed" not in _listed_today(client, headers)


def test_a_dose_still_in_its_window_is_cancelled_with_no_record(client, evening_doses):
    """The plan stopped before the dose was missed."""
    db, headers, _ = evening_doses
    _delete_the_plan(client, headers)
    assert _cancelled_with(db, "in_window") == ("cancelled", None)
    assert (_misses(db, "in_window"), _notices(db, "in_window")) == ([], [])
    assert "in_window" not in _listed_today(client, headers)


def test_a_delete_racing_the_sweep_records_one_miss(client, evening_doses):
    """A dose past the sweep's grace too, so the barn's sweep and the delete both reach it at once: the missed_at
    claim lets one of them record it and tell the manager, never both."""
    from core import care_lifecycle
    from core.db import db as app_db
    db, headers, _ = evening_doses
    db.tasks.update_one({"id": "closed"}, {"$set": {"window_end": task_engine.iso(_at(16, 40))}})

    async def both():
        transport = httpx.ASGITransport(app=client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as api:
            return await asyncio.gather(
                api.delete(f"/api/task-templates/{PLAN}", headers=headers),
                care_lifecycle.sweep_missed_care(app_db, tenant_id="default", now=_moment("evening"), barn_id=BARN))
    deleted, _ = client.portal.call(both)
    assert deleted.status_code == 200, deleted.text[:300]

    [miss] = _misses(db, "closed")
    assert _cancelled_with(db, "closed") == ("cancelled", miss["missed_at"])
    assert len(_notices(db, "closed")) == 1


def test_a_dose_the_sweep_already_recorded_is_not_recorded_again(client, evening_doses):
    """Its one miss record and its stamp stay as the sweep left them."""
    db, headers, stamped = evening_doses
    _delete_the_plan(client, headers)
    assert [m["id"] for m in _misses(db, "recorded")] == ["miss_g092_recorded"]
    assert _cancelled_with(db, "recorded") == ("cancelled", stamped)
    assert _notices(db, "recorded") == []


def test_a_future_dose_is_cancelled_with_no_record(client, evening_doses):
    """The plan is stopped, so tonight's dose is no longer due and nothing was missed."""
    db, headers, _ = evening_doses
    _delete_the_plan(client, headers)
    assert _cancelled_with(db, "future") == ("cancelled", None)
    assert (_misses(db, "future"), _notices(db, "future")) == ([], [])
    assert "future" not in _listed_today(client, headers)


def test_another_plans_dose_is_left_to_the_sweep(client, evening_doses):
    """Deleting one plan records and cancels only that plan's doses."""
    db, headers, _ = evening_doses
    _delete_the_plan(client, headers)
    assert _cancelled_with(db, "other_plan") == ("scheduled", None)
    assert (_misses(db, "other_plan"), _notices(db, "other_plan")) == ([], [])


def test_a_sweep_that_fails_still_cancels_every_instance(client, evening_doses, monkeypatch):
    """The cancel never depends on the miss check. The plan already reads as deleted, so nobody would retry, and its
    doses would stay on offer."""
    from core import care_lifecycle
    db, headers, _ = evening_doses

    async def fails(*args, **kwargs):
        raise RuntimeError("synthetic sweep failure")
    monkeypatch.setattr(care_lifecycle, "sweep_missed_care", fails)

    _delete_the_plan(client, headers)
    assert {t["id"]: t["status"] for t in db.tasks.find({"template_id": PLAN})} == {
        "closed": "cancelled", "in_window": "cancelled", "recorded": "cancelled", "future": "cancelled"}
    assert not {"closed", "in_window", "future"} & _listed_today(client, headers)

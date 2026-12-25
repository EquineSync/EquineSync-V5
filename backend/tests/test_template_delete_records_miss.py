"""Deleting a care plan stops every instance still live and keeps a dose already missed on record (G-092).

Deleting a template (task_engine.delete_template) stops its plan: every instance still live is cancelled, and Today
leaves a cancelled task off (G-090). Live means scheduled, set back to due or overdue by a voided record, or partly
given and so in progress. The missed-care sweep (core.care_lifecycle.sweep_missed_care, every fifteen minutes) records
a live task only an hour after its window closes, and never sweeps a cancelled one.

So the delete first runs the same sweep over the same instances, with no grace: one definition of live
(core.care_lifecycle.LIVE_TASK_STATUSES) serves both. Every instance whose window has closed is recorded as missed and
announced to the same people, once, by the same missed_at claim, which takes only a task still live. One still in its
window or still to come is cancelled with no record. Records already made stay as they were: a part given and a voided
record are kept. A dose already recorded as missed is not recorded again, another plan's instances are left to the
sweep, and a late record from a page opened before the delete is still stored, except on turnout, whose own rule
refuses a record on a cancelled task. If the sweep fails, the failure is logged, and the delete still cancels every
instance and answers success.
Real app, normal JWTs, real MongoDB; the clock is pinned as in test_pulse_today_barn_day_ff01_r003.py.
"""
from __future__ import annotations

import asyncio
import functools
import logging
from datetime import timezone

import httpx
import pytest

import task_engine
from core import care_task_outcomes
from tests.test_pulse_today_barn_day_ff01_r003 import (  # noqa: F401  (clock is a fixture)
    BARN, CENTRAL, _moment, _on_the_barns_clock, _task, _today, _world, clock)

PLAN = "g092_evening_dose"
OTHER_PLAN = "g092_other_dose"
TURNOUT_PLAN = "g092_evening_turnout"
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
def evening_doses(client, isolated_app_database, clock):  # noqa: F811
    """7 PM at the barn. The plan's doses: one whose window closed at 6:40 PM, twenty minutes ago, inside the
    sweep's hour of grace; one still in its window until 7:15 PM; one whose window closed at 2:30 PM, which the
    barn's sweep recorded as missed at 3:45 PM; and one still to come tonight. Another plan has a dose whose window
    closed at 4:30 PM, that no sweep has reached yet."""
    from core import care_lifecycle
    from core.db import db as app_db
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
    swept = client.portal.call(functools.partial(
        care_lifecycle.sweep_missed_care, app_db, tenant_id="default", now=_at(15, 45).astimezone(timezone.utc),
        barn_id=BARN))   # the sweep compares window_end as UTC ISO text
    assert swept == 1
    return db, headers, db.tasks.find_one({"id": "recorded"})["missed_at"]


def _delete_the_plan(client, headers):
    response = client.delete(f"/api/task-templates/{PLAN}", headers=headers)
    assert response.status_code == 200, response.text[:300]


def _cancelled_with(db, task_id):
    task = db.tasks.find_one({"id": task_id})
    return task["status"], task.get("missed_at")


def _dose(db, task_id, opens, closes):
    """One more of the plan's doses, open from `opens` until `closes`."""
    _task(db, task_id, opens, category="medication")
    db.tasks.update_one({"id": task_id}, {"$set": {"template_id": PLAN, "window_start": task_engine.iso(opens),
                                                   "window_end": task_engine.iso(closes)}})


def _record(client, db, headers, task_id, key, outcome="done", **payload):
    response = client.post(f"/api/tasks/{task_id}/complete", headers=headers, json={
        "client_completion_id": key, "outcome": outcome, "payload_actual": {"amount": "2 g", **payload}})
    assert response.status_code == 200, response.text[:300]
    return db.task_completions.find_one({"task_id": task_id, "client_completion_id": key}, {"_id": 0})


def _void(client, headers, task_id, completion_id):
    response = client.post(f"/api/tasks/{task_id}/void", headers=headers, json={
        "reason": "recorded against the wrong horse", "expected_completion_id": completion_id})
    assert response.status_code == 200, response.text[:300]


def _records(db, task_id):
    """Each care record of the task, as (id, voided)."""
    return [(c["id"], bool(c.get("voided"))) for c in db.task_completions.find({"task_id": task_id}, {"_id": 0})]


@pytest.fixture
def partial_outcomes(monkeypatch):
    """A part given leaves its task open, in progress, while honest outcomes are on (FF-21-R004)."""
    monkeypatch.setenv(care_task_outcomes.ENV, "true")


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


def test_a_delete_with_the_barns_sweep_alongside_records_one_miss(client, evening_doses):
    """A dose past the sweep's grace too, so the barn's own sweep, run alongside the delete, reaches it as well: it is
    recorded once and the manager told once. That two claims at the same instant record one miss is tested in
    test_care_c79_missed_care_notices.py."""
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


def test_a_late_record_is_still_stored_and_its_miss_stays_open(client, evening_doses):
    """A page opened before the delete can still record the dose. The record is stored and the task reads as its
    outcome, as for any cancelled task, and the miss the delete recorded stays open for the manager to acknowledge."""
    db, headers, _ = evening_doses
    _delete_the_plan(client, headers)
    [miss] = _misses(db, "closed")

    late = client.post("/api/tasks/closed/complete", headers=headers, json={
        "client_completion_id": "g092-late", "outcome": "done", "payload_actual": {"amount": "2 g"}})
    assert late.status_code == 200, late.text[:300]
    assert [c["client_completion_id"] for c in db.task_completions.find({"task_id": "closed"}, {"_id": 0})] == [
        "g092-late"]
    assert db.tasks.find_one({"id": "closed"})["status"] == "completed"
    assert db.care_misses.find_one({"id": miss["id"]}, {"_id": 0})["acknowledged_at"] is None


def test_a_dose_the_sweep_already_recorded_is_not_recorded_again(client, evening_doses):
    """Its one miss record, its stamp and its one notice stay as the sweep left them."""
    db, headers, stamped = evening_doses
    [earlier] = _misses(db, "recorded")
    assert earlier["missed_at"] == stamped
    _delete_the_plan(client, headers)
    assert [m["id"] for m in _misses(db, "recorded")] == [earlier["id"]]
    assert _cancelled_with(db, "recorded") == ("cancelled", stamped)
    assert [n["event_id"] for n in _notices(db, "recorded")] == [earlier["id"]]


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


def test_a_dose_voided_after_its_window_closed_is_recorded_missed_and_cancelled(client, evening_doses):
    """A void sets the task back to the status its times give, and stores it: overdue, once the window has closed. The
    delete records it as missed at once and cancels it, and the voided record stays as it was."""
    db, headers, _ = evening_doses
    _dose(db, "voided_overdue", _at(18), _at(18, 30))
    record = _record(client, db, headers, "voided_overdue", "g092-voided-overdue")
    _void(client, headers, "voided_overdue", record["id"])
    assert db.tasks.find_one({"id": "voided_overdue"})["status"] == "overdue"
    assert "voided_overdue" in _listed_today(client, headers)

    _delete_the_plan(client, headers)
    [miss] = _misses(db, "voided_overdue")
    assert _cancelled_with(db, "voided_overdue") == ("cancelled", miss["missed_at"])
    assert [n["event_id"] for n in _notices(db, "voided_overdue")] == [miss["id"]]
    assert _records(db, "voided_overdue") == [(record["id"], True)]
    assert "voided_overdue" not in _listed_today(client, headers)


def test_a_dose_voided_inside_its_window_is_cancelled_with_no_record(client, evening_doses):
    """Voided while its window is open, a dose is stored as due. The delete cancels it and records no miss."""
    db, headers, _ = evening_doses
    _dose(db, "voided_due", _at(18, 50), _at(19, 20))
    record = _record(client, db, headers, "voided_due", "g092-voided-due")
    _void(client, headers, "voided_due", record["id"])
    assert db.tasks.find_one({"id": "voided_due"})["status"] == "due"
    assert "voided_due" in _listed_today(client, headers)

    _delete_the_plan(client, headers)
    assert _cancelled_with(db, "voided_due") == ("cancelled", None)
    assert (_misses(db, "voided_due"), _notices(db, "voided_due")) == ([], [])
    assert _records(db, "voided_due") == [(record["id"], True)]
    assert "voided_due" not in _listed_today(client, headers)


def test_a_partly_given_dose_past_its_window_is_recorded_missed_and_cancelled(client, evening_doses, partial_outcomes):
    """The rest of the dose stops being offered, and the part given keeps its record. Its window has closed, so the
    dose is recorded as missed at once."""
    db, headers, _ = evening_doses
    _dose(db, "part_closed", _at(18), _at(18, 30))
    part = _record(client, db, headers, "part_closed", "g092-part-closed", outcome="partial", amount="1 g",
                   reason="took half")
    assert db.tasks.find_one({"id": "part_closed"})["status"] == "in_progress"
    assert "part_closed" in _listed_today(client, headers)

    _delete_the_plan(client, headers)
    [miss] = _misses(db, "part_closed")
    assert _cancelled_with(db, "part_closed") == ("cancelled", miss["missed_at"])
    assert [n["event_id"] for n in _notices(db, "part_closed")] == [miss["id"]]
    assert _records(db, "part_closed") == [(part["id"], False)]
    assert "part_closed" not in _listed_today(client, headers)


def test_a_partly_given_dose_inside_its_window_is_cancelled_with_no_record(client, evening_doses, partial_outcomes):
    """The rest of the dose stops being offered and the part given keeps its record. Its window is still open, so
    nothing was missed."""
    db, headers, _ = evening_doses
    _dose(db, "part_open", _at(18, 45), _at(19, 15))
    part = _record(client, db, headers, "part_open", "g092-part-open", outcome="partial", amount="1 g",
                   reason="took half")
    assert db.tasks.find_one({"id": "part_open"})["status"] == "in_progress"
    assert "part_open" in _listed_today(client, headers)

    _delete_the_plan(client, headers)
    assert _cancelled_with(db, "part_open") == ("cancelled", None)
    assert (_misses(db, "part_open"), _notices(db, "part_open")) == ([], [])
    assert _records(db, "part_open") == [(part["id"], False)]
    assert "part_open" not in _listed_today(client, headers)


def test_a_sweep_that_fails_still_cancels_every_instance(client, evening_doses, monkeypatch, caplog):
    """The cancel never depends on the miss check: a failing check is logged, and every instance is still
    cancelled."""
    from core import care_lifecycle
    db, headers, _ = evening_doses

    async def fails(*args, **kwargs):
        raise RuntimeError("synthetic sweep failure")
    monkeypatch.setattr(care_lifecycle, "sweep_missed_care", fails)

    with caplog.at_level(logging.ERROR, logger="task_engine"):
        _delete_the_plan(client, headers)
    [logged] = [r for r in caplog.records if r.name == "task_engine" and PLAN in r.getMessage()]
    assert logged.getMessage().startswith(f"missed-care check failed while deleting template {PLAN}")
    assert logged.exc_info[1].args == ("synthetic sweep failure",)
    assert {t["id"]: t["status"] for t in db.tasks.find({"template_id": PLAN})} == {
        "closed": "cancelled", "in_window": "cancelled", "recorded": "cancelled", "future": "cancelled"}
    assert not {"closed", "in_window", "future"} & _listed_today(client, headers)


def test_a_dose_recorded_after_the_sweep_reads_it_is_not_recorded_missed(client, evening_doses):
    """The sweep reads the live tasks, then claims each one. A dose recorded between the read and the claim is no
    longer live, so its claim takes nothing: no miss, no stamp and no notice, and the dose reads as given. The other
    plan's dose, read in the same sweep and still live, is claimed."""
    from core import care_lifecycle
    from core.db import db as app_db
    db, headers, _ = evening_doses

    async def sweep_with_a_record_after_its_read():
        transport = httpx.ASGITransport(app=client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as api:

            class Read:
                """The sweep's read of the live tasks; the dose is recorded once it has returned."""
                def __init__(self, cursor):
                    self.cursor = cursor

                def sort(self, *args, **kwargs):
                    self.cursor = self.cursor.sort(*args, **kwargs)
                    return self

                async def to_list(self, length):
                    rows = await self.cursor.to_list(length)
                    recorded = await api.post("/api/tasks/closed/complete", headers=headers, json={
                        "client_completion_id": "g092-after-read", "outcome": "done",
                        "payload_actual": {"amount": "2 g"}})
                    assert recorded.status_code == 200, recorded.text[:300]
                    return rows

            class Tasks:
                def find(self, *args, **kwargs):
                    return Read(app_db.tasks.find(*args, **kwargs))

                def __getattr__(self, name):
                    return getattr(app_db.tasks, name)

            class Database:
                tasks = Tasks()

                def __getattr__(self, name):
                    return getattr(app_db, name)

                def __getitem__(self, name):
                    return app_db[name]

            return await care_lifecycle.sweep_missed_care(Database(), tenant_id="default", now=_moment("evening"),
                                                          grace_minutes=0, barn_id=BARN)

    assert client.portal.call(sweep_with_a_record_after_its_read) == 1
    task = db.tasks.find_one({"id": "closed"})
    assert (task["status"], task.get("missed_at")) == ("completed", None)
    assert (_misses(db, "closed"), _notices(db, "closed")) == ([], [])
    assert len(_misses(db, "other_plan")) == 1


def test_a_late_turnout_record_on_a_deleted_plan_is_refused_and_nothing_is_stored(client, evening_doses):
    """Turnout keeps its own rule: a record on a cancelled turnout task is refused. A turnout plan's instances set back
    to overdue or due by a voided record are cancelled with the plan, so a record from a page opened before the delete
    is refused with the turnout lane's words and stores nothing, and the voided record stays as it was."""
    from core import recovery_turnout
    db, headers, _ = evening_doses
    db.task_templates.insert_one({"id": TURNOUT_PLAN, "tenant_id": "default", "barn_id": BARN, "active": True,
                                  "title": f"Synthetic {TURNOUT_PLAN}", "category": "turnout_out"})
    pages = {}
    for task_id, opens, closes, status in (("turnout_overdue", _at(17), _at(17, 30), "overdue"),
                                           ("turnout_due", _at(18, 50), _at(19, 20), "due")):
        _task(db, task_id, opens, category="turnout_out")
        db.tasks.update_one({"id": task_id}, {"$set": {"template_id": TURNOUT_PLAN,
                                                       "window_start": task_engine.iso(opens),
                                                       "window_end": task_engine.iso(closes)}})
        source = recovery_turnout.source_version(db.tasks.find_one({"id": task_id}, {"_id": 0}))
        recorded = client.post(f"/api/tasks/{task_id}/complete", headers=headers, json={
            "client_completion_id": f"g092-{task_id}", "turnout_source_version": source, "outcome": "done"})
        assert recorded.status_code == 200, recorded.text[:300]
        [(record_id, _)] = _records(db, task_id)
        _void(client, headers, task_id, record_id)
        assert db.tasks.find_one({"id": task_id})["status"] == status
        pages[task_id] = (source, record_id)

    deleted = client.delete(f"/api/task-templates/{TURNOUT_PLAN}", headers=headers)
    assert deleted.status_code == 200, deleted.text[:300]

    for task_id, (source, record_id) in pages.items():
        assert db.tasks.find_one({"id": task_id})["status"] == "cancelled"
        late = client.post(f"/api/tasks/{task_id}/complete", headers=headers, json={
            "client_completion_id": f"g092-{task_id}-late", "turnout_source_version": source, "outcome": "done"})
        assert late.status_code == 409, late.text[:300]
        assert late.json()["detail"] == "The turnout source changed. Review the original input before recording work"
        assert _records(db, task_id) == [(record_id, True)]
        assert db.tasks.find_one({"id": task_id})["status"] == "cancelled"

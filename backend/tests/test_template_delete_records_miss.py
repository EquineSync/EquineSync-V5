"""Deleting a care plan stops every instance still live, and a dose whose window had closed is still owed (G-092).

Deleting a template (task_engine.delete_template) stops its plan. Every instance still live is cancelled, and Today
leaves a cancelled task off (G-090). Live means scheduled, set back to due or overdue by a voided record, or partly
given and so in progress (core.care_lifecycle.LIVE_TASK_STATUSES). Each instance the delete cancels is stamped with the
delete's moment, in `plan_deleted_at`. Records already made stay as they were: given and skipped doses keep their
status, a part given and a voided record are kept, and a dose already recorded as missed keeps its one miss. A given or
skipped dose takes the same stamp, with its status unchanged, so a void of its record later cancels it as the delete
would have, unless the plan is brought back first (G-129, tests/test_void_after_plan_delete.py).

Nothing is recorded at the delete. A stamped dose whose window had closed by then is owed, as a live one is. The
missed-care sweep (core.care_lifecycle.sweep_missed_care, every fifteen minutes) checks it at the same window end plus
an hour's grace. It records the dose as missed, once, and tells the same people, only if no closing record has landed.

A record is stored however late its device time. One that syncs within the grace closes the dose, so the dose is never
recorded missed. One that syncs after the grace is stored, and the miss stays open. A dose in its window or still to
come at the delete is never recorded missed.

Turnout is left out of that check. Its own rule refuses a record on a cancelled task, so a deleted turnout plan's
instances are cancelled with no miss.

Real app, normal JWTs, real MongoDB. The clock is pinned as in test_pulse_today_barn_day_ff01_r003.py, at 7 PM barn time
on 15 January 2031, when the delete runs.
"""
from __future__ import annotations

import functools
from datetime import timezone

import httpx
import pytest

import task_engine
from core import care_dose_outcomes, care_task_outcomes
from tests.test_pulse_today_barn_day_ff01_r003 import (  # noqa: F401  (clock is a fixture)
    BARN, CENTRAL, _moment, _on_the_barns_clock, _task, _today, _world, clock)

PLAN = "g092_evening_dose"
OTHER_PLAN = "g092_other_dose"
TURNOUT_PLAN = "g092_evening_turnout"
MANAGER = "ff01r003pulse_manager"   # the manager _world signs in
STAMP = "plan_deleted_at"   # core.care_lifecycle.PLAN_DELETED_FIELD
DELETED_AT = task_engine.iso(_moment("evening"))   # the pinned clock when the delete runs


def _at(hour, minute=0):
    return _on_the_barns_clock(_moment("evening"), CENTRAL, 0, hour, minute)


def _utc(hour, minute=0):
    return _at(hour, minute).astimezone(timezone.utc)


def _listed_today(client, headers):
    return {t["id"] for tasks in _today(client, headers)[0]["groups"].values() for t in tasks}


def _misses(db, task_id):
    return list(db.care_misses.find({"task_id": task_id}, {"_id": 0}))


def _one_miss(db, task_id):
    misses = _misses(db, task_id)
    assert len(misses) == 1, misses
    return misses[0]


def _notices(db, task_id):
    """The manager's missed-care notices that name this task (a notice names up to four of its sweep's misses)."""
    return [n for n in db.notifications.find({"user_id": MANAGER, "event_type": "care.missed"}, {"_id": 0})
            if f"Synthetic {task_id}" in n["summary"]]


def _told_once(db, task_id, miss):
    """One missed-care notice names this dose. A notice names up to four of the misses its sweep recorded in the barn
    and carries the id of the first by scheduled time, so its id is that miss's, not always this dose's."""
    notices = _notices(db, task_id)
    assert len(notices) == 1, notices
    first = db.care_misses.find_one({"barn_id": miss["barn_id"], "missed_at": miss["missed_at"]}, {"_id": 0},
                                    sort=[("scheduled_at", 1)])
    assert notices[0]["event_id"] == first["id"], (notices[0], first, miss)


def _sweep(client, hour, minute=0):
    """The barn's own sweep, with its hour of grace, at that time tonight: how many doses it recorded. The sweep
    compares window_end as UTC ISO text, as its callers pass it."""
    from core import care_lifecycle
    from core.db import db as app_db
    return client.portal.call(functools.partial(
        care_lifecycle.sweep_missed_care, app_db, tenant_id="default", now=_utc(hour, minute), barn_id=BARN))


def _dose(db, task_id, opens, closes, plan=PLAN):
    """One of a plan's doses, open from `opens` until `closes`."""
    _task(db, task_id, opens, category="medication")
    db.tasks.update_one({"id": task_id}, {"$set": {"template_id": plan, "window_start": task_engine.iso(opens),
                                                   "window_end": task_engine.iso(closes)}})


def _record(client, db, headers, task_id, key, outcome="done", given_at=None, **payload):
    """A care record as a device sends it: `given_at` is the device's time, else the server dates it."""
    body = {"client_completion_id": key, "outcome": outcome, "payload_actual": {"amount": "2 g", **payload}}
    if given_at is not None:
        body["completed_at"] = task_engine.iso(given_at)
    response = client.post(f"/api/tasks/{task_id}/complete", headers=headers, json=body)
    assert response.status_code == 200, response.text[:300]
    return db.task_completions.find_one({"task_id": task_id, "client_completion_id": key}, {"_id": 0})


def _sync(client, db, headers, clock, task_id, key, *, given_at, lands_at):  # noqa: F811
    """A record made offline at `given_at`, which reaches the server at `lands_at`."""
    clock(lands_at)
    return _record(client, db, headers, task_id, key, given_at=given_at)


@pytest.fixture
def evening_doses(client, isolated_app_database, clock, monkeypatch):  # noqa: F811
    """7 PM at the barn, when the delete runs. The plan's doses:
    - closed: its window closed at 6:40 PM, twenty minutes ago, inside the sweep's hour of grace;
    - synced: its window closed at 6:35 PM; it was given on time on a device with no signal, and its record has not
      synced yet;
    - in_window: still in its window until 7:15 PM;
    - recorded: its window closed at 2:30 PM, and the barn's sweep recorded it as missed at 3:45 PM;
    - future: still to come tonight;
    - given at 5:10 PM, and skipped at 5:20 PM.
    Another plan has a dose whose window closed at 4:30 PM, which no sweep has reached yet. The pinned day is years
    ahead of the server's real clock, and C58's check refuses a dose's device time ahead of it, so that check is off,
    as it is by default."""
    monkeypatch.delenv(care_dose_outcomes.ENV, raising=False)
    db = isolated_app_database
    clock(_utc(19))
    headers = _world(db)
    for plan in (PLAN, OTHER_PLAN):
        db.task_templates.insert_one({"id": plan, "tenant_id": "default", "barn_id": BARN, "active": True,
                                      "title": f"Synthetic {plan}", "category": "medication"})
    for tid, plan, opens, closes in (("closed", PLAN, _at(18, 10), _at(18, 40)),
                                     ("synced", PLAN, _at(18, 5), _at(18, 35)),
                                     ("in_window", PLAN, _at(18, 45), _at(19, 15)),
                                     ("recorded", PLAN, _at(14), _at(14, 30)),
                                     ("future", PLAN, _at(21), _at(21, 30)),
                                     ("given", PLAN, _at(17), _at(17, 30)),
                                     ("skipped", PLAN, _at(17, 15), _at(17, 45)),
                                     ("other_plan", OTHER_PLAN, _at(16), _at(16, 30))):
        _dose(db, tid, opens, closes, plan)
    assert _sweep(client, 15, 45) == 1
    _record(client, db, headers, "given", "g092-given", given_at=_utc(17, 10))
    _record(client, db, headers, "skipped", "g092-skipped", outcome="skipped", given_at=_utc(17, 20))
    assert (db.tasks.find_one({"id": "given"})["status"], db.tasks.find_one({"id": "skipped"})["status"]) == (
        "completed", "skipped")
    return db, headers, _one_miss(db, "recorded")


def _delete_the_plan(client, headers, plan=PLAN):
    response = client.delete(f"/api/task-templates/{plan}", headers=headers)
    assert response.status_code == 200, response.text[:300]


def _cancelled_with(db, task_id):
    task = db.tasks.find_one({"id": task_id})
    return task["status"], task.get("missed_at")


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


def test_a_dose_whose_window_closed_before_the_delete_is_recorded_missed_at_its_grace_unless_a_record_lands_first(
        client, evening_doses, clock):  # noqa: F811
    """The delete cancels and stamps every live dose of the plan, and records nothing. At 7:45 PM, past the hour after
    its window closed, the barn's sweep records the 6:40 PM dose as missed, once, and tells the manager once, however
    often the delete and the sweep run.

    These are never recorded missed:
    - the 6:35 PM dose, whose on-time record syncs at 7:20 PM, inside its hour, and closes it;
    - the dose in its window at the delete, recorded at 7:10 PM (a device time after the delete) and synced at 7:25 PM;
    - tonight's dose still to come.
    The given and skipped doses keep their status and take the stamp (G-129); the dose already recorded missed keeps its
    one miss, and the other plan's dose keeps what it had. A dose cancelled with no stamp, as a plan deleted before the
    stamp was written left its instances, is never recorded missed either."""
    db, headers, earlier = evening_doses
    _dose(db, "cancelled_before", _at(16, 10), _at(16, 40), OTHER_PLAN)
    db.tasks.update_one({"id": "cancelled_before"}, {"$set": {"status": "cancelled"}})
    stopped = {"closed", "synced", "in_window", "future", "recorded"}
    assert stopped - {"recorded"} <= _listed_today(client, headers)

    _delete_the_plan(client, headers)
    _delete_the_plan(client, headers)

    tasks = {t["id"]: t for t in db.tasks.find({}, {"_id": 0})}
    assert {tid: (tasks[tid]["status"], tasks[tid].get(STAMP)) for tid in stopped} == {
        tid: ("cancelled", DELETED_AT) for tid in stopped}
    assert {tid: (tasks[tid]["status"], STAMP in tasks[tid]) for tid in ("given", "skipped", "other_plan")} == {
        "given": ("completed", True), "skipped": ("skipped", True), "other_plan": ("scheduled", False)}
    assert not stopped & _listed_today(client, headers)
    assert (_misses(db, "closed"), _misses(db, "synced")) == ([], [])

    synced = _sync(client, db, headers, clock, "synced", "g092-synced", given_at=_utc(18, 30), lands_at=_utc(19, 20))
    late = _sync(client, db, headers, clock, "in_window", "g092-in-window", given_at=_utc(19, 10),
                 lands_at=_utc(19, 25))
    assert (synced["completed_at"], late["completed_at"]) == (
        task_engine.iso(_utc(18, 30)), task_engine.iso(_utc(19, 10)))
    assert {tid: db.tasks.find_one({"id": tid})["status"] for tid in ("synced", "in_window")} == {
        "synced": "completed", "in_window": "completed"}

    assert _sweep(client, 19, 35) == 1   # the other plan's live dose, an hour past its window
    assert _misses(db, "closed") == []   # its own hour runs until 7:40 PM
    assert _sweep(client, 19, 45) == 1
    assert _sweep(client, 19, 45) == 0
    _delete_the_plan(client, headers)
    assert _sweep(client, 23) == 0       # past every window's hour, tonight's 9:30 PM one included

    miss = _one_miss(db, "closed")
    assert _cancelled_with(db, "closed") == ("cancelled", miss["missed_at"])
    assert (miss["barn_id"], miss["category"], miss["acknowledged_at"]) == (BARN, "medication", None)
    _told_once(db, "closed", miss)
    for tid in ("synced", "in_window", "future", "given", "skipped", "cancelled_before"):
        assert (_misses(db, tid), _notices(db, tid)) == ([], []), tid
    assert [m["id"] for m in _misses(db, "recorded")] == [earlier["id"]]
    assert db.tasks.find_one({"id": "recorded"})["missed_at"] == earlier["missed_at"]
    _told_once(db, "recorded", earlier)
    assert len(_misses(db, "other_plan")) == 1


def test_a_record_that_syncs_after_the_grace_is_stored_and_its_miss_stays_open(
        client, evening_doses, clock):  # noqa: F811
    """The 6:40 PM dose, given at 6:35 PM on a device with no signal, syncs at 8 PM, after the sweep recorded it as
    missed at 7:45 PM. The record is stored with its device time and the dose reads as given. The miss stays open for
    the manager to acknowledge, and nothing more is recorded or sent."""
    db, headers, _ = evening_doses
    _delete_the_plan(client, headers)
    _sweep(client, 19, 45)
    miss = _one_miss(db, "closed")

    record = _sync(client, db, headers, clock, "closed", "g092-closed-late", given_at=_utc(18, 35), lands_at=_utc(20))
    assert record["completed_at"] == task_engine.iso(_utc(18, 35))
    assert db.tasks.find_one({"id": "closed"})["status"] == "completed"
    assert _sweep(client, 23) == 0
    assert [m["id"] for m in _misses(db, "closed")] == [miss["id"]]
    assert db.care_misses.find_one({"id": miss["id"]}, {"_id": 0})["acknowledged_at"] is None
    _told_once(db, "closed", miss)


def test_a_dose_voided_after_its_window_closed_is_cancelled_and_recorded_missed_at_its_grace(client, evening_doses):
    """A void sets the task back to the status its times give, and stores it: overdue, once the window has closed. The
    delete cancels it as it does any live dose, and the sweep records it as missed an hour after its window closed. The
    voided record stays as it was."""
    db, headers, _ = evening_doses
    _dose(db, "voided_overdue", _at(18), _at(18, 30))
    record = _record(client, db, headers, "voided_overdue", "g092-voided-overdue")
    _void(client, headers, "voided_overdue", record["id"])
    assert db.tasks.find_one({"id": "voided_overdue"})["status"] == "overdue"
    assert "voided_overdue" in _listed_today(client, headers)

    _delete_the_plan(client, headers)
    assert _cancelled_with(db, "voided_overdue") == ("cancelled", None)
    assert "voided_overdue" not in _listed_today(client, headers)
    _sweep(client, 19, 45)
    miss = _one_miss(db, "voided_overdue")
    assert _cancelled_with(db, "voided_overdue") == ("cancelled", miss["missed_at"])
    _told_once(db, "voided_overdue", miss)
    assert _records(db, "voided_overdue") == [(record["id"], True)]


def test_a_dose_voided_inside_its_window_is_cancelled_and_never_recorded_missed(client, evening_doses):
    """Voided while its window is open, a dose is stored as due. The delete cancels it, and no sweep records it."""
    db, headers, _ = evening_doses
    _dose(db, "voided_due", _at(18, 50), _at(19, 20))
    record = _record(client, db, headers, "voided_due", "g092-voided-due")
    _void(client, headers, "voided_due", record["id"])
    assert db.tasks.find_one({"id": "voided_due"})["status"] == "due"
    assert "voided_due" in _listed_today(client, headers)

    _delete_the_plan(client, headers)
    assert _cancelled_with(db, "voided_due") == ("cancelled", None)
    assert "voided_due" not in _listed_today(client, headers)
    _sweep(client, 23)
    assert (_misses(db, "voided_due"), _notices(db, "voided_due")) == ([], [])
    assert _records(db, "voided_due") == [(record["id"], True)]


def test_a_partly_given_dose_past_its_window_is_cancelled_and_recorded_missed_at_its_grace(
        client, evening_doses, partial_outcomes):
    """The rest of the dose stops being offered, and the part given keeps its record. A part given does not close the
    dose, so the sweep records it as missed an hour after its window closed."""
    db, headers, _ = evening_doses
    _dose(db, "part_closed", _at(18), _at(18, 30))
    part = _record(client, db, headers, "part_closed", "g092-part-closed", outcome="partial", amount="1 g",
                   reason="took half")
    assert db.tasks.find_one({"id": "part_closed"})["status"] == "in_progress"
    assert "part_closed" in _listed_today(client, headers)

    _delete_the_plan(client, headers)
    assert _cancelled_with(db, "part_closed") == ("cancelled", None)
    assert "part_closed" not in _listed_today(client, headers)
    _sweep(client, 19, 45)
    miss = _one_miss(db, "part_closed")
    assert _cancelled_with(db, "part_closed") == ("cancelled", miss["missed_at"])
    _told_once(db, "part_closed", miss)
    assert _records(db, "part_closed") == [(part["id"], False)]


def test_a_partly_given_dose_inside_its_window_is_cancelled_and_never_recorded_missed(
        client, evening_doses, partial_outcomes):
    """The rest of the dose stops being offered, and the part given keeps its record. Its window was still open at the
    delete, so no sweep records it."""
    db, headers, _ = evening_doses
    _dose(db, "part_open", _at(18, 45), _at(19, 15))
    part = _record(client, db, headers, "part_open", "g092-part-open", outcome="partial", amount="1 g",
                   reason="took half")
    assert db.tasks.find_one({"id": "part_open"})["status"] == "in_progress"
    assert "part_open" in _listed_today(client, headers)

    _delete_the_plan(client, headers)
    assert _cancelled_with(db, "part_open") == ("cancelled", None)
    assert "part_open" not in _listed_today(client, headers)
    _sweep(client, 23)
    assert (_misses(db, "part_open"), _notices(db, "part_open")) == ([], [])
    assert _records(db, "part_open") == [(part["id"], False)]


def test_a_deleted_plans_dose_recorded_after_the_sweep_reads_it_is_not_recorded_missed(client, evening_doses):
    """The sweep reads the owed tasks, then claims each one. At 7:45 PM it reads the 6:40 PM and 6:35 PM doses,
    cancelled with their plan and past their hour, and the other plan's dose. Between the read and the claim the 6:40 PM
    dose is given and the 6:35 PM one is skipped. Neither is owed any more, so their claims take nothing: no miss, no
    stamp and no notice, and each reads as recorded. The other plan's dose, still owed, is claimed."""
    from core import care_lifecycle
    from core.db import db as app_db
    db, headers, _ = evening_doses
    _delete_the_plan(client, headers)

    async def sweep_with_a_record_after_its_read():
        transport = httpx.ASGITransport(app=client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as api:

            class Read:
                """The sweep's read of the owed tasks; the two doses are recorded once it has returned."""
                def __init__(self, cursor):
                    self.cursor = cursor

                def sort(self, *args, **kwargs):
                    self.cursor = self.cursor.sort(*args, **kwargs)
                    return self

                async def to_list(self, length):
                    rows = await self.cursor.to_list(length)
                    read.extend(row["id"] for row in rows)
                    for task_id, outcome in (("closed", "done"), ("synced", "skipped")):
                        recorded = await api.post(f"/api/tasks/{task_id}/complete", headers=headers, json={
                            "client_completion_id": f"g092-after-read-{task_id}", "outcome": outcome,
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

            return await care_lifecycle.sweep_missed_care(Database(), tenant_id="default", now=_utc(19, 45),
                                                          barn_id=BARN)

    read = []
    claimed = client.portal.call(sweep_with_a_record_after_its_read)
    assert sorted(read) == ["closed", "other_plan", "synced"]
    assert claimed == 1
    for task_id, status in (("closed", "completed"), ("synced", "skipped")):
        task = db.tasks.find_one({"id": task_id})
        assert (task["status"], task.get("missed_at"), task.get(STAMP)) == (status, None, DELETED_AT), task_id
        assert (_misses(db, task_id), _notices(db, task_id)) == ([], []), task_id
    assert len(_misses(db, "other_plan")) == 1


def test_a_late_turnout_record_on_a_deleted_plan_is_refused_and_nothing_is_stored(client, evening_doses):
    """Turnout keeps its own rule: a record on a cancelled turnout task is refused. A turnout plan's instances set back
    to overdue or due by a voided record are cancelled with the plan, so a record from a page opened before the delete
    is refused with the turnout lane's words and stores nothing, and the voided record stays as it was. Since no record
    can close them, the sweep's check of a deleted plan's doses leaves turnout out: neither is recorded missed."""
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
    _sweep(client, 23)
    assert (_misses(db, "turnout_overdue"), _misses(db, "turnout_due")) == ([], [])

"""A cancelled task is no work (G-090): GET /tasks/today offers none, and the pulse counts none as done.

A task is cancelled when its template is deleted (task_engine.delete_template cancels the template's scheduled tasks),
when a merge ends a double (core.horse_merge_run, cancel_reason merged_duplicate), and by a changed hay instruction
(#2297). Its row stays. The Today board's grouping had no branch for "cancelled", so such a task fell through to
"upcoming" or "later today" with Complete offered, and the pulse's work card counted it as completed. A cancelled
feeding or dose offered as work can prompt one nobody planned.

Now the day's read leaves a cancelled task out, as the earlier days' overdue read already did, and the pulse counts
completed and skipped tasks as done, never a cancelled one. A skipped task reads as before. The response's fields and
groups are unchanged; only the cancelled rows are gone from them.
Real app, normal JWTs, real MongoDB; the clock is pinned as in test_pulse_today_barn_day_ff01_r003.py.
"""
from __future__ import annotations

import pytest

from core.horse_merge_same_work import REASON as MERGED_DOUBLE
from tests.test_pulse_today_barn_day_ff01_r003 import (  # noqa: F401  (clock is a fixture)
    BARN, CENTRAL, _moment, _on_the_barns_clock, _task, _today, _work, _world, clock)

TEMPLATE = "g090_evening_hay"


def _ids(groups):
    return {name: sorted(t["id"] for t in tasks) for name, tasks in groups.items()}


@pytest.fixture
def evening(isolated_app_database, clock):  # noqa: F811
    """7 PM at the barn: the day's work done, skipped and still to come, and a cancelled task in each place the
    grouping would have put one: soon, late tonight, earlier today, informational, and on an earlier day."""
    db, now = isolated_app_database, clock(_moment("evening"))
    headers = _world(db)

    def at(hour, minute=0, days=0):
        return _on_the_barns_clock(now, CENTRAL, days, hour, minute)

    _task(db, "fed", at(7), "completed")
    _task(db, "refused", at(8), "skipped")
    _task(db, "tonight", at(21))
    _task(db, "late", at(23, 30))
    for tid, when in (("double", at(20)), ("deleted", at(22)), ("after", at(23, 45)), ("missed", at(6)),
                      ("note", at(20, 30)), ("yesterday", at(18, days=-1))):
        _task(db, tid, when, "cancelled")
    db.tasks.update_one({"id": "double"}, {"$set": {"cancel_reason": MERGED_DOUBLE, "duplicate_of": "tonight"}})
    db.tasks.update_one({"id": "deleted"}, {"$set": {"template_id": "an_ended_template"}})
    db.tasks.update_one({"id": "note"}, {"$set": {"priority": "informational"}})
    return db, headers


def test_today_lists_no_cancelled_task_in_any_group(client, evening):
    """Cancelled for a merge's double, a deleted template, or with no reason; due soon, late, earlier today or
    informational: none is listed, and the counts are the groups' own."""
    _, headers = evening
    body, _ = _today(client, headers)
    assert _ids(body["groups"]) == {
        "overdue_critical": [], "due_now": [], "upcoming_next_4h": ["tonight"], "later_today": ["late"],
        "completed_today": ["fed", "refused"], "informational": []}
    assert body["counts"] == {name: len(tasks) for name, tasks in body["groups"].items()}


def test_the_pulse_counts_no_cancelled_task_as_done(client, evening):
    """(to do, done, the day's tasks): two to come, one completed and one skipped, and no cancelled one anywhere."""
    _, headers = evening
    assert _work(client, headers) == (2, 2, 4)


def test_deleting_a_template_takes_its_tasks_off_today_and_the_pulse(
        client, isolated_app_database, clock):  # noqa: F811
    """The real path: a manager deletes a template, which cancels its scheduled tasks and keeps their rows."""
    db, now = isolated_app_database, clock(_moment("evening"))
    headers = _world(db)
    db.task_templates.insert_one({"id": TEMPLATE, "tenant_id": "default", "barn_id": BARN, "active": True,
                                  "title": "Synthetic evening hay", "category": "feed"})
    for tid, hour in (("hay_830", 20), ("hay_1030", 22)):
        _task(db, tid, _on_the_barns_clock(now, CENTRAL, 0, hour, 30))
        db.tasks.update_one({"id": tid}, {"$set": {"template_id": TEMPLATE}})
    assert _ids(_today(client, headers)[0]["groups"])["upcoming_next_4h"] == ["hay_1030", "hay_830"]
    assert _work(client, headers) == (2, 0, 2)

    assert client.delete(f"/api/task-templates/{TEMPLATE}", headers=headers).status_code == 200
    assert sorted(t["status"] for t in db.tasks.find({"template_id": TEMPLATE})) == ["cancelled", "cancelled"]
    assert _today(client, headers)[1] == []
    assert _work(client, headers) == (0, 0, 0)

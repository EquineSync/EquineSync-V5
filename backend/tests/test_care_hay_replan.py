"""Which feedings a changed or ended hay instruction keeps, updates, cancels, creates or reopens (FF-08-R003).

Pure: core/care_hay_change.replan. A feeding is identified by its template and its time, and one slot holds one task
whatever its status, so a feeding the new version keeps at the same time is the same task, updated in place.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import care_hay_change as change  # noqa: E402

NOW = "2026-12-24T15:00:00.000000Z"
FROM = "2026-12-25T00:00:00.000000Z"   # the change takes effect at the start of tomorrow
OLD, NEW = "v-old", "v-new"


def task(day, hour, *, status="scheduled", version=OLD, opens=None, **extra):
    at = f"2026-12-{day:02d}T{hour:02d}:00:00.000000Z"
    return {"_id": f"t-{day}-{hour}", "status": status, "scheduled_at": at, "instruction_version_id": version,
            "window_start": opens or f"2026-12-{day:02d}T{hour - 1:02d}:30:00.000000Z", **extra}


def at(day, hour):
    return f"2026-12-{day:02d}T{hour:02d}:00:00.000000Z"


def plan(tasks, new, completed=()):
    return change.replan(tasks, new, effective_from=FROM, now=NOW, old_version=OLD, completed=set(completed))


def ids(rows):
    return sorted(row["_id"] if isinstance(row, dict) else row for row in rows)


def test_the_same_time_in_both_versions_is_the_same_task_updated_in_place():
    out = plan([task(25, 13), task(26, 13)], [at(25, 13), at(26, 13)])
    assert ids(out["update"]) == ["t-25-13", "t-26-13"] and out["cancel"] == [] and out["create"] == []


def test_a_time_only_the_old_version_had_is_cancelled_and_a_new_time_is_created():
    out = plan([task(25, 13), task(26, 13)], [at(25, 14), at(26, 13)])
    assert ids(out["cancel"]) == ["t-25-13"] and ids(out["update"]) == ["t-26-13"] and out["create"] == [at(25, 14)]


def test_ending_cancels_every_later_scheduled_feeding():
    out = plan([task(25, 13), task(26, 13), task(24, 13)], [])
    assert ids(out["cancel"]) == ["t-25-13", "t-26-13"] and out["update"] == [] and out["create"] == []


def test_a_feeding_before_the_change_or_already_open_stays_as_it_is():
    early, opened = task(24, 16), task(25, 13, opens="2026-12-24T14:00:00.000000Z")   # its window opened at 14:00
    out = plan([early, opened], [at(25, 13)])
    assert ids(out["keep"]) == ["t-24-16", "t-25-13"]
    # The open one keeps its slot: the new version plans nothing in its place.
    assert out["update"] == [] and out["create"] == [] and out["cancel"] == []


@pytest.mark.parametrize("touched", [
    {"status": "done"}, {"status": "skipped"}, {"version": "v-someone-else"}, {"completed": True}])
def test_a_feeding_that_was_worked_on_or_changed_meanwhile_is_never_rewritten(touched):
    completed = ["t-25-13"] if touched.pop("completed", False) else []
    version = touched.pop("version", OLD)
    out = plan([task(25, 13, version=version, **touched)], [at(25, 13)], completed)
    assert ids(out["keep"]) == ["t-25-13"] and out["update"] == [] and out["cancel"] == [] and out["create"] == []


def test_a_feeding_this_writer_cancelled_is_reopened_when_its_time_comes_back():
    ours = task(25, 13, status="cancelled", cancel_reason=change.CANCEL_REASON, version="v-between")
    out = plan([ours], [at(25, 13)])
    assert ids(out["reopen"]) == ["t-25-13"] and out["create"] == [] and out["hold"] == []


def test_a_feeding_cancelled_any_other_way_holds_the_change_at_its_time():
    other = task(25, 13, status="cancelled", cancel_reason="the barn cancelled it")
    out = plan([other], [at(25, 13)])
    assert out["hold"] == [at(25, 13)] and out["create"] == [] and out["reopen"] == []


def test_a_cancelled_feeding_the_new_version_does_not_need_stays_cancelled():
    other = task(25, 13, status="cancelled", cancel_reason="the barn cancelled it")
    out = plan([other], [at(26, 13)])
    assert out["hold"] == [] and out["create"] == [at(26, 13)] and ids(out["keep"]) == ["t-25-13"]


def test_every_feeding_lands_in_exactly_one_place():
    tasks = [task(24, 16), task(25, 13), task(25, 18), task(26, 13, status="done"),
             task(27, 13, status="cancelled", cancel_reason=change.CANCEL_REASON)]
    out = plan(tasks, [at(25, 13), at(26, 13), at(27, 13), at(28, 13)])
    placed = ids(out["keep"]) + ids(out["update"]) + ids(out["cancel"]) + ids(out["reopen"])
    assert sorted(placed) == ids(tasks)
    assert out["create"] == [at(28, 13)]   # 26th is the done task's slot, 27th reopened

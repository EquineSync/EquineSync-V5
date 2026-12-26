"""G-062: the capped reads of open tasks keep the newest work and say what they leave out.

GET /tasks/today lists at most 500 open tasks from earlier barn days (task_engine.EARLIER_DAYS_CAP). It sorted them
oldest first and cut, so past 500 the newest overdue work dropped off Today and off "Assigned to you", which reads the
same answer, and nothing said so. It now keeps the newest, lists them oldest first as before, and answers how many
older ones it left out (earlier_days_not_shown).

The watch glance counted overdue and due-now tasks, and found the next one, in a list of 1,000 open tasks, oldest
first. It now asks the database. The parity test checks it against TaskEngine._derive_status over every task, with both
shapes the writers store a UTC time in.

Real app, normal JWTs, real MongoDB.
"""
from __future__ import annotations

import random
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import task_engine
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_community_help import MANAGER, _seeded_db
from test_community_help import _task as _help_task
from test_today_informational_prior_days import BARN, HORSE, YESTERDAY, ZONE, _today, world  # noqa: F401


def _earlier(db, ids, shape=lambda task_id: ("standard", "custom")):
    """One open task per id on earlier barn days, an hour apart back from 3 pm yesterday, each an hour wide (its window
    long closed: overdue). The first id is the newest; `shape` gives each its priority and category."""
    newest = datetime.combine(YESTERDAY, time(15), ZoneInfo(ZONE))
    rows = []
    for back, task_id in enumerate(ids):
        due = newest - timedelta(hours=back)
        priority, category = shape(task_id)
        rows.append({"id": task_id, "tenant_id": "default", "barn_id": BARN, "title": f"Synthetic {task_id}",
                     "category": category, "status": "scheduled", "priority": priority, "linked_horse_ids": [HORSE],
                     "scheduled_at": task_engine.iso(due), "window_start": task_engine.iso(due - timedelta(minutes=30)),
                     "window_end": task_engine.iso(due + timedelta(minutes=30)),
                     "created_at": task_engine.iso(due), "updated_at": task_engine.iso(due)})
    if rows:
        db.tasks.insert_many(rows)


def test_past_500_the_newest_earlier_tasks_are_listed_oldest_first_and_the_older_ones_counted(client, world):
    db, headers = world
    ids = [f"e{n:04d}" for n in range(503)]   # e0000 is the newest
    _earlier(db, ids)
    body, _listed = _today(client, headers)
    assert [t["id"] for t in body["groups"]["due_now"]] == ids[:500][::-1]
    assert body["counts"]["due_now"] == 500
    assert body["earlier_days_not_shown"] == 3


@pytest.mark.parametrize("standard, notices, doses, left_out", [
    (3, 0, 0, 0),   # exactly the cap: all listed, none left out
    (4, 0, 0, 1),
    (3, 2, 0, 0),   # an informational task the read leaves out (G-061) is not counted as left out
    (3, 1, 1, 1),   # a dose is carried over, so it counts
])
def test_only_what_the_read_would_list_is_counted_as_left_out(client, world, monkeypatch, standard, notices, doses,
                                                              left_out):
    db, headers = world
    monkeypatch.setattr(task_engine, "EARLIER_DAYS_CAP", 3, raising=False)
    shapes = {"n": ("informational", "custom"), "d": ("informational", "medication"), "s": ("standard", "custom")}
    # Notices newest, so a count that took them would show them as left out.
    _earlier(db, [f"n{n}" for n in range(notices)] + [f"d{n}" for n in range(doses)] + [f"s{n}" for n in range(standard)],
             lambda task_id: shapes[task_id[0]])
    body, listed = _today(client, headers)
    assert len(listed) == min(3, standard + doses)
    assert not any(task_id.startswith("n") for task_id in listed)
    assert body["earlier_days_not_shown"] == left_out


def _stamp(instant: datetime, pick: random.Random) -> str:
    """A UTC time in either shape a writer stores: task_engine.iso's +00:00, or care_instruction_versions.stamp's Z."""
    if pick.random() < 0.5:
        return task_engine.iso(instant)
    return instant.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


@pytest.mark.parametrize("seed", range(2))
def test_the_watch_counts_every_task_as_the_task_engine_reads_it(client, world, monkeypatch, seed):
    """1,500 tasks (about 1,000 open) with every window shape the engine reads: none, null, empty, closed, open or not
    yet started, in both stored shapes, with every live status and priority."""
    db, headers = world
    monkeypatch.setenv("AI_FEATURES", "watch")
    pick = random.Random(seed)
    now = datetime.now(timezone.utc)

    def later():
        return _stamp(now + timedelta(hours=pick.uniform(-300, 12)), pick)

    rows = []
    for n in range(1500):
        row = {"id": f"w{n:04d}", "tenant_id": "default", "barn_id": BARN, "title": f"Synthetic {n}",
               "category": "custom", "linked_horse_ids": [HORSE], "scheduled_at": later(),
               "status": pick.choice(["scheduled", "scheduled", "pending", "in_progress", "completed", "skipped"]),
               "priority": pick.choice(["standard", "critical", "informational", None])}
        shared = pick.choice([None, "", "missing", later()])
        for field in ("window_start", "window_end"):
            value = pick.choice([None, "", "missing", later(), shared])
            if value != "missing":
                row[field] = value
        if row["priority"] is None:
            del row["priority"]
        rows.append(row)
    db.tasks.insert_many(rows)
    response = client.get("/api/watch/glance", headers=headers)
    assert response.status_code == 200, response.text[:300]
    body = response.json()
    seen = datetime.fromisoformat(body["as_of"])
    from core.barn_clock import local_day_bounds
    tonight = task_engine.iso(local_day_bounds(seen, ZoneInfo(ZONE))[1])
    counted = sorted((t for t in db.tasks.find({"barn_id": BARN}, {"_id": 0})
                      if t["status"] not in ("completed", "skipped", "cancelled") and t["scheduled_at"] < tonight
                      and t.get("priority") != "informational"), key=lambda t: (t["scheduled_at"], t["id"]))
    states = [(t, task_engine.TaskEngine._derive_status(t, seen)) for t in counted]
    assert body["overdue"] == sum(state == "overdue" for _, state in states)
    assert body["due_now"] == sum(state in ("due", "in_progress") for _, state in states)
    upcoming = next((t["id"] for t, state in states if state == "scheduled" and t["scheduled_at"] >= body["as_of"]),
                    None)
    assert (body["next"] or {}).get("id") == upcoming


# ---- the capped read's order at the cap (the Care lead's ruling of 24 Dec 2026) -----------------------------------

def _read_holding(rows):
    """GET /tasks/today as a barn manager, on the in-memory store holding only these tasks, in this order."""
    db = _seeded_db()
    db.tasks.rows = [dict(row) for row in rows]

    async def current():
        return dict(MANAGER)
    app = FastAPI()
    app.include_router(task_engine.build_router(db, current), prefix="/api")
    response = TestClient(app).get("/api/tasks/today")
    assert response.status_code == 200, response.text[:300]
    return response.json()


def test_two_tasks_at_the_boundary_time_come_back_the_same_each_read(monkeypatch):
    """The capped read sorts on scheduled_at and then id. So when two open tasks share the time at which the cap falls,
    neither which one is kept nor the order of those listed depends on the order the database returns them in. The
    in-memory store returns tied rows in the order it holds them, which each read below changes."""
    monkeypatch.setattr(task_engine, "EARLIER_DAYS_CAP", 2)
    newest = _help_task("e-new", "feed", ["horse-1"], hours_ago=71)
    tied = [_help_task(task_id, "feed", ["horse-1"], hours_ago=72) for task_id in ("e-a", "e-b")]
    assert tied[0]["scheduled_at"] == tied[1]["scheduled_at"]
    for held in ([newest, *tied], [newest, *tied[::-1]], [*tied[::-1], newest], [*tied, newest]):
        body = _read_holding(held)
        # The second key keeps e-b, the later id, beside the newest; e-a is the one left out.
        assert [t["id"] for t in body["groups"]["due_now"]] == ["e-b", "e-new"], [t["id"] for t in held]
        assert body["earlier_days_not_shown"] == 1

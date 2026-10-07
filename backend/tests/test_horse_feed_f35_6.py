"""F-35-6 (7 Oct 2026): a horse on the barn's feed schedule.

The setup wizard's meals (`feed_templates`) never reached the task engine,
which builds feed tasks from `task_templates`; the founder found that a barn
manager could describe meals but could not put a horse on one. Now the
horse profile's Feed tab lists the barn's meals and management or a trainer
switches each on or off for the horse; on writes one daily feed task
template linked to the horse and materializes today's task at once.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import feed_schedule as fs  # noqa: E402
from routes.horse_feed import build_router  # noqa: E402
from tests.test_community_help import BARN, GROOM, MANAGER, OWNER, TRAINER, _DB, _user  # noqa: E402

HORSE = {"id": "horse-1", "barn_id": BARN, "name": "Comet", "owner_id": "owner-1", "feed_plan": "Easy keeper"}
MEALS = [
    {"id": "meal-am", "barn_id": BARN, "meal": "morning", "hay_type": "grass", "hay_lbs": 1, "instructions": "UAT proof", "created_at": "2026-10-07T00:00:00Z"},
    {"id": "meal-pm", "barn_id": BARN, "meal": "evening", "hay_type": "alfalfa", "hay_lbs": 2, "grain_type": "oats", "grain_lbs": 0.5, "created_at": "2026-10-07T00:00:01Z"},
]


def _db() -> _DB:
    db = _DB()
    db.seed("horses", [dict(HORSE)])
    db.seed("feed_templates", [dict(m) for m in MEALS])
    db.seed("task_templates", [])
    db.seed("tasks", [])
    db.seed("barns", [{"id": BARN, "timezone": "America/New_York"}])
    return db


def _client(user, db) -> TestClient:
    async def get_current_user():
        return dict(user)
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def _no_audit(monkeypatch):
    async def record(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", record)


def test_the_feed_tab_lists_the_barns_meals_and_whether_the_horse_is_on_them(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    r = _client(MANAGER, db).get("/api/horses/horse-1/feed")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["feed_plan"] == "Easy keeper"
    assert [m["meal"] for m in body["meals"]] == ["morning", "evening"]
    assert body["meals"][0] == {
        "feed_template_id": "meal-am", "meal": "morning", "time": "07:00", "ration": "1 lb grass",
        "instructions": "UAT proof", "on_schedule": False, "task_template_id": None,
    }
    assert body["meals"][1]["ration"] == "2 lb alfalfa, 0.5 lb oats"


def test_switching_a_meal_on_writes_one_daily_feed_template_for_the_horse_and_todays_task(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)

    r = client.put("/api/horses/horse-1/feed/meal-am", json={"on": True})
    assert r.status_code == 200, r.text
    assert r.json()["on_schedule"] is True and r.json()["changed"] is True
    tpls = db.task_templates.rows
    assert len(tpls) == 1
    tpl = tpls[0]
    assert tpl["category"] == "feed" and tpl["linked_horse_ids"] == ["horse-1"] and tpl["rrule"] == "FREQ=DAILY"
    assert tpl["title"] == "Morning feed · Comet" and tpl["description"] == "1 lb grass"
    assert tpl["feed_template_id"] == "meal-am" and tpl["feed_horse_id"] == "horse-1" and tpl["active"] is True
    assert tpl["payload_defaults"]["instructions"] == "UAT proof"
    # 07:00 in the barn's zone, stored as a UTC instant.
    assert tpl["dtstart"].endswith("+00:00") and tpl["dtstart"][11:16] in {"11:00", "12:00"}
    # Materialized at once: a feed task linked to the horse exists.
    tasks = [t for t in db.tasks.rows if t.get("template_id") == tpl["id"]]
    assert tasks and all(t["category"] == "feed" and t["linked_horse_ids"] == ["horse-1"] for t in tasks)
    assert r.json()["materialized"] == len(tasks)

    # Idempotent: on again changes nothing and adds nothing.
    again = client.put("/api/horses/horse-1/feed/meal-am", json={"on": True})
    assert again.json()["changed"] is False and len(db.task_templates.rows) == 1

    # The view now shows it.
    view = client.get("/api/horses/horse-1/feed").json()
    assert view["meals"][0]["on_schedule"] is True and view["meals"][0]["task_template_id"] == tpl["id"]


def test_switching_off_deactivates_the_template_and_drops_only_future_scheduled_tasks(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(TRAINER, db)  # a trainer may, too
    client.put("/api/horses/horse-1/feed/meal-am", json={"on": True})
    tpl = db.task_templates.rows[0]
    db.tasks.rows[0]["status"] = "completed"  # one already done stays

    r = client.put("/api/horses/horse-1/feed/meal-am", json={"on": False})
    assert r.status_code == 200 and r.json()["on_schedule"] is False
    assert db.task_templates.rows[0]["active"] is False
    remaining = [t for t in db.tasks.rows if t.get("template_id") == tpl["id"]]
    assert remaining and all(t["status"] == "completed" for t in remaining)

    # On again reactivates the same template rather than writing a second.
    r = client.put("/api/horses/horse-1/feed/meal-am", json={"on": True})
    assert r.json()["task_template_id"] == tpl["id"] and len(db.task_templates.rows) == 1
    assert db.task_templates.rows[0]["active"] is True


def test_who_may_switch_and_who_may_only_read(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    assert _client(GROOM, db).put("/api/horses/horse-1/feed/meal-am", json={"on": True}).status_code == 403
    assert _client(OWNER, db).put("/api/horses/horse-1/feed/meal-am", json={"on": True}).status_code == 403
    # The owner reads their own horse's schedule; a groom reads the barn's.
    assert _client(OWNER, db).get("/api/horses/horse-1/feed").status_code == 200
    assert _client(GROOM, db).get("/api/horses/horse-1/feed").status_code == 200
    # Another barn's horse, or a meal that is not this barn's, is not found.
    other = _user("manager-9", "barn_manager", barn_id="barn-9")
    assert _client(other, db).get("/api/horses/horse-1/feed").status_code == 404
    assert _client(MANAGER, db).put("/api/horses/horse-1/feed/meal-nope", json={"on": True}).status_code == 404


def test_deleting_a_meal_retires_every_horses_template_for_it(monkeypatch):
    _no_audit(monkeypatch)
    db = _db()
    client = _client(MANAGER, db)
    client.put("/api/horses/horse-1/feed/meal-am", json={"on": True})
    client.put("/api/horses/horse-1/feed/meal-pm", json={"on": True})
    retired = asyncio.run(fs.retire_meal(db, barn_id=BARN, feed_template_id="meal-am"))
    assert retired == 1
    by_meal = {t["feed_template_id"]: t for t in db.task_templates.rows}
    assert by_meal["meal-am"]["active"] is False and by_meal["meal-pm"]["active"] is True
    # Future occurrences are gone; one already due stays as the record of a
    # feed that was on the schedule (the engine's own template semantics).
    from core.helpers import iso, now_utc
    left = [t for t in db.tasks.rows if t.get("template_id") == by_meal["meal-am"]["id"]]
    assert all(t["scheduled_at"] <= iso(now_utc()) for t in left)

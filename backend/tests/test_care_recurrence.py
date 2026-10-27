"""Recurrence preview and one-occurrence exceptions (FF-21-R002, QR-028),
behind CARE_RECURRENCE_ENABLED. Fake DB, no network, no Mongo.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import care_recurrence as recurrence
from routes.care_recurrence import build_router as build_recurrence_router
from task_engine import TaskEngine, build_router as build_task_router, iso, now_utc

from .test_community_help import GROOM, MANAGER, _capture_audit, _seeded_db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(recurrence.ENV, "1")


def _app(db, user):
    async def current():
        return dict(user)

    async def active():
        return None

    app = FastAPI()
    app.include_router(build_task_router(db, current, require_active_facility=active), prefix="/api")
    app.include_router(build_recurrence_router(db=db, get_current_user=current), prefix="/api")
    return TestClient(app)


def _template(**over):
    start = (now_utc() + timedelta(hours=2)).replace(minute=0, second=0, microsecond=0)
    body = {"category": "custom", "title": "Evening hay check", "linked_horse_ids": ["horse-1"],
            "rrule": "FREQ=DAILY", "dtstart": iso(start)}
    body.update(over)
    return body


def _series(db, template_id):
    return sorted((t for t in db.tasks.rows if t.get("template_id") == template_id), key=lambda t: t["scheduled_at"])


def test_preview_lists_local_occurrences_and_writes_nothing(on, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    r = _app(db, MANAGER).post("/api/task-templates/preview", json={"template": _template()})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["writes"] == "none" and body["rule"] == "FREQ=DAILY"
    assert len(body["occurrences"]) == recurrence.PREVIEW_LIMIT and body["more"] is True
    first = body["occurrences"][0]
    assert {"local", "utc", "weekday"} <= set(first)
    assert db.tasks.rows == [t for t in db.tasks.rows if t.get("template_id") is None]  # nothing materialized
    assert not db.task_templates.rows


def test_preview_is_for_barn_leads_only(on, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    assert _app(db, GROOM).post("/api/task-templates/preview", json={"template": _template()}).status_code == 403


def test_a_moved_occurrence_is_kept_and_its_slot_never_refilled(on, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    client = _app(db, MANAGER)
    created = client.post("/api/task-templates", json=_template()).json()
    tpl = created["template"]
    series = _series(db, tpl["id"])
    assert all(t[recurrence.KEY_FIELD] == t["scheduled_at"] and t[recurrence.REVISION_FIELD] == 0 for t in series)
    moved, original_slot = series[1], series[1]["scheduled_at"]
    new_time = iso(now_utc() + timedelta(days=30))
    r = client.patch(f"/api/tasks/{moved['id']}", json={"scheduled_at": new_time, "allow_schedule_conflict": True,
                                                         "conflict_override_reason": "test"})
    assert r.status_code == 200, r.text
    stored = next(t for t in db.tasks.rows if t["id"] == moved["id"])
    assert stored[recurrence.EXCEPTION_FIELD] is True and stored[recurrence.KEY_FIELD] == original_slot

    # Re-materializing never re-creates the moved occurrence's original slot.
    asyncio.run(TaskEngine(db).materialize_template(tpl))
    assert [t["id"] for t in db.tasks.rows if t.get("scheduled_at") == original_slot] == []

    # Previewing an edit says what it would replace and what it keeps.
    preview = client.post("/api/task-templates/preview", json={
        "template": _template(title="Evening hay and water check"), "template_id": tpl["id"]}).json()
    assert preview["edit"]["would_keep"][0]["task_id"] == moved["id"]
    assert preview["edit"]["would_keep"][0]["reason"] == "moved on its own"
    replaced = preview["edit"]["would_replace"]

    # The edit is a new revision; the moved occurrence keeps its date and revision.
    r = client.patch(f"/api/task-templates/{tpl['id']}", json=_template(title="Evening hay and water check"))
    assert r.status_code == 200 and r.json()["template"]["revision"] == 1
    kept = next(t for t in db.tasks.rows if t["id"] == moved["id"])
    assert kept["scheduled_at"] == new_time and kept[recurrence.REVISION_FIELD] == 0
    fresh = [t for t in _series(db, tpl["id"]) if t["id"] != moved["id"]]
    assert fresh and all(t[recurrence.REVISION_FIELD] == 1 for t in fresh)
    assert original_slot not in {t["scheduled_at"] for t in fresh}
    assert replaced >= len(fresh) - 1


def test_off_keeps_todays_behaviour(monkeypatch):
    monkeypatch.delenv(recurrence.ENV, raising=False)
    _capture_audit(monkeypatch)
    db = _seeded_db()
    client = _app(db, MANAGER)
    tpl = client.post("/api/task-templates", json=_template()).json()["template"]
    series = _series(db, tpl["id"])
    assert recurrence.KEY_FIELD not in series[0] and "revision" not in tpl
    moved = series[1]
    client.patch(f"/api/tasks/{moved['id']}", json={"scheduled_at": iso(now_utc() + timedelta(days=30)),
                                                    "allow_schedule_conflict": True, "conflict_override_reason": "t"})
    assert recurrence.EXCEPTION_FIELD not in next(t for t in db.tasks.rows if t["id"] == moved["id"])


def test_taken_slots_include_original_and_current():
    rows = [{"scheduled_at": "a"}, {"scheduled_at": "c", recurrence.KEY_FIELD: "b"}]
    assert recurrence.taken_slots(rows) == {"a", "b", "c"}

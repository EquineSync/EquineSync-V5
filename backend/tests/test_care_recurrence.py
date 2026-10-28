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
    rows = [dict(t) for t in db.tasks.rows if t.get("template_id") == template_id]  # copies, not live rows
    return sorted(rows, key=lambda t: t["scheduled_at"])


def test_preview_lists_local_occurrences_and_writes_nothing(on, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    r = _app(db, MANAGER).post("/api/task-templates/preview", json={"template": _template()})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["writes"] == "none" and body["rule"] == "FREQ=DAILY"
    # What the save would make: the materializer's own horizon, one per day.
    assert len(body["occurrences"]) == body["horizon_days"] and body["more"] is False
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
    assert all(t[recurrence.KEY_FIELD] == t["scheduled_at"] and t[recurrence.REVISION_FIELD] == 0
               and t[recurrence.SLOT_FIELD].endswith("#0") for t in series)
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


def test_taken_includes_original_and_current_times_and_slots():
    rows = [{"scheduled_at": "a"}, {"scheduled_at": "c", recurrence.KEY_FIELD: "b", recurrence.SLOT_FIELD: "d#0",
                                    recurrence.DAY_COUNT_FIELD: 1}]
    assert recurrence.taken(rows) == ({"a", "b", "c"}, {"d#0": 1})


def _move(client, task_id, when):
    return client.patch(f"/api/tasks/{task_id}", json={"scheduled_at": when, "allow_schedule_conflict": True,
                                                       "conflict_override_reason": "test"})


def test_a_time_change_never_gives_a_moved_day_two_tasks(on, monkeypatch):
    """Review finding 1: the moved occurrence keeps its local-day slot."""
    _capture_audit(monkeypatch)
    db = _seeded_db()
    client = _app(db, MANAGER)
    tpl = client.post("/api/task-templates", json=_template()).json()["template"]
    moved = _series(db, tpl["id"])[2]
    slot = moved[recurrence.SLOT_FIELD]
    assert _move(client, moved["id"], iso(now_utc() + timedelta(days=40))).status_code == 200
    start = _template()["dtstart"]
    from task_engine import parse_iso
    shifted = iso(parse_iso(start) + timedelta(hours=1))
    assert client.patch(f"/api/task-templates/{tpl['id']}", json=_template(dtstart=shifted)).status_code == 200
    same_day = [t for t in _series(db, tpl["id"]) if t.get(recurrence.SLOT_FIELD) == slot]
    assert [t["id"] for t in same_day] == [moved["id"]]


def test_turning_the_switch_off_keeps_a_moved_slot_taken(on, monkeypatch):
    """Review finding 2: recorded slots and exceptions are honoured when off."""
    _capture_audit(monkeypatch)
    db = _seeded_db()
    client = _app(db, MANAGER)
    tpl = client.post("/api/task-templates", json=_template()).json()["template"]
    moved = _series(db, tpl["id"])[1]
    original = moved["scheduled_at"]
    _move(client, moved["id"], iso(now_utc() + timedelta(days=40)))
    monkeypatch.delenv(recurrence.ENV)
    asyncio.run(TaskEngine(db).materialize_template(tpl))
    assert not [t for t in db.tasks.rows if t.get("scheduled_at") == original]
    client.patch(f"/api/task-templates/{tpl['id']}", json=_template(title="Renamed"))
    assert next(t for t in db.tasks.rows if t["id"] == moved["id"])[recurrence.EXCEPTION_FIELD] is True


def test_moving_back_to_the_original_time_clears_the_mark(on, monkeypatch):
    """Review finding 3."""
    _capture_audit(monkeypatch)
    db = _seeded_db()
    client = _app(db, MANAGER)
    tpl = client.post("/api/task-templates", json=_template()).json()["template"]
    task = _series(db, tpl["id"])[1]
    assert _move(client, task["id"], iso(now_utc() + timedelta(days=40))).status_code == 200
    back = _move(client, task["id"], task["scheduled_at"])
    assert back.status_code == 200, back.text
    assert next(t for t in db.tasks.rows if t["id"] == task["id"])[recurrence.EXCEPTION_FIELD] is False


def test_only_a_barn_lead_moves_one_occurrence_of_a_series(on, monkeypatch):
    """Review finding 6: the move outlives later template edits."""
    _capture_audit(monkeypatch)
    db = _seeded_db()
    tpl = _app(db, MANAGER).post("/api/task-templates", json=_template()).json()["template"]
    task = _series(db, tpl["id"])[1]
    assert _move(_app(db, GROOM), task["id"], iso(now_utc() + timedelta(days=40))).status_code == 403


def test_an_edit_without_a_start_keeps_the_stored_one_as_previewed(on, monkeypatch):
    """Review finding 4: preview and save agree."""
    _capture_audit(monkeypatch)
    db = _seeded_db()
    client = _app(db, MANAGER)
    tpl = client.post("/api/task-templates", json=_template()).json()["template"]
    edit = _template(title="No start given", dtstart=None)
    shown = client.post("/api/task-templates/preview", json={"template": edit, "template_id": tpl["id"]}).json()
    saved = client.patch(f"/api/task-templates/{tpl['id']}", json=edit).json()["template"]
    assert saved["dtstart"] == tpl["dtstart"]
    made = sorted(t["scheduled_at"] for t in _series(db, tpl["id"]) if t[recurrence.REVISION_FIELD] == 1)
    assert [o["utc"] for o in shown["occurrences"]][:len(made)] == made


def test_preview_flags_past_occurrences_and_slots_already_covered(on, monkeypatch):
    """Review finding 5: the preview sees what the save would add from a day back."""
    _capture_audit(monkeypatch)
    db = _seeded_db()
    client = _app(db, MANAGER)
    past_start = (now_utc() - timedelta(hours=3)).replace(second=0, microsecond=0)
    body = client.post("/api/task-templates/preview", json={"template": _template(dtstart=iso(past_start))}).json()
    assert body["occurrences"][0]["already_past"] is True
    tpl = client.post("/api/task-templates", json=_template(dtstart=iso(past_start))).json()["template"]
    edit = client.post("/api/task-templates/preview", json={
        "template": _template(dtstart=iso(past_start + timedelta(hours=1))), "template_id": tpl["id"]}).json()
    # Today's earlier task is kept, so today's slot is not offered again.
    today_slot = _series(db, tpl["id"])[0][recurrence.SLOT_FIELD]
    assert today_slot not in {o["slot"] for o in edit["occurrences"]}
    assert any(k["reason"] == "already due" for k in edit["edit"]["would_keep"])


def test_preview_refuses_a_care_instruction_template(on, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    db.seed("task_templates", [{"id": "tpl-w1", "tenant_id": "default", "barn_id": "barn-1",
                                "care_instruction_binding_id": "w1_binding_x", "category": "feed"}])
    r = _app(db, MANAGER).post("/api/task-templates/preview", json={"template": _template(), "template_id": "tpl-w1"})
    assert r.status_code == 409


def test_slots_count_each_occurrence_within_its_local_day():
    from zoneinfo import ZoneInfo
    from task_engine import parse_iso
    tz = ZoneInfo("America/Chicago")
    tpl = {"rrule": "FREQ=DAILY;BYHOUR=7,17;BYMINUTE=0;BYSECOND=0", "dtstart": "2026-11-01T07:00:00-05:00"}
    times = [parse_iso(x) for x in ("2026-11-01T12:00:00+00:00", "2026-11-01T23:00:00+00:00",
                                     "2026-11-02T13:00:00+00:00")]  # 07:00 CDT, 17:00 CST, next day 07:00 CST
    assert recurrence.slots_for(tpl, times, tz) == [("2026-11-01#0", 2), ("2026-11-01#1", 2), ("2026-11-02#0", 2)]



def test_dropping_a_time_of_day_never_swallows_the_remaining_dose(on, monkeypatch):
    """Second review, finding 1: a kept task claims its slot only while the
    day keeps the same number of occurrences."""
    _capture_audit(monkeypatch)
    db = _seeded_db()
    client = _app(db, MANAGER)
    start = (now_utc() + timedelta(days=1)).replace(hour=7, minute=0, second=0, microsecond=0)
    twice = _template(rrule="FREQ=DAILY;BYHOUR=7,19;BYMINUTE=0;BYSECOND=0", dtstart=iso(start))
    tpl = client.post("/api/task-templates", json=twice).json()["template"]
    morning = _series(db, tpl["id"])[0]
    assert morning[recurrence.DAY_COUNT_FIELD] == 2
    next(t for t in db.tasks.rows if t["id"] == morning["id"])["status"] = "completed"
    evening_only = _template(rrule="FREQ=DAILY;BYHOUR=19;BYMINUTE=0;BYSECOND=0", dtstart=iso(start))
    client.patch(f"/api/task-templates/{tpl['id']}", json=evening_only)
    day = morning[recurrence.SLOT_FIELD].split("#")[0]
    that_day = [t for t in _series(db, tpl["id"]) if t.get(recurrence.SLOT_FIELD, "").startswith(day)]
    assert sorted(t["status"] for t in that_day) == ["completed", "scheduled"]  # the 19:00 dose is there


def test_a_time_change_keeps_one_task_on_a_day_already_done(on, monkeypatch):
    """Same day count: a done task still stands in for its day after a time change."""
    _capture_audit(monkeypatch)
    db = _seeded_db()
    client = _app(db, MANAGER)
    tpl = client.post("/api/task-templates", json=_template()).json()["template"]
    first = _series(db, tpl["id"])[0]
    next(t for t in db.tasks.rows if t["id"] == first["id"])["status"] = "completed"
    from task_engine import parse_iso
    client.patch(f"/api/task-templates/{tpl['id']}",
                 json=_template(dtstart=iso(parse_iso(_template()["dtstart"]) + timedelta(hours=1))))
    same = [t for t in _series(db, tpl["id"]) if t.get(recurrence.SLOT_FIELD) == first[recurrence.SLOT_FIELD]]
    assert [t["id"] for t in same] == [first["id"]]


def test_a_midnight_occurrence_is_counted_in_its_own_day():
    """Third review: an occurrence at exactly 00:00 local belongs to that day."""
    from zoneinfo import ZoneInfo
    from task_engine import parse_iso
    tz = ZoneInfo("America/Chicago")
    tpl = {"rrule": "FREQ=DAILY;BYHOUR=0,12;BYMINUTE=0;BYSECOND=0", "dtstart": "2026-10-29T00:00:00-05:00"}
    times = [parse_iso(x) for x in ("2026-10-29T05:00:00+00:00", "2026-10-29T17:00:00+00:00")]  # 00:00, 12:00 CDT
    assert recurrence.slots_for(tpl, times, tz) == [("2026-10-29#0", 2), ("2026-10-29#1", 2)]

"""Observational Wellness Pulse (FF-11-R006), behind CARE_WELLNESS_PULSE_ENABLED.
Fake DB, no network, no Mongo.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import care_wellness_pulse as wp
from routes.care_wellness_pulse import build_router

_orig_pulse = wp.pulse  # the real function, before the fixture pins "now"

from .test_community_help import GROOM, MANAGER, OWNER, RIDER, TRAINER, _seeded_db, _user

NOW = datetime(2026, 11, 10, 15, 0, tzinfo=timezone.utc)  # 10 Nov, 10:00 in New York
URL = "/api/horses/horse-2/wellness-pulse"  # Bella, owned by owner-1


def _event(eid, category, at, horse="horse-2", barn="barn-1", event_type="task.completed"):
    return {"id": eid, "tenant_id": "default", "barn_id": barn, "subject_horse_ids": [horse], "event_type": event_type,
            "category": category, "occurred_at": at, "notes": "PRIVATE staff note"}


def _db(events=(), visits=(), checks=()):
    db = _seeded_db()
    next(b for b in db.barns.rows if b["id"] == "barn-1")["timezone"] = "America/New_York"
    db.seed("task_events", list(events))
    db.seed("horse_provider_visit_entries", list(visits))
    db.seed("horse_daily_check_logs", list(checks))
    return db


def _client(db, user):
    async def current():
        return dict(user)
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current), prefix="/api")
    return TestClient(app)


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch):
    real = wp.pulse

    async def at_now(db, **kw):
        kw.setdefault("now", NOW)
        return await real(db, **kw)
    monkeypatch.setattr(wp, "pulse", at_now)


def _get(db, user=OWNER, **params):
    return _client(db, user).get(URL, params=params)


def test_nothing_recorded_says_so_and_concludes_nothing():
    r = _get(_db())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["state"] == "not_enough_information" and body["message"] == wp.NOT_ENOUGH
    assert [s["key"] for s in body["sources"]] == ["recorded_care", "daily_checks", "provider_visits"]
    assert [s["state"] for s in body["sources"]] == ["not_enough_information"] * 3
    assert all(s["message"] == wp.NOT_ENOUGH and s["coverage"] == {"days_with_records": 0, "days_in_window": 7}
               for s in body["sources"])
    assert body["window"] == {"start": "2026-11-04T05:00:00+00:00", "end": "2026-11-11T05:00:00+00:00", "days": 7,
                              "timezone": "America/New_York", "first_day": "2026-11-04", "last_day": "2026-11-10"}
    assert body["refreshed_at"] == NOW.isoformat() and body["load"] == "complete" and body["note"] == wp.NOTE
    assert r.headers["cache-control"] == "no-store, private"


def test_recorded_care_and_visits_show_dates_coverage_and_counts_only():
    events = [
        _event("e1", "feed", "2026-11-10T12:00:00+00:00"),
        _event("e2", "feed", "2026-11-09T12:00:00+00:00"),
        _event("e3", "medication", "2026-11-09T13:00:00Z"),           # the other string form
        _event("e4", "medication", "2026-11-05T03:30:00+00:00"),      # 4 Nov 22:30 in New York: that barn day
        _event("x-turnout", "turnout_out", "2026-11-10T12:00:00+00:00"),  # not an owner-visible category
        _event("x-started", "feed", "2026-11-10T12:00:00+00:00", event_type="task.started"),
        _event("x-other-horse", "feed", "2026-11-10T12:00:00+00:00", horse="horse-1"),
        _event("x-other-barn", "feed", "2026-11-10T12:00:00+00:00", barn="barn-2"),
        _event("x-future", "feed", "2026-11-11T06:00:00+00:00"),      # after the window's last barn day
        _event("x-before", "feed", "2026-11-04T04:59:00+00:00"),      # 3 Nov in New York: before the window
    ]
    visits = [{"id": "v1", "barn_id": "barn-1", "horse_id": "horse-2", "category": "farrier", "retracted": False,
               "completed_at": "2026-11-06T15:00:00+00:00", "services": []},
              {"id": "v2", "barn_id": "barn-1", "horse_id": "horse-2", "category": "vet", "retracted": True,
               "completed_at": "2026-11-07T15:00:00+00:00"}]
    body = _get(_db(events, visits)).json()
    care, checks, prov = body["sources"]
    assert checks["state"] == "not_enough_information"
    assert care["state"] == "recorded" and care["dates"] == ["2026-11-04", "2026-11-09", "2026-11-10"]
    assert care["coverage"] == {"days_with_records": 3, "days_in_window": 7}
    assert [(o["kind"], o["count"]) for o in care["observations"]] == [("feed", 2), ("medication", 2)]
    assert care["last_recorded_at"] == "2026-11-10T12:00:00+00:00" and care["message"] == "Recorded on 3 of 7 days."
    assert prov["state"] == "recorded" and prov["dates"] == ["2026-11-06"]  # the retracted visit is not counted
    assert prov["observations"] == [{"kind": "farrier", "label": "Farrier visit", "count": 1,
                                     "last_at": "2026-11-06T15:00:00+00:00", "last_day": "2026-11-06"}]
    med = next(o for o in care["observations"] if o["kind"] == "medication")
    assert med["last_at"] == "2026-11-09T13:00:00+00:00" and med["last_day"] == "2026-11-09"  # the newer of "Z" and "+00:00"
    assert body["state"] == "recorded" and body["message"] is None
    assert "PRIVATE" not in json.dumps(body)  # counts and dates only, never the records' text


def test_records_only_before_the_window_are_stale_with_their_last_date():
    body = _get(_db([_event("old", "vet", "2026-10-20T16:00:00+00:00")])).json()
    care = body["sources"][0]
    assert care["state"] == "stale" and care["dates"] == [] and care["last_recorded_at"] == "2026-10-20T16:00:00+00:00"
    assert care["message"] == "Nothing recorded in this window." and care["last_recorded_day"] == "2026-10-20"
    assert body["state"] == "stale"
    wide = _get(_db([_event("old", "vet", "2026-10-20T16:00:00+00:00")]), days="30").json()
    assert wide["sources"][0]["state"] == "recorded" and wide["sources"][0]["dates"] == ["2026-10-20"]


def test_a_source_that_cannot_be_read_is_unavailable_and_the_pulse_is_partial(monkeypatch):
    db = _db([_event("e1", "feed", "2026-11-10T12:00:00+00:00")])

    def boom(*a, **k):
        raise RuntimeError("store unavailable")
    monkeypatch.setattr(db.horse_provider_visit_entries, "find", boom)
    body = _get(db).json()
    care, _checks, prov = body["sources"]
    assert care["state"] == "recorded"
    assert prov["state"] == "unavailable" and prov["message"] != wp.NOT_ENOUGH and prov["coverage"] is None
    assert body["load"] == "partial" and body["state"] == "partial"


def test_no_score_or_good_health_conclusion_anywhere():
    for db in (_db(), _db([_event("e1", "feed", "2026-11-10T12:00:00+00:00")])):
        db.horses.rows[1]["wellness_score"] = 97  # a stored score is never read or shown
        text = json.dumps(_get(db).json()).lower()
        for word in ("score", "healthy", "all clear", "all_clear", "good health", "diagnos", "97"):
            assert word not in text, word


def test_who_reads_the_pulse():
    db = _db()
    assert _get(db, OWNER).status_code == 200
    assert _get(db, MANAGER).status_code == 200
    assert _get(db, TRAINER).status_code == 404  # not Bella's trainer
    next(h for h in db.horses.rows if h["id"] == "horse-2")["trainer_id"] = "trainer-1"
    assert _get(db, TRAINER).status_code == 200
    assert _get(db, GROOM).status_code == 404
    assert _get(db, RIDER).status_code == 404  # not Bella's rider
    next(h for h in db.horses.rows if h["id"] == "horse-1")["rider_user_id"] = "rider-1"
    assert _client(db, RIDER).get("/api/horses/horse-1/wellness-pulse").status_code == 200  # Comet's rider
    assert _get(db, _user("owner-9", "horse_owner")).status_code == 404
    assert _get(db, _user("manager-b2", "barn_manager", barn_id="barn-2")).status_code == 404
    next(h for h in db.horses.rows if h["id"] == "horse-2")["removed_custodian_user_ids"] = ["owner-1", "manager-1"]
    assert _get(db, MANAGER).status_code == 404
    assert _get(db, OWNER).status_code == 200  # FD-27: the list never fences an owner


@pytest.mark.parametrize("days", ["0", "31", "abc", "7.5", "-1", " 7x"])
def test_the_window_is_one_to_thirty_days(days):
    assert _get(_db(), days=days).status_code == 422


def test_a_one_day_window_is_today_in_the_barn():
    body = _get(_db([_event("e1", "feed", "2026-11-10T04:00:00+00:00")]), days="1").json()  # 9 Nov in New York
    assert body["window"]["first_day"] == body["window"]["last_day"] == "2026-11-10"
    assert body["sources"][0]["state"] == "stale"


def test_the_pulse_writes_nothing():
    db = _db([_event("e1", "feed", "2026-11-10T12:00:00+00:00")])
    db.written.clear()
    _get(db)
    assert db.written == set()


def test_off_unless_switched_on():
    assert wp.enabled({}) is False and wp.enabled({wp.ENV: "true"}) is True
    assert asyncio.iscoroutinefunction(wp.pulse)


def _check(cid, check_type, status, at, horse="horse-2", barn="barn-1"):
    return {"id": cid, "horse_id": horse, "barn_id": barn, "check_type": check_type, "status": status, "checked_at": at,
            "notes": "PRIVATE check note", "payload": {"observation": "PRIVATE payload"}, "checked_by_user_id": "groom-1"}


def test_daily_checks_count_by_check_and_recorded_status_without_their_notes():
    """Founder, 31 Oct 15:21Z: owners see every care item and task on their horse (supersedes the Phase 1-C hide)."""
    checks = [_check("c1", "water", "ok", "2026-11-10T11:00:00+00:00"),
              _check("c2", "water", "needs_attention", "2026-11-09T11:00:00+00:00"),
              _check("c3", "water", "ok", "2026-11-09T21:00:00+00:00"),
              _check("c4", "bedding", "missed", "2026-11-08T12:00:00+00:00"),
              _check("x-other-horse", "water", "ok", "2026-11-10T11:00:00+00:00", horse="horse-1"),
              _check("x-other-barn", "water", "ok", "2026-11-10T11:00:00+00:00", barn="barn-2")]
    body = _get(_db(checks=checks)).json()
    daily = body["sources"][1]
    assert daily["key"] == "daily_checks" and daily["state"] == "recorded"
    assert daily["dates"] == ["2026-11-08", "2026-11-09", "2026-11-10"]
    water = next(o for o in daily["observations"] if o["kind"] == "water")
    assert water["label"] == "Water check" and water["count"] == 3 and water["by_status"] == {"ok": 2, "needs_attention": 1}
    bedding = next(o for o in daily["observations"] if o["kind"] == "bedding")
    assert bedding["by_status"] == {"missed": 1}
    assert "PRIVATE" not in json.dumps(body)  # notes are not part of the pulse
    for who in (MANAGER, GROOM):
        assert _get(_db(checks=checks), who).status_code == (200 if who is MANAGER else 404)


def _completion(cid, category, at, outcome="done", completed_at=None, voided=False):
    ev = _event(f"ev-{cid}", category, at)
    ev["task_id"] = f"task-{cid}"  # a completion event always names its task (task_engine.emit_event)
    ev["payload_snapshot"] = {"outcome": outcome, "completion_id": cid, "notes": "PRIVATE completion note"}
    row = {"id": cid, "task_id": f"task-{cid}", "completed_at": completed_at or at, **({"voided": True} if voided else {})}
    return ev, row


def test_recorded_care_drops_voided_completions_and_counts_the_corrected_outcome():
    e1, c1 = _completion("c1", "medication", "2026-11-10T12:00:00+00:00", outcome="issue")
    e2, c2 = _completion("c2", "medication", "2026-11-09T12:00:00+00:00")
    e3, c3 = _completion("c3", "feed", "2026-11-08T12:00:00+00:00")
    e4, c4 = _completion("c4", "feed", "2026-11-07T12:00:00+00:00", voided=True)  # voided on the completion row
    voided_ev = _event("void-c3", "feed", "2026-11-08T13:00:00+00:00", event_type="task.voided")
    voided_ev["payload_snapshot"] = {"voided_completion_id": "c3"}
    fix_old = _event("fix1", "medication", "2026-11-10T13:00:00+00:00", event_type="task.outcome_corrected")
    fix_old["payload_snapshot"] = {"completion_id": "c2", "before": "done", "after": "partial"}
    fix_new = _event("fix2", "medication", "2026-11-10T14:00:00+00:00", event_type="task.outcome_corrected")
    fix_new["payload_snapshot"] = {"completion_id": "c2", "before": "partial", "after": "refused"}
    db = _db([e1, e2, e3, e4, voided_ev, fix_new, fix_old])
    db.seed("task_completions", [c1, c2, c3, c4])
    care = _get(db).json()["sources"][0]
    assert care["dates"] == ["2026-11-09", "2026-11-10"]  # the voided feed completions are gone
    med = next(o for o in care["observations"] if o["kind"] == "medication")
    assert med["count"] == 2 and med["by_status"] == {"issue": 1, "refused": 1}  # the latest correction wins
    assert not any(o["kind"] == "feed" for o in care["observations"])


def test_recorded_care_is_dated_by_when_the_care_was_done():
    ev, row = _completion("c9", "feed", "2026-11-10T12:00:00+00:00", completed_at="2026-11-06T12:00:00+00:00")
    db = _db([ev])
    db.seed("task_completions", [row])
    assert _get(db).json()["sources"][0]["dates"] == ["2026-11-06"]  # completed offline on the 6th, synced on the 10th


def test_the_completion_lookup_is_led_by_the_events_task_ids():
    """The (task_id, client_completion_id) index serves the lookup, so a row is read through its task."""
    ev, row = _completion("c9", "feed", "2026-11-10T12:00:00+00:00", completed_at="2026-11-06T12:00:00+00:00")
    db = _db([ev])
    db.seed("task_completions", [{**row, "task_id": "another-task"}])  # same id, not this event's task
    assert _get(db).json()["sources"][0]["dates"] == ["2026-11-10"]  # not found through its task: dated as received


def test_a_rider_sees_recorded_care_but_not_checks_or_visits():
    checks = [_check("c1", "water", "ok", "2026-11-10T11:00:00+00:00", horse="horse-1")]
    visits = [{"id": "v1", "barn_id": "barn-1", "horse_id": "horse-1", "category": "vet", "retracted": False,
               "completed_at": "2026-11-06T15:00:00+00:00"}]
    db = _db([_event("e1", "feed", "2026-11-10T12:00:00+00:00", horse="horse-1")], visits, checks)
    next(h for h in db.horses.rows if h["id"] == "horse-1")["rider_user_id"] = "rider-1"
    body = _client(db, RIDER).get("/api/horses/horse-1/wellness-pulse").json()
    assert [s["key"] for s in body["sources"]] == ["recorded_care"]  # left out, never shown as empty
    assert "daily_checks" not in json.dumps(body) and "Vet visit" not in json.dumps(body)
    owner = _client(db, MANAGER).get("/api/horses/horse-1/wellness-pulse").json()
    assert [s["key"] for s in owner["sources"]] == ["recorded_care", "daily_checks", "provider_visits"]


def test_the_window_counts_calendar_days_across_a_daylight_saving_change():
    db = _db()
    spring = datetime(2026, 3, 9, 4, 30, tzinfo=timezone.utc)  # 00:30 EDT, the day after the clocks went forward
    for days, first in ((2, "2026-03-08"), (7, "2026-03-03")):
        body = asyncio.run(_orig_pulse(db, user=OWNER, barn_id="barn-1", horse_id="horse-2", days=str(days), now=spring))
        assert body["window"]["first_day"] == first and body["window"]["last_day"] == "2026-03-09", days
        assert body["window"]["start"] == ("2026-03-08T05:00:00+00:00" if days == 2 else "2026-03-03T05:00:00+00:00")


def test_an_old_void_event_without_its_completion_id_drops_nothing_else():
    old_void = _event("void-old", "feed", "2026-11-09T13:00:00+00:00", event_type="task.voided")
    old_void["payload_snapshot"] = {}  # written before voided_completion_id was carried
    unlinked = _event("e-unlinked", "feed", "2026-11-10T12:00:00+00:00")  # an older completion event with no id
    care = _get(_db([old_void, unlinked])).json()["sources"][0]
    assert care["state"] == "recorded" and care["dates"] == ["2026-11-10"]

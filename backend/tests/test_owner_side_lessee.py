"""Founder, 31 Oct 2026 18:21Z (Q2, via the lead): "No, owner side only". Owners, their verified guardians and
active lessees see care items; a rider who only rides sees recorded care, as today (owner transparency T1d).

An active lessee joins the owner side on the timeline (every task and what happened, notes held) and on daily
checks, alerts and history (structured facts, notes held). A lease that expired, was revoked, or is past its end
but not yet swept does not.
Fake DB, no network, no Mongo.
"""
from __future__ import annotations

from typing import Any, Dict

import task_engine
from core import leasee_grants
from test_owner_sees_every_care_item import _ev, _timeline
from test_owner_sees_everything import _client as ledger_client, _db as ledger_db
from test_role_scoping_audit_batch3 import RIDER, _client as timeline_client, _db as timeline_db

LESSEE = {"id": "lessee-1", "role": "rider", "barn_id": "barn-1", "email": "lessee@x.test", "full_name": "Lee"}


LAPSED = [{"status": "expired"}, {"status": "revoked"},
          {"status": "active", "ends_at": "2026-01-01T00:00:00+00:00"}]  # the last: past its end, not yet swept


def _lease(horse_id: str, status: str = "active", **extra) -> Dict[str, Any]:
    return {"id": f"lease-{horse_id}", "horse_id": horse_id, "barn_id": "barn-1", "grant_type": leasee_grants.GRANT_TYPE,
            "grantee_user_id": LESSEE["id"], "status": status, **extra}


def _leased(db, horse_id: str, status: str = "active", **extra):
    horse = next(h for h in db.horses.rows if h["id"] == horse_id)
    horse[leasee_grants.HORSE_FIELD] = [LESSEE["id"]]
    db.users.rows.append(dict(LESSEE))
    db[leasee_grants.COLLECTION].rows.append(_lease(horse_id, status, **extra))
    return db


def _events():
    return [_ev("feed-done", "task.completed", "feed", "2026-10-31T08:00:00+00:00", title="AM feed"),
            _ev("turnout", "task.completed", "turnout_out", "2026-10-31T09:00:00+00:00", title="PRIVATE out",
                notes="PRIVATE turnout note"),
            _ev("stall-skip", "task.skipped", "stall_clean", "2026-10-31T10:00:00+00:00", notes="PRIVATE")]


def _timeline_for(monkeypatch, user, db):
    db.task_events.rows += _events()
    r = timeline_client(db, user, monkeypatch).get("/api/horses/h-olive/timeline")
    return r.status_code, ({e["id"]: e for e in r.json()["items"]} if r.status_code == 200 else {})


def test_an_active_lessee_sees_every_task_with_notes_held(monkeypatch):
    status, seen = _timeline_for(monkeypatch, LESSEE, _leased(timeline_db(), "h-olive"))
    assert status == 200 and {"feed-done", "turnout", "stall-skip"} <= set(seen)
    for eid in ("turnout", "stall-skip"):
        assert "PRIVATE" not in str(seen[eid]), eid
    assert "e-staff" not in seen  # an internal stream is never the owner side's


def test_a_lease_that_lapsed_gets_no_timeline(monkeypatch):
    for lapsed in LAPSED:
        status, _ = _timeline_for(monkeypatch, LESSEE, _leased(timeline_db(), "h-olive", **lapsed))
        assert status == 404, lapsed


def test_a_lapsed_lessee_who_also_rides_keeps_the_curated_view(monkeypatch):
    db = _leased(timeline_db(), "h-olive", status="expired")
    db.horses.rows[0]["rider_user_id"] = LESSEE["id"]
    status, seen = _timeline_for(monkeypatch, LESSEE, db)
    assert status == 200 and list(seen) == ["feed-done"]


def test_a_rider_who_only_rides_keeps_the_curated_view(monkeypatch):
    db = timeline_db()
    db.horses.rows[0]["rider_user_id"] = RIDER["id"]
    status, seen = _timeline_for(monkeypatch, RIDER, db)
    assert status == 200 and list(seen) == ["feed-done"]


def test_an_active_lessee_reads_checks_alerts_and_history_without_notes():
    db = ledger_db()
    db.horse_daily_check_logs.rows[0]["ai_care_review"] = {"actual_snapshot": {"notes": "PRIVATE transcript"}}
    db.horse_ledger_alerts.rows[0]["resolution_note"] = "PRIVATE resolved"
    _leased(db, "h-bella")
    lessee = ledger_client(db, LESSEE)
    for path in ("daily-checks", "alerts", "history"):
        r = lessee.get(f"/api/horse-ledger/h-bella/{path}")
        assert r.status_code == 200, (path, r.text)
        assert "PRIVATE" not in r.text and "not finishing hay" not in r.text, path


def test_a_lapsed_lease_reads_none_of_them():
    for lapsed in LAPSED:
        lessee = ledger_client(_leased(ledger_db(), "h-bella", **lapsed), LESSEE)
        for path in ("daily-checks", "alerts", "history"):
            assert lessee.get(f"/api/horse-ledger/h-bella/{path}").status_code == 403, (lapsed, path)


def test_the_timeline_gate_is_unchanged_for_a_stranger(monkeypatch):
    stranger = {**LESSEE, "id": "nobody"}
    status, _ = _timeline_for(monkeypatch, stranger, timeline_db())
    assert status == 404
    assert task_engine.OWNER_TIMELINE_EVENT_TYPES  # the wide view is defined once, in task_engine

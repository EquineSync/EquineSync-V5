"""Founder, 31 Oct 2026 15:21Z: owners see every care item and task on their horse.

Owner transparency slice T1 (no notes yet):
- The owner timeline shows every task category and event. Notes, reasons and a custom task's free-text
  title stay only where owners already saw them (completions in the five original categories) until the
  reviewed notes release.
- The owner side reads daily checks, alerts and history: the direct owner as today, and a linked owner
  record's person or a minor owner's verified guardian, with notes held.
Fake DB, no network, no Mongo.
"""
from __future__ import annotations

from typing import Any, Dict

import task_engine
from test_owner_sees_everything import OTHER_OWNER, OWNER, _client as ledger_client, _db as ledger_db
from test_role_scoping_audit_batch3 import GROOM, OLIVE, PARENT, _client as timeline_client, _db as timeline_db

T = task_engine.DEFAULT_TENANT_ID


def _ev(eid, event_type, category, at, **snap) -> Dict[str, Any]:
    return {"id": eid, "tenant_id": T, "barn_id": "barn-1", "subject_horse_ids": ["h-olive"], "event_type": event_type,
            "category": category, "actor_user_id": "groom-1", "occurred_at": at, "payload_snapshot": snap}


def _timeline(monkeypatch, user, events):
    db = timeline_db()
    db.task_events.rows += events
    r = timeline_client(db, user, monkeypatch).get("/api/horses/h-olive/timeline")
    assert r.status_code == 200, r.text
    return {e["id"]: e for e in r.json()["items"]}


def test_the_owner_timeline_shows_every_task_category_and_event(monkeypatch):
    events = [
        _ev("feed-done", "task.completed", "feed", "2026-10-31T08:00:00+00:00", title="AM feed", notes="Ate it all"),
        _ev("turnout", "task.completed", "turnout_out", "2026-10-31T09:00:00+00:00", title="Turnout", notes="PRIVATE turnout note"),
        _ev("stall-skip", "task.skipped", "stall_clean", "2026-10-31T10:00:00+00:00", title="Stall clean", notes="PRIVATE"),
        _ev("med-void", "task.voided", "medication", "2026-10-31T11:00:00+00:00", title="Bute", reason="PRIVATE wrong horse"),
        _ev("med-fix", "task.outcome_corrected", "medication", "2026-10-31T12:00:00+00:00", title="Bute",
            after="refused", reason="PRIVATE correction"),
        _ev("custom", "task.created", "custom", "2026-10-31T13:00:00+00:00", title="PRIVATE lunge before Emma's lesson"),
        _ev("custom-done", "task.completed", "custom", "2026-10-31T14:00:00+00:00", title="PRIVATE custom title"),
        _ev("internal-done", "task.completed", "internal", "2026-10-31T15:00:00+00:00", title="Staff stream"),
    ]
    seen = _timeline(monkeypatch, OLIVE, events)
    assert set(seen) == {"feed-done", "turnout", "stall-skip", "med-void", "med-fix", "custom", "custom-done"}
    assert "e-staff" not in seen and "internal-done" not in seen  # an internal stream is still never an owner's
    assert seen["feed-done"]["payload_snapshot"]["notes"] == "Ate it all"  # already visible before the ruling
    assert seen["med-fix"]["payload_snapshot"]["after"] == "refused" and seen["turnout"]["payload_snapshot"]["title"] == "Turnout"
    for eid in ("turnout", "stall-skip", "med-void", "med-fix", "custom", "custom-done"):
        assert "PRIVATE" not in str(seen[eid]), eid  # notes, reasons and custom titles held until the notes release
    assert seen["custom"]["payload_snapshot"]["title"] is None


def test_staff_still_read_the_full_timeline(monkeypatch):
    seen = _timeline(monkeypatch, GROOM, [_ev("turnout", "task.completed", "turnout_out", "2026-10-31T09:00:00+00:00",
                                              title="Turnout", notes="Staff note")])
    assert seen["turnout"]["payload_snapshot"]["notes"] == "Staff note" and "e-staff" in seen


def test_a_stranger_still_gets_no_timeline(monkeypatch):
    db = timeline_db()
    assert timeline_client(db, PARENT, monkeypatch).get("/api/horses/h-olive/timeline").status_code == 404


# ---------------- daily checks, alerts and history for the owner side ----------------

LINKED = {"id": "linked-1", "role": "horse_owner", "barn_id": "barn-1", "email": "linked@x.test"}
GUARDIAN = {"id": "guardian-1", "role": "parent", "barn_id": "barn-1", "email": "g@x.test"}
STRANGER_PARENT = {"id": "parent-9", "role": "parent", "barn_id": "barn-1", "email": "p9@x.test"}


def _ledger(monkeypatch=None):
    db = ledger_db()
    db.horses.rows[0]["secondary_owner_ids"] = ["own-rec-1"]  # a linked owner record (linked-1 is its person)
    db.owners.rows.append({"id": "own-rec-1", "barn_id": "barn-1", "user_id": "linked-1"})
    db.users.rows += [dict(LINKED), dict(GUARDIAN), dict(STRANGER_PARENT)]
    db.horse_ledger_alerts.rows[0]["resolution_note"] = "PRIVATE resolved by the barn"
    return db


def test_the_direct_owner_reads_checks_and_alerts_with_their_notes_as_before():
    db = _ledger()
    owner = ledger_client(db, OWNER)
    assert owner.get("/api/horse-ledger/h-bella/daily-checks").json()["items"][0]["notes"] == "not finishing hay"
    assert owner.get("/api/horse-ledger/h-bella/alerts").json()["items"][0]["resolution_note"] == "PRIVATE resolved by the barn"


def test_a_linked_owner_record_reads_checks_alerts_and_history_without_notes():
    db = _ledger()
    linked = ledger_client(db, LINKED)
    checks = linked.get("/api/horse-ledger/h-bella/daily-checks")
    assert checks.status_code == 200, checks.text
    row = checks.json()["items"][0]
    assert "notes" not in row and "payload" not in row and row["check_type"]
    alerts = linked.get("/api/horse-ledger/h-bella/alerts")
    assert alerts.status_code == 200 and alerts.json()["items"][0]["title"] == "Appetite drop"
    assert all("resolution_note" not in a for a in alerts.json()["items"])
    assert linked.get("/api/horse-ledger/h-bella/history").status_code == 200


def test_a_minor_owners_verified_guardian_reads_them_too(monkeypatch):
    db = _ledger()
    db.horses.rows[0]["primary_owner_id"] = "minor-1"

    async def resolve(db_, *, barn_id, user_ids):
        return [{"user_id": "minor-1", "guardian_user_ids": ["guardian-1"]}] if "minor-1" in list(user_ids) else []
    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", resolve)
    guardian = ledger_client(db, GUARDIAN)
    r = guardian.get("/api/horse-ledger/h-bella/daily-checks")
    assert r.status_code == 200 and all("notes" not in c for c in r.json()["items"])
    assert ledger_client(db, STRANGER_PARENT).get("/api/horse-ledger/h-bella/daily-checks").status_code == 403


def test_others_are_still_refused():
    db = _ledger()
    for path in ("daily-checks", "alerts", "history"):
        assert ledger_client(db, OTHER_OWNER).get(f"/api/horse-ledger/h-bella/{path}").status_code == 404, path
        assert ledger_client(db, STRANGER_PARENT).get(f"/api/horse-ledger/h-bella/{path}").status_code == 403, path

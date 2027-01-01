"""The AI review behind a daily check stays off owner paths (lead, 1 Nov 2026).

An owner reads the recorded check, the care fact; the ai_care_review record is staff working material, and its
actual_snapshot can quote a transcript with other people's words or minors' names. The direct owner's daily checks,
the owner view of the composed ledger and a ledger grant's packet leave it out; staff still read it. Fake DB, no Mongo;
the fake here honours exclusion projections, which the shared fake ignores.
"""
from __future__ import annotations

import asyncio

import pytest

import test_owner_sees_everything as ledger
from test_owner_sees_everything import MANAGER, OWNER, _client, _db

QUOTE = "PRIVATE transcript: Emma (9) said the gate was open"


@pytest.fixture(autouse=True)
def projecting_fake(monkeypatch):
    find = ledger._RichColl.find

    def projected(self, query=None, projection=None):
        cursor = find(self, query, projection)
        dropped = [k for k, v in (projection or {}).items() if v == 0]
        cursor.rows = [{k: v for k, v in r.items() if k not in dropped} for r in cursor.rows]
        return cursor
    monkeypatch.setattr(ledger._RichColl, "find", projected)


def _seeded():
    db = _db()
    check = db.horse_daily_check_logs.rows[0]
    check["ai_care_review"] = {"source_job_id": "job-1", "actual_snapshot": {"notes": QUOTE}}
    return db, check


def test_the_direct_owner_reads_the_check_without_its_ai_review():
    db, check = _seeded()
    r = _client(db, OWNER).get("/api/horse-ledger/h-bella/daily-checks")
    assert r.status_code == 200, r.text
    row = next(i for i in r.json()["items"] if i["id"] == check["id"])
    assert row["notes"] == check["notes"] and row["check_type"] == check["check_type"]  # the care fact, as recorded
    assert "ai_care_review" not in row and QUOTE not in r.text


def test_staff_still_read_the_ai_review():
    db, check = _seeded()
    r = _client(db, MANAGER).get("/api/horse-ledger/h-bella/daily-checks")
    row = next(i for i in r.json()["items"] if i["id"] == check["id"])
    assert row["ai_care_review"]["actual_snapshot"]["notes"] == QUOTE


def test_the_composed_ledger_owner_view_leaves_it_out_and_the_staff_view_keeps_it():
    db, check = _seeded()
    owner = _client(db, OWNER).get("/api/horse-ledger/h-bella")
    assert owner.status_code == 200, owner.text
    recent = owner.json()["daily_checks_recent"]
    assert any(c["id"] == check["id"] for c in recent) and QUOTE not in owner.text
    staff = _client(db, MANAGER).get("/api/horse-ledger/h-bella").json()["daily_checks_recent"]
    assert next(c for c in staff if c["id"] == check["id"])["ai_care_review"]["actual_snapshot"]["notes"] == QUOTE


def test_a_ledger_grant_packet_leaves_it_out():
    from core.horse_ledger_grants import compose_granted_view
    db, check = _seeded()
    horse = db.horses.rows[0]
    packet = asyncio.run(compose_granted_view(db, horse, {"id": "grant-1", "horse_id": horse["id"], "redactions": []}))
    rows = [c for c in str(packet).split("'id': ") if c.startswith(f"'{check['id']}'")]
    assert rows and QUOTE not in str(packet) and "ai_care_review" not in str(packet)


def test_a_ledger_grant_packet_leaves_out_the_late_change_bookkeeping():
    """FF-39-R006 D5: who made a check's last change and when, and each person's latest change on it, order late
    changes on the server; a grant's packet never carries them."""
    from core.horse_ledger_grants import compose_granted_view
    db, check = _seeded()
    check.update(amended_by_user_id="user-groom-1", last_amend_made_at="2026-12-27T08:00:00+00:00",
                 amend_made_at_by={"user-groom-1": "2026-12-27T08:00:00+00:00"},
                 last_reviewed_amended_at="2026-12-27T09:00:00+00:00")
    horse = db.horses.rows[0]
    packet = str(asyncio.run(compose_granted_view(db, horse, {"id": "grant-1", "horse_id": horse["id"],
                                                               "redactions": []})))
    assert f"'{check['id']}'" in packet
    for field in ("amended_by_user_id", "last_amend_made_at", "amend_made_at_by", "last_reviewed_amended_at"):
        assert field not in packet, field


def test_the_direct_owner_never_sees_the_barns_note_review():
    """Owner transparency T5 (founder, 1 Nov 2026 05:14Z): the barn's review of a legacy note is staff-side."""
    db, check = _seeded()
    check["notes_review"] = {"state": "released", "by": {"user_id": "mgr-1", "name": "Manager"}}
    db.horse_ledger_alerts.rows[0]["notes_review"] = {"state": "released", "by": {"user_id": "mgr-1"}}
    for path in ("/api/horse-ledger/h-bella/daily-checks", "/api/horse-ledger/h-bella/alerts", "/api/horse-ledger/h-bella"):
        r = _client(db, OWNER).get(path)
        assert r.status_code == 200 and "notes_review" not in r.text, path
    staff = _client(db, MANAGER).get("/api/horse-ledger/h-bella/daily-checks").json()["items"]
    assert any(i.get("notes_review") for i in staff)  # staff still see who released it

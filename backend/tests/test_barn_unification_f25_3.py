"""F-25-3 (2 Oct 2026): one barn record.

The facility profile the setup wizard edits lived in ``barn``; everything else
lives in ``barns``. The profile now lives in ``barns``; an un-migrated barn is
still read from ``barn`` until the one-time migration marks it. Fake-DB tests.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(BACKEND / "tests") not in sys.path:
    sys.path.insert(0, str(BACKEND / "tests"))

from test_barn_invoice_payments import _FakeDB  # noqa: E402
from core import barn_unification as bu  # noqa: E402
from core.tenancy import BARN_PROFILE_FLAG, find_barn_doc, write_barn_profile  # noqa: E402


def _run(coro):
    return asyncio.run(coro)


def test_an_unmigrated_barn_reads_its_profile_from_the_wizard_record_and_the_rest_from_barns():
    db = _FakeDB()
    db.barn.rows.append({"id": "b1", "name": "Willow Creek", "timezone": "America/Chicago", "address": "1 Lane"})
    db.barns.rows.append({"id": "b1", "name": "Seed Name", "status": "active", "stripe_connect_account_id": "acct_1"})
    doc = _run(find_barn_doc(db, "b1"))
    assert (doc["name"], doc["timezone"], doc["status"], doc["stripe_connect_account_id"]) == ("Willow Creek", "America/Chicago", "active", "acct_1")
    assert _run(find_barn_doc(db, "b1", {"_id": 0, "name": 1})) == {"name": "Willow Creek"}
    # either collection alone still resolves (the F-25-2 existence check)
    db.barn.rows.append({"id": "wizard-only", "name": "Wizard Only"})
    db.barns.rows.append({"id": "platform-only", "status": "active"})
    assert _run(find_barn_doc(db, "wizard-only"))["name"] == "Wizard Only"
    assert _run(find_barn_doc(db, "platform-only"))["status"] == "active"
    assert _run(find_barn_doc(db, "nope")) is None and _run(find_barn_doc(db, None)) is None


def test_a_profile_write_lands_on_barns_and_becomes_authoritative():
    db = _FakeDB()
    db.barn.rows.append({"id": "b1", "name": "Old Name", "timezone": "America/Chicago"})
    db.barns.rows.append({"id": "b1", "status": "active"})
    _run(write_barn_profile(db, "b1", {"name": "New Name", "timezone": "America/Denver"}))
    row = db.barns.rows[0]
    assert (row["name"], row["timezone"], row["status"], row[BARN_PROFILE_FLAG]) == ("New Name", "America/Denver", "active", True)
    assert _run(find_barn_doc(db, "b1"))["name"] == "New Name"   # the stale wizard record no longer wins
    assert db.barn.rows[0]["name"] == "Old Name"                  # and is left untouched


def test_the_migration_copies_the_profile_fills_gaps_reports_replacements_and_is_idempotent():
    db = _FakeDB()
    db.barn.rows.extend([
        {"id": "b1", "name": "Willow Creek", "timezone": "America/Chicago", "address": "", "created_by": "u1",
         "quiet_hours_enabled": True, "quiet_hours_start": "21:00", "quiet_hours_end": "06:30"},
        {"id": "b2", "name": "Wizard Only", "facility_type": "boarding"},
    ])
    db.barns.rows.extend([
        {"id": "b1", "name": "Seed Name", "status": "active", "stripe_connect_account_id": "acct_1", "created_by": "seed"},
        {"id": "b3", "status": "active"},
    ])

    dry = _run(bu.unify(db, apply=False))
    assert db.barns.rows[0]["name"] == "Seed Name" and len(db.barns.rows) == 2   # a dry run writes nothing
    b1 = next(b for b in dry["barns"] if b["barn_id"] == "b1")
    assert b1["fields_replaced"] == ["name"] and "timezone" in b1["fields_copied"] and "address" not in b1["fields_copied"]
    assert "created_by" not in b1["fields_copied"]                                # barns already holds one; a gap-fill never overwrites
    assert next(b for b in dry["barns"] if b["barn_id"] == "b2")["creates_row"] is True
    assert dry["platform_only_marked"] == 1

    applied = _run(bu.unify(db, apply=True))
    rows = {r["id"]: r for r in db.barns.rows}
    assert (rows["b1"]["name"], rows["b1"]["timezone"], rows["b1"]["status"], rows["b1"]["created_by"]) == ("Willow Creek", "America/Chicago", "active", "seed")
    assert rows["b1"]["stripe_connect_account_id"] == "acct_1" and rows["b1"][BARN_PROFILE_FLAG] is True
    assert rows["b2"]["name"] == "Wizard Only" and rows["b2"][BARN_PROFILE_FLAG] is True
    assert rows["b3"][BARN_PROFILE_FLAG] is True
    assert len(db.barn.rows) == 2                                                  # nothing deleted
    assert sorted(a["resource_id"] for a in db.audit_log.rows) == ["b1", "b2", "b3"]  # F-29-1: the marker-only barn is audited too
    assert len(applied["barns"]) == 2

    again = _run(bu.unify(db, apply=True))
    assert again["barns"] == [] and again["skipped_already_unified"] == 2 and again["platform_only_marked"] == 0
    assert len(db.audit_log.rows) == 3



def test_every_row_the_script_touches_is_on_the_audit_log_f29_1():
    """F-29-1: production had no legacy collection, so all four barns took the
    marker-only path, which wrote no audit row. That path audits now, and a
    barn marked by the earlier run gets its row afterwards, dated when it was
    marked and labelled as such. A further run adds nothing."""
    db = _FakeDB()
    db.barns.rows += [
        {"id": "b-new", "name": "New"},
        {"id": "b-marked-earlier", "name": "Earlier", BARN_PROFILE_FLAG: True, "barn_unified_at": "2026-10-02T16:00:00+00:00"},
    ]
    dry = _run(bu.unify(db, apply=False))
    assert (dry["platform_only_marked"], dry["audit_rows_recorded_after_the_fact"]) == (1, 1)
    assert db.audit_log.rows == []

    applied = _run(bu.unify(db, apply=True))
    assert (applied["platform_only_marked"], applied["audit_rows_recorded_after_the_fact"]) == (1, 1)
    rows = {r["resource_id"]: r for r in db.audit_log.rows}
    assert set(rows) == {"b-new", "b-marked-earlier"}
    assert all(r["action"] == "admin.barn.collections_unified" and r["metadata"]["platform_only"] is True for r in rows.values())
    late = rows["b-marked-earlier"]
    assert late["ts"] == "2026-10-02T16:00:00+00:00" and late["metadata"]["recorded_after_the_fact"] is True
    assert "recorded_after_the_fact" not in rows["b-new"]["metadata"]

    again = _run(bu.unify(db, apply=True))
    assert (again["platform_only_marked"], again["audit_rows_recorded_after_the_fact"]) == (0, 0)
    assert len(db.audit_log.rows) == 2


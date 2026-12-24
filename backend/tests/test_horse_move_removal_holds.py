"""The old barn's removal of what it kept about a horse that left (core/horse_moves.delete_retained) leaves what a legal
hold covers (the lead on #1672, 8023155691).

Since the clinical archive (the lead, 8028475205 and 8033271976) the clinical side is archived, not deleted, held or
not: a hold keeps a record, not the barn's view of it (test_horse_move_clinical_archive.py). So a hold now keeps back
only what the removal deletes, the daily checks, ledger alerts and feed tasks:
- the active holds are read once, at the start;
- each of those collections loses only the rows no hold covers (core.retention.hold_clauses).

The barn sees the counts and one total of rows kept back, never a hold. Which hold kept how many goes only in the audit
row, as the retention job reports it. While anything is kept back the removal stays open, so a later run removes what's
no longer held, and nothing twice.

Synthetic rows only. Real app and MongoDB."""
from __future__ import annotations

import asyncio
import os

import motor.motor_asyncio
import pytest
from fastapi import HTTPException

from core import horse_moves as hm
from core import retained_archive as ra
from core.auth import create_token

SOURCE, DEST, HORSE, MOVE = "barn_hmh_old", "barn_hmh_new", "h_hmh", "move_hmh"
MANAGER = {"id": "mgr_hmh", "role": "barn_manager", "barn_id": SOURCE}
ROWS = {"medications": ["med-1", "med-2"], "medication_logs": ["log-1", "log-2", "log-3"],
        "vet_records": ["vet-1", "vet-2"], "farrier_history": ["far-1"], "injuries": ["inj-1"], "wellness": ["well-1"],
        "horse_daily_check_logs": ["dc-1"], "horse_ledger_alerts": ["al-1"], "feed_tasks": ["ft-1"]}
CLINICAL = {name: ids for name, ids in ROWS.items() if name in ra.COLLECTIONS}
DELETED = {name: ids for name, ids in ROWS.items() if name not in ra.COLLECTIONS}
RECORDS = {"rec-1": ("log-1", "mgr_hmh"), "rec-2": ("log-2", "nurse_hmh"), "rec-3": ("log-3", "mgr_hmh")}


@pytest.fixture
def world(isolated_app_database):
    """A horse that moved from SOURCE to DEST, a finished move, and everything the old barn kept: two orders (log-1 and
    log-2 belong to med-1, log-3 to med-2), a correction record on each log, and one row of each other kind.
    nurse_hmh wrote vet-1 and dc-1, and corrected log-2."""
    db = isolated_app_database
    db.barns.insert_many([{"id": SOURCE, "name": "Old Barn", "status": "active"},
                          {"id": DEST, "name": "New Barn", "status": "active"}])
    for uid, role in (("mgr_hmh", "barn_manager"), ("nurse_hmh", "groom")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role,
                             "barn_id": SOURCE, "email_verified": True, "account_status": "active",
                             "role_status": "active", "minor_status": "adult"})
    db.horses.insert_one({"id": HORSE, "barn_id": DEST, "name": "Comet"})
    db[hm.COLLECTION].insert_one({"id": MOVE, "kind": hm.KIND_FACILITY, "status": "completed", "horse_id": HORSE,
                                  "source_barn_id": SOURCE, "destination_barn_id": DEST,
                                  "initiated_by_user_id": "mgr_hmh", "owner_user_ids": [], "created_at": "2026-12-20"})
    for name, ids in ROWS.items():
        for rid in ids:
            row = {"id": rid, "barn_id": SOURCE, "horse_id": HORSE}
            if name == "medication_logs":
                row["medication_id"] = "med-2" if rid == "log-3" else "med-1"
            if rid in ("vet-1", "dc-1"):
                row["created_by"] = "nurse_hmh"
            db[name].insert_one(row)
    for rid, (log, by) in RECORDS.items():
        db.correction_records.insert_one({"id": rid, "target": {"resource_type": "medication_log", "id": log,
                                                                "barn_id": SOURCE}, "operator": {"user_id": by}})
    return db


def _hold(db, hold_id, scope):
    db.legal_holds.insert_one({"id": hold_id, "status": "active", "scope": scope, "reference": f"case {hold_id}",
                               "reason": "litigation", "placed_at": "2026-12-01T00:00:00+00:00"})


def _run(db, work):
    async def go():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await work(client[db.name])
        finally:
            client.close()
    return asyncio.run(go())


def _remove(db):
    return _run(db, lambda m: hm.delete_retained(m, MANAGER, MOVE))


def _left(db):
    """What the old barn still has in sight: each collection's ids no removal archived, and the correction records."""
    out = {name: sorted(r["id"] for r in db[name].find({"barn_id": SOURCE, **ra.NOT_ARCHIVED}, {"_id": 0, "id": 1}))
           for name in ROWS}
    return {name: ids for name, ids in out.items() if ids}, sorted(r["id"] for r in db.correction_records.find())


def _all_archived(db):
    return all(db[name].count_documents({"id": {"$in": ids}, ra.ARCHIVED_AT: {"$type": "string"}}) == len(ids)
               for name, ids in CLINICAL.items())


def test_with_no_hold_the_clinical_side_is_archived_and_the_rest_goes(world):
    row = _remove(world)
    assert _left(world) == ({}, sorted(RECORDS)) and _all_archived(world)
    deleted = {k: v for k, v in row["retained_deleted_counts"].items() if v}
    assert deleted == {name: len(ids) for name, ids in DELETED.items()}
    assert row["retained_archived_counts"] == {name: len(ids) for name, ids in CLINICAL.items()}
    assert row["retained_kept_back"] == 0 and row["retained_deleted_at"] and row["can_delete_retained"] is False


HOLDS = {
    "the barn": ({"barn_id": SOURCE}, DELETED),
    "one alert": ({"collection": "horse_ledger_alerts", "record_id": "al-1"}, {"horse_ledger_alerts": ["al-1"]}),
    "a person": ({"user_id": "nurse_hmh"}, {"horse_daily_check_logs": ["dc-1"]}),
    # A hold on a clinical row keeps it archived, never in sight: nothing is kept back.
    "one log": ({"collection": "medication_logs", "record_id": "log-1"}, {}),
    "one order": ({"collection": "medications", "record_id": "med-2"}, {}),
}


@pytest.mark.parametrize("kind", sorted(HOLDS))
def test_a_hold_keeps_exactly_its_rows_back(world, kind):
    scope, rows_left = HOLDS[kind]
    _hold(world, "hold-1", scope)
    row = _remove(world)
    assert _left(world) == (rows_left, sorted(RECORDS)), kind
    assert _all_archived(world), kind
    assert row["retained_kept_back"] == sum(len(ids) for ids in rows_left.values()), kind
    removed = {name: len(ids) - len(rows_left.get(name, [])) for name, ids in DELETED.items()}
    deleted = {k: v for k, v in row["retained_deleted_counts"].items() if v}
    assert deleted == {k: v for k, v in removed.items() if v}, kind


def test_a_lifted_hold_keeps_nothing(world):
    _hold(world, "hold-1", {"barn_id": SOURCE})
    world.legal_holds.update_one({"id": "hold-1"}, {"$set": {"status": "lifted"}})
    row = _remove(world)
    assert _left(world) == ({}, sorted(RECORDS)) and row["retained_kept_back"] == 0 and row["retained_deleted_at"]


def test_the_removal_stays_open_and_a_later_run_after_the_hold_lifts_removes_the_rest(world):
    _hold(world, "hold-1", {"collection": "horse_ledger_alerts", "record_id": "al-1"})
    first = _remove(world)
    assert first["retained_kept_back"] == 1 and not first.get("retained_deleted_at")
    assert first["can_delete_retained"] is True
    assert _left(world) == ({"horse_ledger_alerts": ["al-1"]}, sorted(RECORDS))
    again = _remove(world)                                          # still held: nothing more goes, still open
    assert again["retained_kept_back"] == 1 and again["can_delete_retained"] is True
    assert again["retained_deleted_counts"] == first["retained_deleted_counts"]
    assert again["retained_archived_counts"] == first["retained_archived_counts"]   # nothing archived twice
    world.legal_holds.update_one({"id": "hold-1"}, {"$set": {"status": "lifted"}})
    last = _remove(world)
    assert _left(world) == ({}, sorted(RECORDS))
    assert last["retained_kept_back"] == 0 and last["retained_deleted_at"] and last["can_delete_retained"] is False
    # Each row counted once, across the three runs.
    assert {k: v for k, v in last["retained_deleted_counts"].items() if v} == {n: len(i) for n, i in DELETED.items()}
    assert last["retained_archived_counts"] == {name: len(ids) for name, ids in CLINICAL.items()}
    with pytest.raises(HTTPException) as done:
        _remove(world)
    assert done.value.status_code == 403                             # finished: there's nothing left to ask for


def _as_editor(world, request_id):
    from core import transition_editor_commands as te

    async def run(m):
        token = te.CURRENT.set(request_id)
        try:
            return await hm.delete_retained(m, MANAGER, MOVE)
        except HTTPException as refused:
            return {"refused": refused.status_code}
        finally:
            te.CURRENT.reset(token)
    return _run(world, run)


def test_the_bound_counts_the_rows_each_step_takes(world, monkeypatch):
    """The editor's bound (te.REMOVAL_LIMIT) counts the rows a step archives or deletes, never a held one."""
    from core import transition_editor_commands as te
    monkeypatch.setattr(te, "REMOVAL_LIMIT", 3)                    # three logs: within it
    row = _as_editor(world, "req-hmh-1")
    assert "refused" not in row, row
    assert row["retained_archived_counts"]["medication_logs"] == 3


def test_the_bound_refuses_more_than_it_allows_before_anything_changes(world, monkeypatch):
    from core import transition_editor_commands as te
    monkeypatch.setattr(te, "REMOVAL_LIMIT", 2)                    # three logs: past it
    assert _as_editor(world, "req-hmh-2") == {"refused": 409}
    assert _left(world) == (ROWS, sorted(RECORDS))                  # refused before any row is archived or deleted


def test_a_deleted_step_past_the_bound_is_refused_before_anything_is_archived(world, monkeypatch):
    from core import transition_editor_commands as te
    monkeypatch.setattr(te, "REMOVAL_LIMIT", 3)                    # three logs fit; four daily checks don't
    extra = [{"id": f"dc-x{i}", "barn_id": SOURCE, "horse_id": HORSE} for i in range(3)]
    world.horse_daily_check_logs.insert_many(extra)
    assert _as_editor(world, "req-hmh-3") == {"refused": 409}
    assert _left(world)[0].get("medication_logs") == ROWS["medication_logs"]   # no log archived
    world.horse_daily_check_logs.delete_many({"id": {"$in": [r["id"] for r in extra]}})
    assert _left(world) == (ROWS, sorted(RECORDS))


def _headers():
    return {"Authorization": f"Bearer {create_token('mgr_hmh', 'barn_manager', SOURCE)}",
            "Content-Type": "application/json"}


def test_the_barn_sees_only_a_total_and_the_audit_row_names_the_hold(client, world, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "retention_hold_trace")
    _hold(world, "hold-1", {"collection": "horse_ledger_alerts", "record_id": "al-1"})
    _hold(world, "hold-2", {"user_id": "nurse_hmh"})
    resp = client.post(f"/api/horse-moves/{MOVE}/delete-retained", headers=_headers())
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["retained_kept_back"] == 2 and body["can_delete_retained"] is True
    assert not body.get("retained_deleted_at")
    stored = world[hm.COLLECTION].find_one({"id": MOVE}, {"_id": 0})
    for seen in (body, stored):                                     # never a hold, its reference or its reason
        assert "hold" not in str(seen) and "litigation" not in str(seen) and "case hold" not in str(seen)
    audit = world.audit_log.find_one({"action": "horse_move.retained_records_deleted", "resource_id": MOVE})
    meta = audit["metadata"]
    assert meta["retained_kept_back"] == 2
    assert meta["kept_back_counts"] == {"horse_ledger_alerts": 1, "horse_daily_check_logs": 1}
    assert meta.get("retained_archived_counts") == {name: len(ids) for name, ids in CLINICAL.items()}
    assert [(h["hold_id"], h["held"], h["by_phase"]) for h in meta["hold_trace"]] == [
        ("hold-1", 1, {hm.HOLDS_PHASE: {"horse_ledger_alerts": 1}}),
        ("hold-2", 1, {hm.HOLDS_PHASE: {"horse_daily_check_logs": 1}})]


def test_with_the_trace_off_the_audit_row_counts_what_was_kept_without_naming_a_hold(client, world, monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    _hold(world, "hold-1", {"collection": "horse_ledger_alerts", "record_id": "al-1"})
    assert client.post(f"/api/horse-moves/{MOVE}/delete-retained", headers=_headers()).status_code == 200
    meta = world.audit_log.find_one({"action": "horse_move.retained_records_deleted", "resource_id": MOVE})["metadata"]
    assert meta["retained_kept_back"] == 1 and meta["kept_back_counts"] == {"horse_ledger_alerts": 1}
    assert "hold_trace" not in meta

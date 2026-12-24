"""The old barn's removal of what it kept about a horse that left (core/horse_moves.delete_retained) leaves what a legal
hold covers (the lead on #1672, 8023155691).

- The active holds are read once, at the start.
- Each collection loses only the rows no hold covers (core.retention.hold_clauses), the medication logs included. A
  held order keeps its logs too.
- Only the correction records of the logs that go are forgotten, and none a hold names
  (retention.correction_record_holds).

The barn sees the removed counts and one total of rows kept back, never a hold. Which hold kept how many goes only in
the audit row, as the retention job reports it. While anything is kept back the removal stays open, so a later run
removes what's no longer held, and nothing twice.

Synthetic rows only. Real app and MongoDB."""
from __future__ import annotations

import asyncio
import os

import motor.motor_asyncio
import pytest
from fastapi import HTTPException

from core import horse_moves as hm
from core.auth import create_token

SOURCE, DEST, HORSE, MOVE = "barn_hmh_old", "barn_hmh_new", "h_hmh", "move_hmh"
MANAGER = {"id": "mgr_hmh", "role": "barn_manager", "barn_id": SOURCE}
ROWS = {"medications": ["med-1", "med-2"], "medication_logs": ["log-1", "log-2", "log-3"],
        "vet_records": ["vet-1", "vet-2"], "farrier_history": ["far-1"], "injuries": ["inj-1"], "wellness": ["well-1"],
        "horse_daily_check_logs": ["dc-1"], "horse_ledger_alerts": ["al-1"], "feed_tasks": ["ft-1"]}
EVERY_ROW = sum(len(ids) for ids in ROWS.values())
RECORDS = {"rec-1": ("log-1", "mgr_hmh"), "rec-2": ("log-2", "nurse_hmh"), "rec-3": ("log-3", "mgr_hmh")}


@pytest.fixture
def world(isolated_app_database):
    """A horse that moved from SOURCE to DEST, a finished move, and everything the old barn kept: two orders (log-1 and
    log-2 belong to med-1, log-3 to med-2), a correction record on each log, and one row of each other kind.
    nurse_hmh wrote vet-1 and corrected log-2."""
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
            if rid == "vet-1":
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
    """What's still there: each collection's ids, and the correction records' ids."""
    out = {name: sorted(r["id"] for r in db[name].find({"barn_id": SOURCE}, {"_id": 0, "id": 1})) for name in ROWS}
    return {name: ids for name, ids in out.items() if ids}, sorted(r["id"] for r in db.correction_records.find())


def test_with_no_hold_everything_goes_as_before(world):
    row = _remove(world)
    assert _left(world) == ({}, [])
    assert row["retained_deleted_counts"] == {**{name: len(ids) for name, ids in ROWS.items()}, "correction_records": 3}
    assert row["retained_kept_back"] == 0 and row["retained_deleted_at"] and row["can_delete_retained"] is False


HOLDS = {
    "the barn": ({"barn_id": SOURCE}, ROWS, sorted(RECORDS)),
    "one log": ({"collection": "medication_logs", "record_id": "log-1"}, {"medication_logs": ["log-1"]}, ["rec-1"]),
    # A held order keeps its logs, and their records with them.
    "one order": ({"collection": "medications", "record_id": "med-2"},
                  {"medications": ["med-2"], "medication_logs": ["log-3"]}, ["rec-3"]),
    # A person: what they wrote, and the correction they made, though the log it corrects goes.
    "a person": ({"user_id": "nurse_hmh"}, {"vet_records": ["vet-1"]}, ["rec-2"]),
}


@pytest.mark.parametrize("kind", sorted(HOLDS))
def test_a_hold_keeps_exactly_its_rows_and_their_correction_records(world, kind):
    scope, rows_left, records_left = HOLDS[kind]
    _hold(world, "hold-1", scope)
    row = _remove(world)
    assert _left(world) == (rows_left, records_left), kind
    kept = sum(len(ids) for ids in rows_left.values())
    assert row["retained_kept_back"] == kept, kind
    removed = {name: len(ids) - len(rows_left.get(name, [])) for name, ids in ROWS.items()}
    assert {k: v for k, v in row["retained_deleted_counts"].items() if k != "correction_records" and v} == \
        {k: v for k, v in removed.items() if v}, kind
    assert row["retained_deleted_counts"].get("correction_records", 0) == len(RECORDS) - len(records_left), kind


def test_a_lifted_hold_keeps_nothing(world):
    _hold(world, "hold-1", {"barn_id": SOURCE})
    world.legal_holds.update_one({"id": "hold-1"}, {"$set": {"status": "lifted"}})
    row = _remove(world)
    assert _left(world) == ({}, []) and row["retained_kept_back"] == 0 and row["retained_deleted_at"]


def test_the_removal_stays_open_and_a_later_run_after_the_hold_lifts_removes_the_rest(world):
    _hold(world, "hold-1", {"collection": "vet_records", "record_id": "vet-2"})
    first = _remove(world)
    assert first["retained_kept_back"] == 1 and not first.get("retained_deleted_at")
    assert first["can_delete_retained"] is True
    assert _left(world) == ({"vet_records": ["vet-2"]}, [])
    again = _remove(world)                                          # still held: nothing more goes, still open
    assert again["retained_kept_back"] == 1 and again["can_delete_retained"] is True
    assert again["retained_deleted_counts"] == first["retained_deleted_counts"]
    world.legal_holds.update_one({"id": "hold-1"}, {"$set": {"status": "lifted"}})
    last = _remove(world)
    assert _left(world) == ({}, [])
    assert last["retained_kept_back"] == 0 and last["retained_deleted_at"] and last["can_delete_retained"] is False
    # Each row counted once, across the three runs.
    every = {**{name: len(ids) for name, ids in ROWS.items()}, "correction_records": 3}
    assert last["retained_deleted_counts"] == every
    with pytest.raises(HTTPException) as done:
        _remove(world)
    assert done.value.status_code == 403                             # finished: there's nothing left to ask for


def test_the_bound_counts_the_rows_that_would_go(world, monkeypatch):
    """The editor's bound on the logs (te.REMOVAL_LIMIT) counts the unheld rows the removal takes, not the held ones."""
    from core import transition_editor_commands as te
    monkeypatch.setattr(te, "REMOVAL_LIMIT", 2)
    _hold(world, "hold-1", {"collection": "medication_logs", "record_id": "log-1"})

    async def as_editor(m):
        token = te.CURRENT.set("req-hmh-1")
        try:
            return await hm.delete_retained(m, MANAGER, MOVE)
        except HTTPException as refused:
            return {"refused": refused.status_code}
        finally:
            te.CURRENT.reset(token)
    row = _run(world, as_editor)                                    # med-1's two logs, one held: one goes with log-3
    assert "refused" not in row, row
    assert row["retained_deleted_counts"]["medication_logs"] == 2 and row["retained_kept_back"] == 1
    assert _left(world)[0] == {"medication_logs": ["log-1"]}


def test_the_bound_still_refuses_more_unheld_logs_than_it_allows(world, monkeypatch):
    from core import transition_editor_commands as te
    monkeypatch.setattr(te, "REMOVAL_LIMIT", 2)
    _hold(world, "hold-1", {"collection": "vet_records", "record_id": "vet-2"})   # holds no log

    async def as_editor(m):
        token = te.CURRENT.set("req-hmh-2")
        try:
            return await hm.delete_retained(m, MANAGER, MOVE)
        finally:
            te.CURRENT.reset(token)
    with pytest.raises(HTTPException) as refused:
        _run(world, as_editor)
    assert refused.value.status_code == 409
    assert world.medication_logs.count_documents({"barn_id": SOURCE}) == 3
    assert world.correction_records.count_documents({}) == 3          # refused before any record goes


def _headers():
    return {"Authorization": f"Bearer {create_token('mgr_hmh', 'barn_manager', SOURCE)}",
            "Content-Type": "application/json"}


def test_the_barn_sees_only_a_total_and_the_audit_row_names_the_hold(client, world, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "retention_hold_trace")
    _hold(world, "hold-1", {"collection": "vet_records", "record_id": "vet-2"})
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
    assert meta["retained_kept_back"] == 2 and meta["kept_back_counts"] == {"vet_records": 2}
    assert [(h["hold_id"], h["held"], h["by_phase"]) for h in meta["hold_trace"]] == [
        ("hold-1", 1, {hm.HOLDS_PHASE: {"vet_records": 1}}), ("hold-2", 1, {hm.HOLDS_PHASE: {"vet_records": 1}})]


def test_with_the_trace_off_the_audit_row_counts_what_was_kept_without_naming_a_hold(client, world, monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    _hold(world, "hold-1", {"collection": "vet_records", "record_id": "vet-2"})
    assert client.post(f"/api/horse-moves/{MOVE}/delete-retained", headers=_headers()).status_code == 200
    meta = world.audit_log.find_one({"action": "horse_move.retained_records_deleted", "resource_id": MOVE})["metadata"]
    assert meta["retained_kept_back"] == 1 and meta["kept_back_counts"] == {"vet_records": 1}
    assert "hold_trace" not in meta

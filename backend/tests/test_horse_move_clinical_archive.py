"""The old barn's removal of what it kept about a horse that left archives the clinical side for at least seven years
(the product answer of 24 Dec 2026, 09:38Z; the lead on #1672, 8028475205, 8028527981, 8029691823 and 8033271976).

- The clinical side is archived, not deleted: vet and farrier records, injuries, wellness checks, medication orders,
  their medication logs, and the logs' correction records. The archived rows are hidden from the old barn at once.
- The seven-year clock runs from the removal. The 30-day pass never takes an archived row, and a hold keeps one longer.
- Daily checks, ledger alerts and feed tasks are removed as before, honouring holds (#2238).
- A vet or farrier visit shared with another horse is kept for that horse while it's still at the barn, or while this
  barn hasn't yet removed what it kept of it. It's archived when that horse's removal runs.

Synthetic rows only. Real app and MongoDB."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import motor.motor_asyncio
import pytest

from core import horse_moves as hm
from core import retained_archive as ra
from core import retention
from core.auth import create_token

SOURCE, DEST, ELSEWHERE = "barn_hca_old", "barn_hca_new", "barn_hca_other"
HORSE, STAYS, GONE = "h_hca", "h_hca_stays", "h_hca_gone"
MOVE, GONE_MOVE = "move_hca", "move_hca_gone"
MANAGER = {"id": "mgr_hca", "role": "barn_manager", "barn_id": SOURCE}
CLINICAL = {"medications": ["med-1", "med-2"], "medication_logs": ["log-1", "log-2", "log-3"],
            "vet_records": ["vet-1"], "farrier_history": ["far-1", "far-2"], "injuries": ["inj-1"],
            "wellness": ["well-1"]}
# A farrier row the barn had archived itself before the horse left (archived_at): the 30-day pass's kind of row.
BARN_ARCHIVED = "far-2"
REMOVED = {"horse_daily_check_logs": ["dc-1"], "horse_ledger_alerts": ["al-1"], "feed_tasks": ["ft-1"]}
RECORDS = {"rec-1": "log-1", "rec-2": "log-2", "rec-3": "log-3"}
# A visit shared with a horse still at the barn, and one shared with a horse that has also left.
SHARED = {"vet_records": "vet-with-stays", "farrier_history": "far-with-gone"}


def _users(db):
    for uid, role in (("mgr_hca", "barn_manager"), ("own_hca", "horse_owner")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role,
                             "barn_id": SOURCE, "email_verified": True, "account_status": "active",
                             "role_status": "active", "minor_status": "adult"})


@pytest.fixture
def world(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_many([{"id": b, "name": b, "status": "active"} for b in (SOURCE, DEST, ELSEWHERE)])
    _users(db)
    db.horses.insert_many([{"id": HORSE, "barn_id": DEST, "name": "Comet"},
                           {"id": STAYS, "barn_id": SOURCE, "name": "Pip", "owner_user_id": "own_hca"},
                           {"id": GONE, "barn_id": ELSEWHERE, "name": "Dot"}])
    for mid, horse, dest in ((MOVE, HORSE, DEST), (GONE_MOVE, GONE, ELSEWHERE)):
        db[hm.COLLECTION].insert_one({"id": mid, "kind": hm.KIND_FACILITY, "status": "completed", "horse_id": horse,
                                      "source_barn_id": SOURCE, "destination_barn_id": dest,
                                      "initiated_by_user_id": "mgr_hca", "owner_user_ids": [],
                                      "created_at": "2026-12-20"})
    for name, ids in {**CLINICAL, **REMOVED}.items():
        for rid in ids:
            row = {"id": rid, "barn_id": SOURCE, "horse_id": HORSE, "date": "2026-12-01"}
            if name == "medication_logs":
                row["medication_id"] = "med-2" if rid == "log-3" else "med-1"
            db[name].insert_one(row)
    db.farrier_history.update_one({"id": BARN_ARCHIVED}, {"$set": {"archived_at": "2026-12-05T00:00:00+00:00"}})
    db.vet_records.insert_one({"id": SHARED["vet_records"], "barn_id": SOURCE, "horse_id": HORSE,
                               "horse_ids": [HORSE, STAYS], "date": "2026-12-02", "type": "checkup"})
    db.farrier_history.insert_one({"id": SHARED["farrier_history"], "barn_id": SOURCE, "horse_id": GONE,
                                   "horse_ids": [GONE, HORSE], "date": "2026-12-03"})
    for rid, log in RECORDS.items():
        db.correction_records.insert_one({"id": rid, "target": {"resource_type": "medication_log", "id": log,
                                                                "barn_id": SOURCE}, "operator": {"user_id": "mgr_hca"}})
    return db


def _run(db, work):
    async def go():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await work(client[db.name])
        finally:
            client.close()
    return asyncio.run(go())


def _remove(db, move=MOVE):
    return _run(db, lambda m: hm.delete_retained(m, MANAGER, move))


def _archived(db, name, rid):
    row = db[name].find_one({"id": rid})
    return bool(row) and isinstance(row.get(ra.ARCHIVED_AT), str)


def test_the_clinical_side_is_archived_and_the_rest_removed(world):
    row = _remove(world)
    for name, ids in CLINICAL.items():
        for rid in ids:
            stored = world[name].find_one({"id": rid})
            assert stored and isinstance(stored.get(ra.ARCHIVED_AT), str), (name, rid)
            assert stored.get(ra.ARCHIVED_BY_MOVE) == MOVE, (name, rid)
    for name, ids in REMOVED.items():
        assert world[name].count_documents({"id": {"$in": ids}}) == 0, name
    assert sorted(r["id"] for r in world.correction_records.find()) == sorted(RECORDS)   # kept with their logs
    assert row["retained_archived_counts"] == {name: len(ids) for name, ids in CLINICAL.items()}
    assert {k: v for k, v in row["retained_deleted_counts"].items() if v} == {name: 1 for name in REMOVED}
    assert row["retained_kept_for_other_horse"] == {"vet_records": 1, "farrier_history": 1}
    assert row["retained_kept_back"] == 0 and row["retained_deleted_at"] and row["can_delete_retained"] is False


def test_after_a_failed_save_a_retry_still_counts_what_the_first_run_archived(world, monkeypatch):
    """The rows are stamped before the move row is saved. If that save fails, the retry finds them archived already;
    the counts are of this move's stamp, so they still hold every row (the lead on #2298, 8115658672)."""
    real, calls = hm._save, []

    async def save_fails_once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("the move row's save was lost")
        return await real(*args, **kwargs)

    monkeypatch.setattr(hm, "_save", save_fails_once)
    with pytest.raises(RuntimeError):
        _remove(world)
    assert all(_archived(world, name, rid) for name, ids in CLINICAL.items() for rid in ids)   # the first run stamped
    row = _remove(world)
    assert row["retained_archived_counts"] == {name: len(ids) for name, ids in CLINICAL.items()}


def test_a_correction_written_after_its_row_was_archived_is_refused(world):
    """A correction is written against the version read. A row archived since then is refused as changed, and is left
    as the archive keeps it (the lead on #2298, 8115658672)."""
    from fastapi import HTTPException
    from core import clinical_corrections as cc
    _remove(world)
    row = world.vet_records.find_one({"id": "vet-1"}, {"_id": 0})

    async def correct(db):
        try:
            await cc._write(db, "vet_records", row, {"notes": "corrected"}, {"id": "entry-1"}, 0, "2026-12-27")
        except HTTPException as refused:
            return refused.status_code
        return "written"
    assert _run(world, correct) == 409
    stored = world.vet_records.find_one({"id": "vet-1"})
    assert stored.get("notes") is None and not stored.get("corrections") and _archived(world, "vet_records", "vet-1")


def test_a_held_clinical_row_is_archived_too(world):
    """A hold keeps the record, not the barn's view of it (the lead, 8033271976)."""
    world.legal_holds.insert_one({"id": "hold-v", "status": "active", "scope": {"collection": "vet_records",
                                  "record_id": "vet-1"}, "placed_at": "2026-12-01T00:00:00+00:00"})
    row = _remove(world)
    assert _archived(world, "vet_records", "vet-1")
    assert row["retained_kept_back"] == 0 and row["retained_deleted_at"]


def _headers(uid="mgr_hca", role="barn_manager"):
    return {"Authorization": f"Bearer {create_token(uid, role, SOURCE)}", "Content-Type": "application/json"}


READS = {"vet_records": "/api/vet-records", "farrier_history": "/api/farrier-history", "injuries": "/api/injuries",
         "wellness": "/api/wellness", "medications": "/api/medications"}


def test_the_old_barn_reads_no_archived_row(client, world):
    _remove(world)
    for name, path in READS.items():
        resp = client.get(path, headers=_headers())
        assert resp.status_code == 200, (path, resp.text)
        seen = {r.get("id") for r in resp.json()}
        assert not seen & set(CLINICAL[name]), (path, seen)
    logs = client.get("/api/medication-logs", headers=_headers())
    assert logs.status_code == 200 and not {r.get("id") for r in logs.json()} & set(CLINICAL["medication_logs"])
    # The rows are still there: the reads leave them out (core/helpers.list_collection and each direct read).
    assert all(world[name].count_documents({"id": {"$in": ids}}) == len(ids) for name, ids in CLINICAL.items())


def test_an_archived_log_can_t_be_changed_or_voided(client, world):
    _remove(world)
    assert client.patch("/api/medication-logs/log-1", headers=_headers(),
                        json={"notes": "late", "reason": "typo"}).status_code == 404
    voided = client.post("/api/medication-logs/log-1/void", headers=_headers(), json={"reason": "typo"})
    assert voided.status_code == 404
    assert world.medication_logs.find_one({"id": "log-1"}).get("notes") is None


def test_a_dose_reusing_an_archived_log_s_submission_id_is_refused_and_writes_nothing(client, world):
    """A submission id is the barn's, and an archived log still holds its own. The upsert finds that log and inserts
    nothing, and the archived log isn't read back. So the dose is refused as one whose id is in use, the existing 409,
    and nothing is written (the lead on #2298, 8116391425). Its own author is refused the same way and shown nothing of
    it (8116431449): read back, the archived log would answer them."""
    world.medication_logs.update_one({"id": "log-1"}, {"$set": {"completed_by": "mgr_hca"}})
    _remove(world)
    world.medications.insert_one({"id": "med-stays", "barn_id": SOURCE, "horse_id": STAYS, "name": "Bute",
                                  "dose": "1g", "status": "active"})
    world.medication_logs.update_one({"id": "log-1"}, {"$set": {"client_log_id": "cl-archived"}})
    body = {"medication_id": "med-stays", "scheduled_time": "2026-12-27T08:00:00+00:00", "status": "given",
            "client_log_id": "cl-archived"}
    try:
        refused = client.post("/api/medication-logs", json=body, headers=_headers())
    except Exception as raised:   # the client re-raises a server error: it fails on this test's assert instead
        refused = raised
    assert getattr(refused, "status_code", None) == 409, repr(refused)
    assert refused.json()["detail"]["code"] == "client_write_id_in_use"
    assert "log-1" not in refused.text
    assert world.medication_logs.count_documents({"client_log_id": "cl-archived"}) == 1
    assert world.medication_logs.count_documents({"medication_id": "med-stays"}) == 0
    assert _archived(world, "medication_logs", "log-1")


def test_a_visit_shared_with_a_horse_still_here_stays_and_that_horse_still_reads_it(client, world):
    _remove(world)
    stored = world.vet_records.find_one({"id": SHARED["vet_records"]})
    assert ra.ARCHIVED_AT not in stored and stored["horse_ids"] == [HORSE, STAYS]   # not rewritten
    staff = {r["id"] for r in client.get("/api/vet-records", params={"horse_id": STAYS}, headers=_headers()).json()}
    owner = client.get("/api/vet-records", params={"horse_id": STAYS}, headers=_headers("own_hca", "horse_owner"))
    assert SHARED["vet_records"] in staff
    assert owner.status_code == 200 and SHARED["vet_records"] in {r["id"] for r in owner.json()}


def test_a_visit_shared_with_a_horse_that_left_waits_for_that_horse_s_removal(world):
    _remove(world)
    assert not _archived(world, "farrier_history", SHARED["farrier_history"])
    row = _remove(world, GONE_MOVE)                                # this barn now removes what it kept of Dot
    assert _archived(world, "farrier_history", SHARED["farrier_history"])
    assert row["retained_archived_counts"].get("farrier_history") == 1
    assert row["retained_kept_for_other_horse"] == {}


# --- the clock (CLINICAL_RECORD_RETENTION_DAYS from the removal) -----------------------------------------------------

def _job(db, days, *, apply=True):
    when = datetime.now(timezone.utc) + timedelta(days=days)
    return _run(db, lambda m: retention.run_retention_job(m, apply=apply, now=when, trigger="test"))


@pytest.mark.parametrize("name", sorted(CLINICAL))
def test_no_30_day_pass_takes_a_row_this_removal_archived(world, name):
    """The run that would lose data (the lead, 8028527981): apply on, past the 30-day point. far-2 was archived by the
    barn itself before the horse left, so the 30-day pass would take it but for the archive."""
    _remove(world)
    _job(world, 31)
    if name == "farrier_history":
        assert world.farrier_history.find_one({"id": BARN_ARCHIVED})
    assert world[name].count_documents({"id": {"$in": CLINICAL[name]}}) == len(CLINICAL[name]), name
    if name == "medication_logs":
        assert world.correction_records.count_documents({}) == len(RECORDS)


def test_a_farrier_record_is_there_on_day_31_gone_after_seven_years_and_kept_longer_while_held(world):
    _remove(world)
    _job(world, 31)
    assert world.farrier_history.find_one({"id": "far-1"})
    _job(world, retention.CLINICAL_RECORD_RETENTION_DAYS + 3)
    assert world.farrier_history.find_one({"id": "far-1"}) is None
    assert world.medication_logs.count_documents({"id": {"$in": CLINICAL["medication_logs"]}}) == 0
    assert world.correction_records.count_documents({}) == 0            # a log's records go with it


def test_a_hold_keeps_an_archived_record_past_seven_years(world):
    _remove(world)
    world.legal_holds.insert_one({"id": "hold-f", "status": "active", "scope": {"collection": "farrier_history",
                                  "record_id": "far-1"}, "placed_at": "2026-12-01T00:00:00+00:00"})
    _job(world, retention.CLINICAL_RECORD_RETENTION_DAYS + 3)
    assert world.farrier_history.find_one({"id": "far-1"})
    assert world.vet_records.find_one({"id": "vet-1"}) is None          # an unheld one goes


def test_an_archived_vet_record_can_t_be_corrected_or_marked(client, world, monkeypatch):
    from core import hlc_features
    monkeypatch.setenv("HLC_FEATURES", hlc_features.CLINICAL_CORRECTIONS)
    _remove(world)
    marking = {"state": "entered_in_error", "reason": "entered twice by mistake"}
    marked = client.post("/api/vet-records/vet-1/marking", headers=_headers(), json=marking)
    assert (marked.status_code, marked.json().get("detail")) == (404, "Record not found"), marked.text
    corrected = client.post("/api/vet-records/vet-1/correction", headers=_headers(),
                            json={"changes": {"notes": "typo"}, "reason": "typed wrong"})
    assert (corrected.status_code, corrected.json().get("detail")) == (404, "Record not found"), corrected.text
    # The visit kept for the horse still here is in sight, so it's found, whatever the answer to the change.
    kept = client.post(f"/api/vet-records/{SHARED['vet_records']}/marking", headers=_headers(), json=marking)
    assert kept.json().get("detail") != "Record not found", kept.text


def test_an_archived_row_never_travels_and_a_horse_back_here_gets_its_history_in_sight(world):
    _remove(world)
    world.vet_records.insert_one({"id": "vet-1-copy", "barn_id": DEST, "horse_id": HORSE, "carried_origin_id": "vet-1",
                                  "date": "2026-12-01", "type": "checkup"})
    # The horse comes back. The archived original doesn't count as the barn already holding it, so the copy comes back.
    _run(world, lambda m: hm.carry_health_history(m, HORSE, DEST, SOURCE, now="2026-12-25T00:00:00+00:00",
                                                  stamp={"move_id": "move-back"}))
    in_sight = [r for r in world.vet_records.find({"barn_id": SOURCE, "horse_id": HORSE})
                if not r.get(ra.ARCHIVED_AT) and r["id"] != SHARED["vet_records"]]   # less the visit kept for Pip
    assert [r.get("carried_origin_id") for r in in_sight] == ["vet-1"]
    # It leaves again: nothing archived travels with it. What's in sight does (the visit kept for Dot, the copy back).
    world.horses.update_one({"id": HORSE}, {"$set": {"barn_id": SOURCE}})
    _run(world, lambda m: hm.carry_health_history(m, HORSE, SOURCE, ELSEWHERE, now="2026-12-26T00:00:00+00:00",
                                                  stamp={"move_id": "move-again"}))
    for name in ("farrier_history", "injuries", "wellness", "medications"):
        travelled = {r.get("carried_origin_id") for r in world[name].find({"barn_id": ELSEWHERE, "horse_id": HORSE})}
        assert not travelled & set(CLINICAL[name]), (name, travelled)
    assert SHARED["farrier_history"] in {r.get("carried_origin_id") for r in world.farrier_history.find(
        {"barn_id": ELSEWHERE, "horse_id": HORSE})}


def _old_move(db, mid, horse, *, removed):
    db[hm.COLLECTION].insert_one({"id": mid, "kind": hm.KIND_FACILITY, "status": "completed", "horse_id": horse,
                                  "source_barn_id": SOURCE, "destination_barn_id": ELSEWHERE,
                                  "initiated_by_user_id": "mgr_hca", "owner_user_ids": [], "created_at": "2026-01-10",
                                  **({"retained_deleted_at": "2026-02-01T00:00:00+00:00"} if removed else {})})


def test_a_horse_back_here_after_its_own_removal_still_needs_the_visit(world):
    _old_move(world, "move_hca_stays_old", STAYS, removed=True)   # Pip left once, was removed, and came back
    row = _remove(world)
    assert not _archived(world, "vet_records", SHARED["vet_records"])
    assert row["retained_kept_for_other_horse"]["vet_records"] == 1


def test_a_horse_that_left_twice_needs_the_visit_until_both_stays_are_removed(world):
    _old_move(world, "move_hca_gone_old", GONE, removed=True)     # Dot's first stay was removed, its second wasn't
    _remove(world)
    assert not _archived(world, "farrier_history", SHARED["farrier_history"])


def test_a_removal_held_open_has_run_for_a_shared_visit(world):
    """Comet's removal is held open by a hold on its alert (#2238); Dot's removal then archives the visit."""
    world.legal_holds.insert_one({"id": "hold-a", "status": "active", "scope": {"collection": "horse_ledger_alerts",
                                  "record_id": "al-1"}, "placed_at": "2026-12-01T00:00:00+00:00"})
    assert _remove(world)["retained_kept_back"] == 1
    _remove(world, GONE_MOVE)
    assert _archived(world, "farrier_history", SHARED["farrier_history"])


def test_a_visit_naming_something_that_isn_t_a_horse_id_stays(world):
    world.vet_records.insert_one({"id": "vet-odd", "barn_id": SOURCE, "horse_id": HORSE, "horse_ids": [HORSE, 7],
                                  "date": "2026-12-04", "type": "checkup"})
    row = _remove(world)
    assert not _archived(world, "vet_records", "vet-odd")
    assert row["retained_kept_for_other_horse"]["vet_records"] == 2


def test_the_farrier_history_module_leaves_out_an_archived_row(client, world):
    _remove(world)
    resp = client.get("/api/feature-modules/farrier-history", headers=_headers())
    assert resp.status_code == 200, resp.text
    body = resp.json()
    seen = {r.get("id") for r in (body.get("records") if isinstance(body, dict) else body) or []}
    assert SHARED["farrier_history"] in seen                         # the module reads the barn's rows
    assert "far-1" not in seen

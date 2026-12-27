"""FD-2026-10-05-49: a horse moves to a new facility or a new trainer, and the
owner stays the owner. What travels, what the old barn keeps, and where the
owner's account ends up."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("MONGO_URL", "mongodb" + "://127.0.0.1:27017/?serverSelectionTimeoutMS=3000")
os.environ.setdefault("DB_NAME", "test_database")
BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from test_owner_sees_everything import _RichColl, _RichDB, _matches  # noqa: E402
from core import horse_moves as hm  # noqa: E402
from routes import horse_moves as routes_hm  # noqa: E402


def _u(uid, role, barn, **extra):
    return {"id": uid, "role": role, "barn_id": barn, "email": f"{uid}@x.test", "full_name": uid.title(), **extra}


OLIVE = _u("olive", "horse_owner", "barn-a")
OTTO = _u("otto", "horse_owner", "barn-a")
MGR_A, TR_A1, TR_A2, GROOM_A = _u("mgr-a", "barn_manager", "barn-a"), _u("tr-a1", "trainer", "barn-a"), _u("tr-a2", "trainer", "barn-a"), _u("groom-a", "groom", "barn-a")
MGR_B, TR_B = _u("mgr-b", "barn_manager", "barn-b"), _u("tr-b", "trainer", "barn-b")
MGR_C = _u("mgr-c", "barn_manager", "barn-c")
MIRRORED: list = []


def _db() -> _RichDB:
    db = _RichDB()
    db.users.rows += [dict(u) for u in (OLIVE, OTTO, MGR_A, TR_A1, TR_A2, GROOM_A, MGR_B, TR_B, MGR_C)]
    db.barns.rows += [{"id": "barn-a", "name": "Alder Farm", "status": "active"}, {"id": "barn-b", "name": "Birch Stables", "status": "active"},
                      {"id": "barn-c", "name": "Cedar Yard", "status": "active"}]
    db.horses.rows.append({"id": "h-1", "barn_id": "barn-a", "name": "Bella", "breed": "TB", "owner_id": "olive", "primary_owner_id": "olive",
                           "stall": "A-4", "turnout_group": "mares", "trainer_id": "tr-a1", "trainer_name": "Tr-A1", "feed_plan": "2 flakes"})
    db.horse_passports.rows.append({"id": "pp-1", "barn_id": "barn-a", "horse_id": "h-1", "passport_number": "P-1"})
    db.horse_care_profiles.rows.append({"horse_id": "h-1", "feeding": {"hay": "timothy"}})
    db.medications.rows.append({"id": "med-1", "barn_id": "barn-a", "horse_id": "h-1", "name": "bute", "dosage": "1 g", "frequency": "daily",
                                "notes": "with feed", "created_by": "groom-a", "created_at": "2026-09-01T00:00:00+00:00"})
    db.medication_logs.rows.append({"id": "log-1", "barn_id": "barn-a", "medication_id": "med-1", "status": "given", "completed_by": "groom-a"})
    db.vet_records.rows.append({"id": "vet-1", "barn_id": "barn-a", "horse_id": "h-1", "type": "exam", "title": "Lameness", "date": "2026-09-10",
                                "vet_name": "Dr V", "notes": "RF", "cost": 400, "document_url": "https://x/doc.pdf"})
    db.horse_daily_check_logs.rows.append({"id": "dc-1", "barn_id": "barn-a", "horse_id": "h-1", "notes": "staff note"})
    db.training.rows.append({"id": "t-1", "barn_id": "barn-a", "horse_id": "h-1", "trainer_id": "tr-a1", "notes": "internal"})
    return db


def _client(db, user) -> TestClient:
    async def get_current_user():
        return dict(next(u for u in db.users.rows if u["id"] == user["id"]))
    app = FastAPI()
    app.include_router(routes_hm.build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    async def record(**kwargs):
        return None

    async def mirror(_db, *, users=None, generated_at=None):
        MIRRORED.extend(dict(u) for u in users or [])
        return {}

    async def update_many(self, query, update, upsert=False):
        n = 0
        for row in self.rows:
            if _matches(row, query or {}):
                row.update((update or {}).get("$set", {}))
                n += 1
        return type("R", (), {"modified_count": n, "matched_count": n})()   # the clinical archive reads it (#2298)

    async def delete_many(self, query):
        keep = [r for r in self.rows if not _matches(r, query or {})]
        gone = len(self.rows) - len(keep)
        self.rows[:] = keep
        return type("R", (), {"deleted_count": gone})()
    MIRRORED.clear()
    monkeypatch.setattr(_RichColl, "update_many", update_many, raising=False)
    monkeypatch.setattr(_RichColl, "delete_many", delete_many, raising=False)
    monkeypatch.setattr(hm, "backfill_account_memberships_from_users", mirror)
    monkeypatch.setattr("core.audit.record", record)


def _horse(db):
    return next(h for h in db.horses.rows if h["id"] == "h-1")


def _user(db, uid):
    return next(u for u in db.users.rows if u["id"] == uid)


FACILITY = {"horse_id": "h-1", "destination_barn_id": "barn-b"}


def test_who_may_start_a_facility_move_and_who_must_agree():
    for stranger in (OTTO, GROOM_A, MGR_B, TR_B):
        assert _client(_db(), stranger).post("/api/horse-moves/facility", json=FACILITY).status_code == 404, stranger["id"]
    # the owner starts it: only the receiving barn is left to agree
    assert _client(_db(), OLIVE).post("/api/horse-moves/facility", json=FACILITY).json()["status"] == "awaiting_destination"
    # the barn's management or a trainer starts it: the owner agrees first
    for staff in (MGR_A, TR_A1):
        db = _db()
        started = _client(db, staff).post("/api/horse-moves/facility", json=FACILITY).json()
        assert started["status"] == "awaiting_owner" and started["can_answer"] is False
        mid = started["id"]
        assert _client(db, MGR_B).post(f"/api/horse-moves/{mid}/approve").status_code == 403  # not yet theirs to answer
        assert _client(db, OTTO).post(f"/api/horse-moves/{mid}/approve").status_code == 404
        assert _client(db, OLIVE).post(f"/api/horse-moves/{mid}/approve").json()["status"] == "awaiting_destination"
        assert _horse(db)["barn_id"] == "barn-a"
    db = _db()
    c = _client(db, OLIVE)
    assert c.post("/api/horse-moves/facility", json={**FACILITY, "destination_barn_id": "barn-a"}).status_code == 422
    assert c.post("/api/horse-moves/facility", json={**FACILITY, "destination_barn_id": "nope"}).status_code == 404
    assert c.post("/api/horse-moves/facility", json=FACILITY).status_code == 201
    assert c.post("/api/horse-moves/facility", json={**FACILITY, "destination_barn_id": "barn-c"}).status_code == 409


def test_the_passport_and_a_cleaned_care_history_follow_the_horse_and_the_old_barn_keeps_its_own():
    db = _db()
    mid = _client(db, OLIVE).post("/api/horse-moves/facility", json=FACILITY).json()["id"]
    assert _client(db, MGR_C).post(f"/api/horse-moves/{mid}/approve").status_code == 404
    assert _client(db, MGR_A).post(f"/api/horse-moves/{mid}/approve").status_code == 403
    done = _client(db, MGR_B).post(f"/api/horse-moves/{mid}/approve").json()
    assert done["status"] == "completed" and done["carried_counts"]["medications"] == 1 and done["carried_counts"]["vet_records"] == 1

    horse = _horse(db)
    assert horse["barn_id"] == "barn-b" and horse["moved_from_barn_id"] == "barn-a"
    assert horse["stall"] is None and horse["turnout_group"] is None and horse["trainer_id"] is None  # barn details cleared
    assert horse["owner_id"] == "olive" and horse["feed_plan"] == "2 flakes" and horse["breed"] == "TB"   # the horse's own stay
    assert db.horse_passports.rows[0]["barn_id"] == "barn-b"
    assert db.horse_care_profiles.rows[0]["feeding"] == {"hay": "timothy"}

    new_med = next(m for m in db.medications.rows if m["barn_id"] == "barn-b")
    assert (new_med["name"], new_med["dosage"], new_med["notes"]) == ("bute", "1 g", "with feed")
    assert "created_by" not in new_med and new_med["id"] != "med-1" and new_med["carried_from_move_id"] == mid
    new_vet = next(v for v in db.vet_records.rows if v["barn_id"] == "barn-b")
    assert new_vet["title"] == "Lameness" and "cost" not in new_vet and "document_url" not in new_vet

    # the old barn still holds everything it wrote; working notes never travelled
    assert next(m for m in db.medications.rows if m["id"] == "med-1")["barn_id"] == "barn-a"
    assert db.vet_records.rows[0]["cost"] == 400
    for name in ("medication_logs", "horse_daily_check_logs", "training"):
        assert [r["barn_id"] for r in db[name].rows] == ["barn-a"], name


def test_a_move_leaves_the_old_barns_care_ledger_had_notes_behind():
    # C72 (lead, 3 Nov 2026): a note says what this barn's ledger held before the horse record held the field; a move
    # clears those fields on arrival, so the notes stay behind too (and a move back never brings them back).
    db = _db()
    db.horse_care_profiles.rows[0]["turnout"] = {"buddies": "Juno", "ledger_had": {"turnout_group": "geldings", "_barn_id": "barn-a"}}
    db.horse_care_profiles.rows[0]["stall_bedding"] = {"bedding_type": "straw", "ledger_had": {"stall_number": "A1", "_barn_id": "barn-a"}}
    mid = _client(db, OLIVE).post("/api/horse-moves/facility", json=FACILITY).json()["id"]
    assert _client(db, MGR_B).post(f"/api/horse-moves/{mid}/approve").json()["status"] == "completed"
    profile = db.horse_care_profiles.rows[0]
    assert profile["turnout"] == {"buddies": "Juno"} and profile["stall_bedding"] == {"bedding_type": "straw"}


def test_the_owners_account_follows_the_horse_unless_another_horse_stays():
    db = _db()
    mid = _client(db, OLIVE).post("/api/horse-moves/facility", json=FACILITY).json()["id"]
    done = _client(db, MGR_B).post(f"/api/horse-moves/{mid}/approve").json()
    assert done["owner_account_outcome"] == "moved_with_horse"
    assert _user(db, "olive")["barn_id"] == "barn-b" and _user(db, "olive")["previous_workspace_id"] == "barn-a"
    assert [m["id"] for m in MIRRORED] == ["olive"]

    db = _db()
    db.horses.rows.append({"id": "h-2", "barn_id": "barn-a", "name": "Duke", "owner_id": "olive", "primary_owner_id": "olive"})
    mid = _client(db, OLIVE).post("/api/horse-moves/facility", json=FACILITY).json()["id"]
    done = _client(db, MGR_B).post(f"/api/horse-moves/{mid}/approve").json()
    assert done["owner_account_outcome"] == "stays_other_horses" and done["owner_other_horses_at_source"] is True
    assert _user(db, "olive")["barn_id"] == "barn-a" and _horse(db)["barn_id"] == "barn-b"
    # FD-2026-10-05-50: the account stays home and gains a membership at the new barn
    extra = [m for m in db.account_memberships.rows if m["user_id"] == "olive"]
    assert [(m["barn_id"], m["role"], m["membership_status"], m["is_primary"]) for m in extra] == [("barn-b", "horse_owner", "active", False)]


def test_a_receiving_trainer_takes_the_horse_into_their_program_and_decline_changes_nothing():
    db = _db()
    mid = _client(db, OLIVE).post("/api/horse-moves/facility", json=FACILITY).json()["id"]
    assert _client(db, TR_B).post(f"/api/horse-moves/{mid}/approve").json()["status"] == "completed"
    assert _horse(db)["trainer_id"] == "tr-b"

    db = _db()
    mid = _client(db, OLIVE).post("/api/horse-moves/facility", json=FACILITY).json()["id"]
    declined = _client(db, MGR_B).post(f"/api/horse-moves/{mid}/decline", json={"reason": "No stalls"}).json()
    assert declined["status"] == "declined" and declined["decline_reason"] == "No stalls"
    assert _horse(db)["barn_id"] == "barn-a" and len(db.medications.rows) == 1
    assert _client(db, OLIVE).post("/api/horse-moves/facility", json=FACILITY).status_code == 201  # may ask again


def _archived(row):
    from core import retained_archive as ra
    return isinstance(row.get(ra.ARCHIVED_AT), str)


def test_the_old_barn_removes_what_it_kept_only_when_its_management_chooses_to():
    """The clinical side is archived, not deleted (the clinical archive, #2298; the lead on #1672, 8028475205): out of
    the old barn's sight at once, kept at least seven years. The daily checks are deleted."""
    db = _db()
    mid = _client(db, OLIVE).post("/api/horse-moves/facility", json=FACILITY).json()["id"]
    _client(db, MGR_B).post(f"/api/horse-moves/{mid}/approve")
    for other in (MGR_B, OLIVE, TR_A1, GROOM_A):
        assert _client(db, other).post(f"/api/horse-moves/{mid}/delete-retained").status_code in (403, 404), other["id"]
    assert len([m for m in db.medications.rows if m["barn_id"] == "barn-a" and not _archived(m)]) == 1
    gone = _client(db, MGR_A).post(f"/api/horse-moves/{mid}/delete-retained").json()
    archived = gone["retained_archived_counts"]
    assert archived["medications"] == 1 and archived["medication_logs"] == 1
    assert gone["can_delete_retained"] is False
    for name in ("medications", "vet_records", "medication_logs"):
        rows = [r for r in db[name].rows if r.get("barn_id") == "barn-a"]
        assert rows and all(_archived(r) for r in rows), name
    assert not [r for r in db.horse_daily_check_logs.rows if r.get("barn_id") == "barn-a"]
    assert [r["id"] for r in db.training.rows] == ["t-1"]  # a trainer's session records are not the barn's to delete
    copies = [m for m in db.medications.rows if m["barn_id"] == "barn-b"]
    assert len(copies) == 1 and not _archived(copies[0])   # the new barn's copy is untouched
    assert _client(db, MGR_A).post(f"/api/horse-moves/{mid}/delete-retained").status_code == 403


def test_removing_what_the_old_barn_kept_keeps_the_correction_records_of_its_medication_logs():
    """FF-43-R004 PR 3a: a correction record goes when the record it corrects goes. The old barn's medication logs are
    archived now, not deleted, so their records stay with them, and the retention job takes both at seven years
    (core/retention CLINICAL_RECORD_COLLECTIONS). A log saved without an id is archived too."""
    from core import corrections
    db = _db()
    db.medication_logs.rows.append({"id": "log-b", "barn_id": "barn-b", "medication_id": "med-9", "status": "given"})
    db.medication_logs.rows.append({"barn_id": "barn-a", "medication_id": "med-1", "status": "given"})
    db[corrections.COLLECTION].rows.extend([
        {"id": "cr-1", "kind": "dose", "target": {"resource_type": "medication_log", "id": "log-1", "barn_id": "barn-a"}},
        {"id": "cr-2", "kind": "dose", "target": {"resource_type": "medication_log", "id": "log-b", "barn_id": "barn-b"}},
        {"id": "cr-3", "kind": "dose",
         "target": {"resource_type": "medication_administration_log", "id": "log-1", "barn_id": "barn-a"}}])
    mid = _client(db, OLIVE).post("/api/horse-moves/facility", json=FACILITY).json()["id"]
    _client(db, MGR_B).post(f"/api/horse-moves/{mid}/approve")
    gone = _client(db, MGR_A).post(f"/api/horse-moves/{mid}/delete-retained").json()
    old = [r for r in db.medication_logs.rows if r.get("barn_id") == "barn-a"]
    assert len(old) == 2 and all(_archived(r) for r in old)
    assert [r["id"] for r in db[corrections.COLLECTION].rows] == ["cr-1", "cr-2", "cr-3"]
    assert gone["retained_archived_counts"]["medication_logs"] == 2
    assert not gone["retained_deleted_counts"].get("correction_records")


def test_a_log_of_an_order_the_removal_keeps_stays_in_sight():
    """The logs archived are those of the orders archived: a log of another order stays in sight."""
    db = _db()
    db.medication_logs.rows.append({"id": "log-other", "barn_id": "barn-a", "medication_id": "med-other",
                                    "status": "given"})
    mid = _client(db, OLIVE).post("/api/horse-moves/facility", json=FACILITY).json()["id"]
    _client(db, MGR_B).post(f"/api/horse-moves/{mid}/approve")
    assert _client(db, MGR_A).post(f"/api/horse-moves/{mid}/delete-retained").status_code == 200
    in_sight = [r["id"] for r in db.medication_logs.rows if r.get("barn_id") == "barn-a" and not _archived(r)]
    assert in_sight == ["log-other"]


def test_a_failed_archive_write_leaves_the_logs_in_sight_for_the_next_try(monkeypatch):
    """Nothing is forgotten now: if the archive write fails, the old barn's logs are still there, and in sight, for the
    next try."""
    db = _db()
    logs = db.medication_logs
    real = type(logs).update_many

    async def failing(self, query, update):
        if self is logs:
            raise RuntimeError("synthetic store failure")
        return await real(self, query, update)
    monkeypatch.setattr(type(logs), "update_many", failing)
    mid = _client(db, OLIVE).post("/api/horse-moves/facility", json=FACILITY).json()["id"]
    _client(db, MGR_B).post(f"/api/horse-moves/{mid}/approve")
    with pytest.raises(RuntimeError):
        _client(db, MGR_A).post(f"/api/horse-moves/{mid}/delete-retained")
    assert [r["id"] for r in logs.rows if r.get("barn_id") == "barn-a" and not _archived(r)] == ["log-1"]


def test_through_the_editor_more_logs_than_it_may_remove_are_refused_before_any_record_changes():
    """The review: the editor's removal refuses more than 5000 rows (core/transition_editor_commands). The archive
    step is counted the same way, before anything is archived or deleted."""
    import asyncio
    from core import corrections
    from core import transition_editor_commands as te
    db = _db()
    db.medication_logs.rows.extend({"id": f"log-x{i}", "barn_id": "barn-a", "medication_id": "med-1", "status": "given"}
                                   for i in range(5000))
    db[corrections.COLLECTION].rows.append(
        {"id": "cr-1", "kind": "dose", "target": {"resource_type": "medication_log", "id": "log-1", "barn_id": "barn-a"}})
    mid = _client(db, OLIVE).post("/api/horse-moves/facility", json=FACILITY).json()["id"]
    _client(db, MGR_B).post(f"/api/horse-moves/{mid}/approve")
    manager = dict(_user(db, "mgr-a"))
    token = te.CURRENT.set({"synthetic": "editor request"})
    try:
        with pytest.raises(hm.HTTPException) as caught:
            asyncio.run(hm.delete_retained(db, manager, mid))
    finally:
        te.CURRENT.reset(token)
    assert caught.value.status_code == 409
    assert [r["id"] for r in db[corrections.COLLECTION].rows] == ["cr-1"]
    logs = [r for r in db.medication_logs.rows if r.get("barn_id") == "barn-a"]
    assert len(logs) == 5001 and not any(_archived(r) for r in logs)
    assert [r["id"] for r in db.horse_daily_check_logs.rows] == ["dc-1"]


def test_the_editors_limit_counts_logs_without_an_id_as_the_editor_does():
    """The lead's review of 6ea82aa4: the pre-check must count what the editor's removal counts. 5,000 logs with an id
    and one without are 5,001 rows to the editor, which refuses them: refused before any record changes."""
    import asyncio
    from core import corrections
    from core import transition_editor_commands as te
    assert te.REMOVAL_LIMIT == 5000
    db = _db()   # log-1, with an id
    db.medication_logs.rows.extend({"id": f"log-x{i}", "barn_id": "barn-a", "medication_id": "med-1", "status": "given"}
                                   for i in range(te.REMOVAL_LIMIT - 1))
    db.medication_logs.rows.append({"barn_id": "barn-a", "medication_id": "med-1", "status": "given"})
    db[corrections.COLLECTION].rows.append(
        {"id": "cr-1", "kind": "dose", "target": {"resource_type": "medication_log", "id": "log-1", "barn_id": "barn-a"}})
    mid = _client(db, OLIVE).post("/api/horse-moves/facility", json=FACILITY).json()["id"]
    _client(db, MGR_B).post(f"/api/horse-moves/{mid}/approve")
    token = te.CURRENT.set({"synthetic": "editor request"})
    try:
        with pytest.raises(hm.HTTPException) as caught:
            asyncio.run(hm.delete_retained(db, dict(_user(db, "mgr-a")), mid))
    finally:
        te.CURRENT.reset(token)
    assert caught.value.status_code == 409
    assert [r["id"] for r in db[corrections.COLLECTION].rows] == ["cr-1"]
    logs = [r for r in db.medication_logs.rows if r.get("barn_id") == "barn-a"]
    assert len(logs) == te.REMOVAL_LIMIT + 1 and not any(_archived(r) for r in logs)


def test_a_new_trainer_in_the_same_barn_four_ways_to_start_it():
    body = {"horse_id": "h-1", "new_trainer_user_id": "tr-a2"}
    # management, the owner, or the current trainer names the new trainer: the new trainer accepts
    for starter in (MGR_A, OLIVE, TR_A1):
        db = _db()
        started = _client(db, starter).post("/api/horse-moves/trainer", json=body).json()
        assert started["status"] == "awaiting_new_trainer", starter["id"]
        assert _client(db, TR_A1).post(f"/api/horse-moves/{started['id']}/approve").status_code == 403
        assert _client(db, TR_A2).post(f"/api/horse-moves/{started['id']}/approve").json()["status"] == "completed"
        assert _horse(db)["trainer_id"] == "tr-a2" and _horse(db)["barn_id"] == "barn-a"
    # the new trainer asks: the current trainer (or management) releases the horse
    db = _db()
    asked = _client(db, TR_A2).post("/api/horse-moves/trainer", json=body).json()
    assert asked["status"] == "awaiting_release"
    assert _client(db, TR_A2).post(f"/api/horse-moves/{asked['id']}/approve").status_code == 403
    assert _client(db, TR_A1).post(f"/api/horse-moves/{asked['id']}/approve").json()["status"] == "completed"
    assert _horse(db)["trainer_id"] == "tr-a2"
    assert db.training.rows[0]["trainer_id"] == "tr-a1"  # the old trainer keeps their own notes
    db = _db()
    asked = _client(db, TR_A2).post("/api/horse-moves/trainer", json=body).json()
    assert _client(db, MGR_A).post(f"/api/horse-moves/{asked['id']}/approve").json()["status"] == "completed"


def test_trainer_move_refusals_and_who_sees_a_move():
    db = _db()
    assert _client(db, TR_A2).post("/api/horse-moves/trainer", json={"horse_id": "h-1", "new_trainer_user_id": "tr-a1"}).status_code == 404
    assert _client(db, MGR_A).post("/api/horse-moves/trainer", json={"horse_id": "h-1", "new_trainer_user_id": "tr-a1"}).status_code == 422
    assert _client(db, MGR_A).post("/api/horse-moves/trainer", json={"horse_id": "h-1", "new_trainer_user_id": "tr-b"}).status_code == 404
    assert _client(db, GROOM_A).post("/api/horse-moves/trainer", json={"horse_id": "h-1", "new_trainer_user_id": "tr-a2"}).status_code == 404
    mid = _client(db, OLIVE).post("/api/horse-moves/facility", json=FACILITY).json()["id"]
    for party in (OLIVE, MGR_A, TR_A1, MGR_B, TR_B):
        assert [m["id"] for m in _client(db, party).get("/api/horse-moves").json()] == [mid], party["id"]
    for outsider in (OTTO, GROOM_A, MGR_C):
        assert _client(db, outsider).get("/api/horse-moves").json() == []
    assert _client(db, MGR_A).post(f"/api/horse-moves/{mid}/cancel").status_code == 403
    assert _client(db, OLIVE).post(f"/api/horse-moves/{mid}/cancel").json()["status"] == "cancelled"


def test_a_trainer_removes_only_their_own_session_records_and_never_the_barns():
    db = _db()
    db.training.rows.append({"id": "t-2", "barn_id": "barn-a", "horse_id": "h-1", "trainer_id": "tr-a2", "notes": "other trainer"})
    db.training.rows.append({"id": "t-3", "barn_id": "barn-a", "horse_id": "h-other", "trainer_id": "tr-a1", "notes": "another horse"})
    mid = _client(db, OLIVE).post("/api/horse-moves/facility", json=FACILITY).json()["id"]
    # not while the move is still open
    assert _client(db, TR_A1).post(f"/api/horse-moves/{mid}/delete-my-training").status_code == 403
    _client(db, MGR_B).post(f"/api/horse-moves/{mid}/approve")
    for other in (MGR_A, OLIVE, TR_B, GROOM_A):
        assert _client(db, other).post(f"/api/horse-moves/{mid}/delete-my-training").status_code in (403, 404), other["id"]
    listed = next(m for m in _client(db, TR_A1).get("/api/horse-moves").json() if m["id"] == mid)
    assert listed["can_delete_own_training"] is True and listed["can_delete_retained"] is False
    assert _client(db, TR_A1).post(f"/api/horse-moves/{mid}/delete-retained").status_code == 403  # the barn's records are not a trainer's to delete
    done = _client(db, TR_A1).post(f"/api/horse-moves/{mid}/delete-my-training").json()
    assert done["training_deleted_by"]["tr-a1"]["count"] == 1 and done["can_delete_own_training"] is False
    assert sorted(r["id"] for r in db.training.rows) == ["t-2", "t-3"]      # the other trainer's, and another horse's, stay
    assert len([m for m in db.medications.rows if m["barn_id"] == "barn-a"]) == 1 and len(db.horse_daily_check_logs.rows) == 1
    assert _client(db, TR_A1).post(f"/api/horse-moves/{mid}/delete-my-training").status_code == 403
    assert _client(db, TR_A2).post(f"/api/horse-moves/{mid}/delete-my-training").json()["training_deleted_by"]["tr-a2"]["count"] == 1


def test_after_a_change_of_trainer_the_old_trainer_may_clear_their_own_records():
    db = _db()
    mid = _client(db, MGR_A).post("/api/horse-moves/trainer", json={"horse_id": "h-1", "new_trainer_user_id": "tr-a2"}).json()["id"]
    _client(db, TR_A2).post(f"/api/horse-moves/{mid}/approve")
    assert _client(db, TR_A2).post(f"/api/horse-moves/{mid}/delete-my-training").status_code == 403  # the new trainer has the horse
    assert _client(db, TR_A1).post(f"/api/horse-moves/{mid}/delete-my-training").json()["training_deleted_by"]["tr-a1"]["count"] == 1
    assert db.training.rows == []


def test_a_horse_that_goes_away_and_comes_back_does_not_arrive_with_its_history_twice():
    db = _db()
    out = _client(db, OLIVE).post("/api/horse-moves/facility", json=FACILITY).json()["id"]
    _client(db, MGR_B).post(f"/api/horse-moves/{out}/approve")
    # the new barn adds a record of its own while the horse is there
    db.vet_records.rows.append({"id": "vet-b", "barn_id": "barn-b", "horse_id": "h-1", "type": "exam", "title": "Recheck", "date": "2026-10-20"})
    back = _client(db, OLIVE).post("/api/horse-moves/facility", json={"horse_id": "h-1", "destination_barn_id": "barn-a"}).json()["id"]
    done = _client(db, MGR_A).post(f"/api/horse-moves/{back}/approve").json()
    assert done["status"] == "completed" and _horse(db)["barn_id"] == "barn-a"
    assert done["carried_counts"] == {"medications": 0, "vet_records": 1, "farrier_history": 0, "injuries": 0, "wellness": 0}
    at_a = [v["title"] for v in db.vet_records.rows if v["barn_id"] == "barn-a"]
    assert sorted(at_a) == ["Lameness", "Recheck"]                      # the original once, plus what barn B added
    assert len([m for m in db.medications.rows if m["barn_id"] == "barn-a"]) == 1
    # and a second round trip adds nothing more
    again = _client(db, OLIVE).post("/api/horse-moves/facility", json=FACILITY).json()["id"]
    assert _client(db, MGR_B).post(f"/api/horse-moves/{again}/approve").json()["carried_counts"]["vet_records"] == 0



def test_the_old_barns_task_engine_lets_the_horse_go_when_it_moves_f35_8():
    """F-35-8: after a facility move, the old barn's feed (and any other)
    task templates no longer schedule the horse: a template that was only
    this horse's is deactivated and its future tasks removed; a shared
    template drops the horse; started or completed work stays."""
    db = _db()
    db.task_templates.rows += [
        {"id": "tpl-feed", "barn_id": "barn-a", "category": "feed", "active": True, "linked_horse_ids": ["h-1"]},
        {"id": "tpl-turnout", "barn_id": "barn-a", "category": "turnout_out", "active": True, "linked_horse_ids": ["h-1", "h-9"]},
        {"id": "tpl-other-barn", "barn_id": "barn-b", "category": "feed", "active": True, "linked_horse_ids": ["h-1"]},
    ]
    db.tasks.rows += [
        {"id": "t-done", "barn_id": "barn-a", "template_id": "tpl-feed", "status": "completed", "scheduled_at": "2026-10-01T12:00:00+00:00", "linked_horse_ids": ["h-1"]},
        {"id": "t-past", "barn_id": "barn-a", "template_id": "tpl-feed", "status": "scheduled", "scheduled_at": "2026-10-01T12:00:00+00:00", "linked_horse_ids": ["h-1"]},
        {"id": "t-future", "barn_id": "barn-a", "template_id": "tpl-feed", "status": "scheduled", "scheduled_at": "2099-10-01T12:00:00+00:00", "linked_horse_ids": ["h-1"]},
        {"id": "t-shared", "barn_id": "barn-a", "template_id": "tpl-turnout", "status": "scheduled", "scheduled_at": "2099-10-01T12:00:00+00:00", "linked_horse_ids": ["h-1", "h-9"]},
    ]
    mid = _client(db, OLIVE).post("/api/horse-moves/facility", json=FACILITY).json()["id"]
    done = _client(db, MGR_B).post(f"/api/horse-moves/{mid}/approve").json()
    assert done["status"] == "completed"
    assert done["schedule_release"] == {"templates_retired": 1, "templates_unlinked": 1, "future_tasks_removed": 1}

    tpl = {t["id"]: t for t in db.task_templates.rows}
    assert tpl["tpl-feed"]["active"] is False
    assert tpl["tpl-turnout"]["active"] is True and tpl["tpl-turnout"]["linked_horse_ids"] == ["h-9"]
    assert tpl["tpl-other-barn"]["active"] is True and tpl["tpl-other-barn"]["linked_horse_ids"] == ["h-1"]  # not the old barn's
    ids = {t["id"] for t in db.tasks.rows}
    assert "t-future" not in ids and {"t-done", "t-past", "t-shared"} <= ids  # record and already-due stay
    assert next(t for t in db.tasks.rows if t["id"] == "t-shared")["linked_horse_ids"] == ["h-9"]


def test_a_versioned_care_instruction_holds_the_move_until_care_changes_it():
    """Care W1: a meal template carrying a care instruction binding is never
    released by a move. The move is refused before anything is written."""
    marked = {"id": "tpl-w1", "barn_id": "barn-a", "active": True, "category": "feed", "linked_horse_ids": ["h-1"],
              "care_instruction_binding_id": "cib-1"}
    db = _db()
    db.task_templates.rows.append(dict(marked))
    refused = _client(db, OLIVE).post("/api/horse-moves/facility", json=FACILITY)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "care_assignment_held"
    assert not db.horse_move_requests.rows

    # Bound after the move started: acceptance is refused and nothing moves or is copied.
    db = _db()
    mid = _client(db, OLIVE).post("/api/horse-moves/facility", json=FACILITY).json()["id"]
    db.task_templates.rows.append(dict(marked))
    held = _client(db, MGR_B).post(f"/api/horse-moves/{mid}/approve")
    assert held.status_code == 409 and held.json()["detail"]["code"] == "care_assignment_held"
    assert _horse(db)["barn_id"] == "barn-a"
    assert all(r["barn_id"] == "barn-a" for r in db.medications.rows)
    assert db.task_templates.rows[-1]["active"] is True
    assert next(r for r in db.horse_move_requests.rows if r["id"] == mid)["status"] == "awaiting_destination"

    # Unmarked meals, a retired instruction template, or another horse's do not hold the move.
    db = _db()
    db.task_templates.rows += [
        {"id": "tpl-plain", "barn_id": "barn-a", "active": True, "category": "feed", "linked_horse_ids": ["h-1"]},
        {**marked, "id": "tpl-old", "active": False},
        {**marked, "id": "tpl-other", "linked_horse_ids": ["h-2"]},
    ]
    mid = _client(db, OLIVE).post("/api/horse-moves/facility", json=FACILITY).json()["id"]
    assert _client(db, MGR_B).post(f"/api/horse-moves/{mid}/approve").json()["status"] == "completed"


def test_the_release_never_touches_a_care_marked_template():
    """Even if an instruction is bound after the last check, the release leaves it to Care."""
    import asyncio
    db = _db()
    db.task_templates.rows.append({"id": "tpl-w1", "barn_id": "barn-a", "active": True, "linked_horse_ids": ["h-1"],
                                   "care_instruction_binding_id": "cib-1"})
    released = asyncio.run(hm._release_schedule(db, "h-1", "barn-a", "2026-10-25T00:00:00+00:00"))
    assert released["templates_retired"] == 0 and db.task_templates.rows[-1]["active"] is True
    assert released["templates_held_for_care"] == 1

"""FD-27: someone the owner removed from a horse reads it as if it weren't there, medication logs included. A log row carries
no horse id, so it can only be fenced through its medication. Real app and MongoDB."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from core.auth import create_token

BARN = "barn_med_fence"


def _iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _person(db, uid: str, role: str):
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role, "barn_id": BARN,
                         "email_verified": True, "account_status": "active", "role_status": "active", "created_at": _iso()})
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


def _horse(db, horse_id: str, **fields):
    db.horses.insert_one({"id": horse_id, "barn_id": BARN, "name": horse_id, "status": "active", "created_at": _iso(), **fields})
    db.medications.insert_one({"id": f"med_{horse_id}", "barn_id": BARN, "horse_id": horse_id, "name": "Bute", "dose": "1g",
                               "frequency": "daily", "status": "active", "created_at": _iso()})
    db.medication_logs.insert_one({"id": f"log_{horse_id}", "barn_id": BARN, "medication_id": f"med_{horse_id}", "status": "given",
                                   "scheduled_time": "2026-09-02T08:00:00+00:00", "notes": f"note about {horse_id}",
                                   "completed_by": "someone", "completed_at": _iso()})


@pytest.fixture
def world(app_database):
    db = app_database
    db.barns.insert_one({"id": BARN, "name": "Fence Barn", "status": "active"})
    people = {"removed": _person(db, "fence_removed", "trainer"), "other": _person(db, "fence_other", "trainer"),
              "removed_manager": _person(db, "fence_manager", "barn_manager")}
    _horse(db, "h_fenced", owner_id="fence_owner", removed_custodian_user_ids=["fence_removed", "fence_manager"])
    _horse(db, "h_open", owner_id="fence_owner")
    return db, people


def ids(response):
    assert response.status_code == 200, response.text
    return {row["id"] for row in response.json()}


def test_someone_removed_from_a_horse_doesnt_read_its_medication_logs(client, world):
    _, people = world
    assert ids(client.get("/api/medication-logs", headers=people["removed"])) == {"log_h_open"}


def test_asking_for_that_horses_medication_by_id_finds_nothing(client, world):
    _, people = world
    response = client.get("/api/medication-logs", headers=people["removed"], params={"medication_id": "med_h_fenced"})
    assert ids(response) == set()


def test_staff_who_werent_removed_read_every_log(client, world):
    _, people = world
    assert ids(client.get("/api/medication-logs", headers=people["other"])) == {"log_h_fenced", "log_h_open"}


def test_someone_removed_from_a_horse_cant_add_to_its_medication_record(client, world):
    db, people = world
    response = client.post("/api/medication-logs", headers=people["removed_manager"],
                           json={"medication_id": "med_h_fenced", "scheduled_time": "2026-09-03T08:00:00+00:00", "status": "given"})
    assert response.status_code == 404
    assert db.medication_logs.count_documents({"medication_id": "med_h_fenced"}) == 1


def test_someone_removed_from_a_horse_cant_change_or_void_its_medication_record(client, world):
    db, people = world
    changed = client.patch("/api/medication-logs/log_h_fenced", headers=people["removed_manager"],
                           json={"notes": "changed", "reason": "no longer theirs to change"})
    voided = client.post("/api/medication-logs/log_h_fenced/void", headers=people["removed_manager"], json={"reason": "same"})
    assert (changed.status_code, voided.status_code) == (404, 404)
    assert changed.json()["detail"] == voided.json()["detail"] == "Medication log not found"  # as for any log that isn't there
    row = db.medication_logs.find_one({"id": "log_h_fenced"})
    assert (row["notes"], row["status"]) == ("note about h_fenced", "given")


def test_a_manager_who_wasnt_removed_still_writes(client, world):
    _, people = world
    response = client.patch("/api/medication-logs/log_h_open", headers=people["removed_manager"],
                            json={"notes": "fine", "reason": "their horse to manage"})
    assert response.status_code == 200, response.text


def _held(db, horse_id="h_fenced"):
    db.sync_conflicts.insert_one({"id": f"sc_{horse_id}", "barn_id": BARN, "horse_id": horse_id, "kind": "medication_log", "status": "open",
                                  "incoming": {"medication_id": f"med_{horse_id}", "notes": "held note", "scheduled_time": "2026-09-04T08:00:00+00:00"},
                                  "queued_by_user_id": "someone", "queued_at": _iso(), "created_at": _iso()})


def test_someone_removed_from_a_horse_doesnt_see_its_held_writes(client, world):
    db, people = world
    _held(db)
    _held(db, "h_open")
    listed = client.get("/api/sync-conflicts", headers=people["removed_manager"]).json()
    assert [row["id"] for row in listed["items"]] == ["sc_h_open"]
    asked = client.get("/api/sync-conflicts", headers=people["removed_manager"], params={"horse_id": "h_fenced"}).json()
    assert asked == {"items": [], "count": 0}


def test_someone_removed_from_a_horse_cant_write_its_held_dose_in(client, world):
    db, people = world
    _held(db)
    response = client.post("/api/sync-conflicts/sc_h_fenced/resolve", headers=people["removed_manager"], json={"decision": "write_incoming"})
    assert response.status_code == 404
    assert db.medication_logs.count_documents({"medication_id": "med_h_fenced"}) == 1
    assert db.sync_conflicts.find_one({"id": "sc_h_fenced"})["status"] == "open"


def test_staff_who_werent_removed_still_resolve_a_held_write(client, world):
    db, people = world
    _held(db, "h_open")
    response = client.post("/api/sync-conflicts/sc_h_open/resolve", headers=people["removed_manager"], json={"decision": "write_incoming"})
    assert response.status_code == 200, response.text
    assert db.medication_logs.count_documents({"medication_id": "med_h_open"}) == 2

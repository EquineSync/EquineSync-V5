"""A medication log carries its horse's id, from both writers, so the ledger reads it. Real app and MongoDB."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core import leasee_grants as fd08
from core.auth import create_token

BARN = "barn_med_stamp"


def _iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _person(db, uid: str, role: str):
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "created_at": _iso()})
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


@pytest.fixture
def world(app_database):
    db = app_database
    db.barns.insert_one({"id": BARN, "name": "Stamp Barn", "status": "active"})
    people = {"manager": _person(db, "stamp_manager", "barn_manager"), "owner": _person(db, "stamp_owner", "horse_owner"),
              "removed": _person(db, "stamp_removed", "barn_manager")}
    db.horses.insert_one({"id": "h_stamp", "barn_id": BARN, "name": "Stamp", "status": "active", "created_at": _iso(),
                          "owner_id": "stamp_owner", "removed_custodian_user_ids": ["stamp_removed"]})
    db.medications.insert_one({"id": "med_stamp", "barn_id": BARN, "horse_id": "h_stamp", "name": "Bute", "dosage": "1g",
                               "frequency": "daily", "status": "active", "created_at": _iso()})
    return db, people


def _log(db, log_id, horse_id="h_stamp", **fields):
    db.medication_logs.insert_one({"id": log_id, "barn_id": BARN, "horse_id": horse_id, "medication_id": "med_stamp",
                                   "status": "given", "scheduled_time": _iso(), "completed_by": "someone",
                                   "completed_at": _iso(), **fields})


def _body(**fields):
    return {"medication_id": "med_stamp", "scheduled_time": "2026-09-03T08:00:00+00:00", "status": "given", **fields}


def test_a_new_log_carries_its_horse(client, world):
    db, people = world
    response = client.post("/api/medication-logs", headers=people["manager"], json=_body())
    assert response.status_code == 200, response.text
    assert db.medication_logs.find_one({"id": response.json()["id"]})["horse_id"] == "h_stamp"


def test_a_log_with_a_client_key_carries_its_horse(client, world):
    db, people = world
    response = client.post("/api/medication-logs", headers=people["manager"], json=_body(client_log_id="client-stamp"))
    assert response.status_code == 200, response.text
    assert db.medication_logs.find_one({"client_log_id": "client-stamp"})["horse_id"] == "h_stamp"


def test_a_held_write_carries_its_horse_when_it_lands(client, world):
    db, people = world
    db.sync_conflicts.insert_one({
        "id": "sc_stamp", "barn_id": BARN, "horse_id": "h_stamp", "kind": "medication_log", "status": "open",
        "incoming": {"medication_id": "med_stamp", "notes": "held", "scheduled_time": "2026-09-03T08:00:00+00:00",
                     "status": "given"},
        "queued_by_user_id": "someone", "queued_at": _iso(), "created_at": _iso()})
    response = client.post("/api/sync-conflicts/sc_stamp/resolve", headers=people["manager"],
                           json={"decision": "write_incoming"})
    assert response.status_code == 200, response.text
    assert db.medication_logs.find_one({"medication_id": "med_stamp"})["horse_id"] == "h_stamp"


def test_the_staff_ledger_and_the_owner_summary_read_a_new_log(client, world):
    _, people = world
    log_id = client.post("/api/medication-logs", headers=people["manager"], json=_body()).json()["id"]
    ledger = client.get("/api/horse-ledger/h_stamp", headers=people["manager"])
    summary = client.get("/api/horse-ledger/h_stamp/owner-summary", headers=people["owner"])
    assert ledger.status_code == summary.status_code == 200, (ledger.text, summary.text)
    assert log_id in ledger.text and log_id in summary.text


def test_a_horses_new_barn_doesnt_read_the_logs_its_old_barn_kept(client, world):
    db, people = world
    db.medication_logs.insert_one({"id": "kept_behind", "barn_id": "barn_old", "horse_id": "h_stamp",
                                   "medication_id": "med_old", "notes": "old barn's note", "completed_at": _iso()})
    _log(db, "this_barn")
    ledger = client.get("/api/horse-ledger/h_stamp", headers=people["manager"])
    summary = client.get("/api/horse-ledger/h_stamp/owner-summary", headers=people["owner"])
    assert ledger.status_code == summary.status_code == 200, (ledger.text, summary.text)
    assert '"this_barn"' in ledger.text and '"this_barn"' in summary.text
    assert "kept_behind" not in ledger.text and "kept_behind" not in summary.text


def _lessee(db):
    who = _person(db, "stamp_lessee", "horse_owner")
    db.horses.update_one({"id": "h_stamp"}, {"$set": {fd08.HORSE_FIELD: ["stamp_lessee"]}})
    db[fd08.COLLECTION].insert_one({"id": "lease_stamp", "horse_id": "h_stamp", "barn_id": BARN,
                                    "grant_type": fd08.GRANT_TYPE, "grantee_user_id": "stamp_lessee",
                                    "status": fd08.STATUS_ACTIVE})
    return who


def test_a_lessee_reads_a_log_as_it_stands(client, world):
    db, people = world
    _log(db, "corrected", corrections=[{"reason": "private reason"}], void_reason="private void")
    response = client.get("/api/horse-ledger/h_stamp/owner-summary", headers=_lessee(db))
    assert response.status_code == 200, response.text
    assert '"corrected"' in response.text
    assert "private reason" not in response.text and "private void" not in response.text


@pytest.mark.parametrize("who", ["owner", "manager"])
def test_the_owner_and_staff_read_how_a_log_changed(client, world, who):
    db, people = world
    _log(db, "corrected", corrections=[{"reason": "private reason"}], void_reason="private void")
    response = client.get("/api/horse-ledger/h_stamp/owner-summary", headers=people[who])
    assert response.status_code == 200, response.text
    assert "private reason" in response.text and "private void" in response.text


def _merge_into_keeper(db):
    db.horses.insert_one({"id": "h_keeper", "barn_id": BARN, "name": "Keeper", "status": "active", "created_at": _iso(),
                          "owner_id": "stamp_owner"})
    db.horses.update_one({"id": "h_stamp"}, {"$set": {"lifecycle_state": "merged", "merged_into_horse_id": "h_keeper"}})
    db.medications.update_one({"id": "med_stamp"}, {"$set": {"horse_id": "h_keeper"}})


def test_the_kept_horse_reads_the_logs_of_a_merged_horse(client, world):
    db, people = world
    _log(db, "before_merge")
    _merge_into_keeper(db)
    _log(db, "after_merge", horse_id="h_keeper")
    ledger = client.get("/api/horse-ledger/h_keeper", headers=people["manager"])
    assert ledger.status_code == 200, ledger.text
    assert '"before_merge"' in ledger.text and '"after_merge"' in ledger.text


def test_a_write_held_across_a_merge_lands_on_the_kept_horse(client, world):
    db, people = world
    db.sync_conflicts.insert_one({
        "id": "sc_merge", "barn_id": BARN, "horse_id": "h_stamp", "kind": "medication_log", "status": "open",
        "incoming": {"medication_id": "med_stamp", "notes": "held", "scheduled_time": "2026-09-03T08:00:00+00:00",
                     "status": "given"},
        "queued_by_user_id": "someone", "queued_at": _iso(), "created_at": _iso()})
    _merge_into_keeper(db)
    response = client.post("/api/sync-conflicts/sc_merge/resolve", headers=people["manager"],
                           json={"decision": "write_incoming"})
    assert response.status_code == 200, response.text
    assert db.medication_logs.find_one({"medication_id": "med_stamp"})["horse_id"] == "h_keeper"


def test_the_ledger_stays_closed_to_someone_the_owner_removed(client, world):
    _, people = world
    client.post("/api/medication-logs", headers=people["manager"], json=_body())
    assert client.get("/api/horse-ledger/h_stamp", headers=people["removed"]).status_code == 404


def test_the_ledger_shows_the_newest_logs_when_there_are_more_than_it_shows(client, world):
    db, people = world
    start = datetime(2026, 9, 1, tzinfo=timezone.utc)
    db.medication_logs.insert_many([
        {"id": f"log_{day}", "barn_id": BARN, "horse_id": "h_stamp", "medication_id": "med_stamp", "status": "given",
         "scheduled_time": (start + timedelta(days=day)).isoformat(), "completed_by": "someone",
         "completed_at": (start + timedelta(days=day)).isoformat()} for day in range(60)])
    ledger = client.get("/api/horse-ledger/h_stamp", headers=people["manager"])
    summary = client.get("/api/horse-ledger/h_stamp/owner-summary", headers=people["owner"])
    assert '"log_59"' in ledger.text and '"log_59"' in summary.text

"""A medication log carries its horse's id, from both writers, so the ledger reads it. Real app and MongoDB."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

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

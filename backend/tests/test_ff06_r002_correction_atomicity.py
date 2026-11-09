"""FF-06-R002 (atomicity and version): a correction's record, the horse's new values and its lifecycle event commit
together or not at all, and the correction carries the profile version it produced.

- A correction raises the horse's profile_version by one and records previous_version / version.
- A failure part way (here the event insert) records nothing: no correction row, the horse unchanged.
- A correction on a merged profile leaves no correction row behind.
In-process, on the real app and its database (a replica set: the correction is a transaction)."""
from __future__ import annotations

from core.auth import create_token

BARN = "barn_r002"


def _headers(user_id: str, role: str):
    return {"Authorization": f"Bearer {create_token(user_id, role, BARN)}"}


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "R002 Barn", "status": "active"})
    db.users.insert_one({"id": "r002_admin", "email": "r002_admin@example.test", "full_name": "Ada Admin",
                         "role": "admin", "barn_id": BARN, "email_verified": True, "account_status": "active",
                         "role_status": "active"})
    db.horses.insert_many([
        {"id": "h_comet", "barn_id": BARN, "name": "Comet", "breed": "Thoroughbred", "status": "active"},
        {"id": "h_gone", "barn_id": BARN, "name": "Gone", "status": "active", "lifecycle_state": "merged",
         "merged_into_horse_id": "h_comet"},
    ])


def test_a_correction_records_its_version_and_all_three_writes_together(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    admin = _headers("r002_admin", "admin")
    first = client.post("/api/horses/h_comet/corrections", headers=admin,
                        json={"reason": "Registry paper checked", "updates": {"breed": "Warmblood"}})
    assert first.status_code == 200, first.text
    body = first.json()
    assert (body["status"], body["previous"], body["previous_version"], body["version"]) == (
        "applied", {"breed": "Thoroughbred"}, 0, 1)
    horse = db.horses.find_one({"id": "h_comet"})
    assert (horse["breed"], horse["profile_version"]) == ("Warmblood", 1)
    assert db.horse_lifecycle_events.count_documents({"event_type": "horse.correction_applied", "horse_id": "h_comet"}) == 1
    second = client.post("/api/horses/h_comet/corrections", headers=admin,
                         json={"reason": "Second look", "updates": {"breed": "Hanoverian"}})
    assert (second.json()["previous"], second.json()["previous_version"], second.json()["version"]) == (
        {"breed": "Warmblood"}, 1, 2)
    note_only = client.post("/api/horses/h_comet/corrections", headers=admin, json={"reason": "Noted", "updates": {}})
    assert (note_only.json()["status"], note_only.json()["version"]) == ("recorded", 2)
    assert db.horses.find_one({"id": "h_comet"})["profile_version"] == 2


def test_a_correction_that_fails_part_way_records_nothing(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    admin = _headers("r002_admin", "admin")
    # A second event for this horse cannot be inserted, so the transaction fails at its last write.
    # The index is this test's own and is dropped after it, so no later test inherits it.
    db.horse_lifecycle_events.create_index([("horse_id", 1)], unique=True, name="r002_test_one_event")
    try:
        db.horse_lifecycle_events.insert_one({"id": "e_existing", "horse_id": "h_comet", "event_type": "seed"})
        refused = client.post("/api/horses/h_comet/corrections", headers=admin,
                              json={"reason": "Registry paper checked", "updates": {"breed": "Warmblood"}})
        assert refused.status_code == 409, refused.text
        assert db.horse_corrections.count_documents({"horse_id": "h_comet"}) == 0
        horse = db.horses.find_one({"id": "h_comet"})
        assert horse["breed"] == "Thoroughbred" and "profile_version" not in horse
    finally:
        db.horse_lifecycle_events.drop_index("r002_test_one_event")
        db.horse_lifecycle_events.delete_many({"id": "e_existing"})


def test_a_correction_on_a_merged_profile_leaves_no_record(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    admin = _headers("r002_admin", "admin")
    refused = client.post("/api/horses/h_gone/corrections", headers=admin,
                          json={"reason": "Checked", "updates": {"breed": "Arabian"}})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "horse_merged"
    assert db.horse_corrections.count_documents({"horse_id": "h_gone"}) == 0

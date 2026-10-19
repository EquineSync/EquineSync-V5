"""Current owner-request actions use current horse authority, retaining records.

Normal JWT requests hit the assembled application with real dedicated Mongo.
These additive regression assertions do not promote authored family cases.
"""
from copy import deepcopy
import pytest
from test_owner_care_read_boundaries import seed, headers, BARN

BASE = "/api/horse-ledger/Juniper/owner-service-requests"


def fixture(db):
    seed(db)
    row = {"id": "request-current", "horse_id": "Juniper", "barn_id": BARN,
           "source": "owner_care_ledger", "owner_user_id": "alex", "request_type": "question",
           "message": "Synthetic owner's current request", "status": "in_progress",
           "staff_note": "Earlier retained note by removed manager", "note_author_id": "removed",
           "created_at": "2026-10-18T12:00:00Z", "updated_at": "2026-10-18T12:30:00Z"}
    history = {**deepcopy(row), "id": "request-historical", "status": "resolved",
               "resolved_by_user_id": "removed", "resolved_at": "2026-10-18T12:31:00Z"}
    db.service_requests.insert_many([deepcopy(row), deepcopy(history)])
    return row, history


def request_rows(db):
    return list(db.service_requests.find({}, {"_id": 0}).sort("id", 1))


@pytest.mark.parametrize("role", ["barn_manager", "admin"])
def test_removed_custodian_cannot_make_new_request_decision_or_replace_note(client, isolated_app_database, role):
    db = isolated_app_database
    fixture(db)
    db.users.update_one({"id": "removed"}, {"$set": {"role": role}})
    before = request_rows(db)
    response = client.patch(BASE + "/request-current", headers=headers("removed", role),
                            json={"status": "resolved", "staff_note": "Unauthorized new decision"})
    assert response.status_code == 404, response.text
    assert request_rows(db) == before
    assert db.service_requests.count_documents({}) == 2


@pytest.mark.parametrize("role", ["barn_manager", "admin"])
def test_current_unassigned_manager_may_review_without_erasing_prior_history(client, isolated_app_database, role):
    db = isolated_app_database
    original, historical = fixture(db)
    db.users.update_one({"id": "manager"}, {"$set": {"role": role}})
    response = client.patch(BASE + "/request-current", headers=headers("manager", role), json={"status": "resolved"})
    assert response.status_code == 200, response.text
    current = db.service_requests.find_one({"id": original["id"]}, {"_id": 0})
    assert current["resolved_by_user_id"] == "manager" and current["status"] == "resolved"
    assert current["message"] == original["message"] and current["staff_note"] == original["staff_note"]
    assert db.service_requests.find_one({"id": historical["id"]}, {"_id": 0}) == historical
    owner = client.get(BASE, headers=headers())
    assert owner.status_code == 200
    assert len(owner.json()["items"]) == 2


@pytest.mark.parametrize("uid,role", [("alex", "horse_owner"), ("trainer", "trainer"), ("groom", "groom"), ("guardian", "parent")])
def test_non_manager_roles_do_not_gain_decision_authority(client, isolated_app_database, uid, role):
    db = isolated_app_database
    fixture(db)
    if uid != "alex": db.users.insert_one({"id": uid, "role": role, "barn_id": BARN, "email_verified": True})
    before = request_rows(db)
    response = client.patch(BASE + "/request-current", headers=headers(uid, role), json={"status": "resolved"})
    assert response.status_code == 403, response.text
    assert request_rows(db) == before


@pytest.mark.parametrize("horse,rid", [("Elsewhere", "request-current"), ("Missing", "request-current"), ("Unrelated", "request-current"), ("Juniper", "missing-request")])
def test_wrong_scope_or_subject_does_not_change_request(client, isolated_app_database, horse, rid):
    db = isolated_app_database
    fixture(db)
    before = request_rows(db)
    response = client.patch(f"/api/horse-ledger/{horse}/owner-service-requests/{rid}", headers=headers("manager", "barn_manager"), json={"status": "resolved"})
    assert response.status_code == 404, response.text
    assert request_rows(db) == before


def test_legacy_horse_without_removal_field_retains_current_manager_action(client, isolated_app_database):
    db = isolated_app_database
    fixture(db)
    db.horses.update_one({"id": "Juniper"}, {"$unset": {"removed_custodian_user_ids": ""}})
    response = client.patch(BASE + "/request-current", headers=headers("manager", "barn_manager"), json={"staff_note": "Current note, not a booking"})
    assert response.status_code == 200, response.text
    assert db.service_requests.find_one({"id": "request-current"})["status"] == "in_progress"
    assert db.service_requests.count_documents({}) == 2


def test_current_suspension_blocks_even_existing_token(client, isolated_app_database):
    db = isolated_app_database
    fixture(db)
    token = headers("manager", "barn_manager")
    db.users.update_one({"id": "manager"}, {"$set": {"account_status": "suspended"}})
    before = request_rows(db)
    assert client.patch(BASE + "/request-current", headers=token, json={"status": "resolved"}).status_code == 401
    assert request_rows(db) == before

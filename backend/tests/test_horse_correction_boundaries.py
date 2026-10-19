"""Synthetic normal-JWT/ASGI correction checks on isolated loopback Mongo.

FF-07-AC001's ownership-denial and no-duplicate backend assertions are checked
here; the authored Relationships UI procedure is not represented as executed.
No provider, notification, payment, model, or production operation is invoked.
"""
from copy import deepcopy

import pytest

from core.auth import create_token
from core.editor_commands import COLLECTION as COMMAND_RECEIPTS
from core.recovery_care_editors import SOURCE_VERSION


BARN = "horse_identity_boundary"
HORSE = "H-101"
MANAGER = "identity_sam"
OWNER = "identity_alex"


def seed(db):
    db.barns.insert_one({"id": BARN, "status": "active"})
    for uid, role in ((MANAGER, "barn_manager"), (OWNER, "horse_owner"), ("identity_lee", "veterinarian")):
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role,
                             "email": f"{uid}@example.invalid", "full_name": uid,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    horse = {"id": HORSE, "barn_id": BARN, "name": "Juniper", "owner_id": OWNER,
             "primary_owner_id": OWNER, "breed": "Thoroughbred", "status": "active",
             "microchip_number": "REG-20", "removed_custodian_user_ids": ["former-custodian"]}
    db.horses.insert_one(deepcopy(horse))
    db.horse_provider_assignments.insert_one({"id": "dr-lee-assignment", "barn_id": BARN,
                                               "horse_id": HORSE, "provider_user_id": "identity_lee", "status": "active"})
    return horse


def headers(uid=MANAGER, role="barn_manager", barn=BARN):
    return {"Authorization": f"Bearer {create_token(uid, role, barn)}"}


BLOCKED = [
    ("owner_id", MANAGER), ("primary_owner_id", MANAGER),
    ("secondary_owner_ids", [MANAGER]), ("ownership_structure", "sole"),
    ("removed_custodian_user_ids", []), ("member_sharing", {"identity": True}),
    ("custodian_user_ids", [MANAGER]), ("trainer_id", MANAGER),
    ("rider_id", MANAGER), ("status", "retired"),
    ("lifecycle_state", "merged"), ("merged_into_horse_id", "other"),
    ("feed_plan", "new care order"), ("medications", ["altered clinical fact"]),
    ("billing_payer_id", MANAGER), ("financial_balance", 0),
    ("id", "changed"), ("barn_id", "elsewhere"), ("_id", "changed"),
    ("microchip_number.nested", "invalid field"),
]


@pytest.mark.parametrize("field,value", BLOCKED)
def test_reasoned_identity_correction_cannot_change_other_authority_or_records(client, isolated_app_database, field, value):
    db = isolated_app_database
    original = seed(db)
    provider = db.horse_provider_assignments.find_one({}, {"_id": 0})
    response = client.post(f"/api/horses/{HORSE}/corrections", headers=headers(),
                           json={"reason": "Synthetic boundary probe", "updates": {field: value}})
    assert response.status_code == 422, response.text
    assert db.horses.find_one({"id": HORSE}, {"_id": 0}) == original
    assert db.horses.count_documents({}) == 1
    assert db.horse_provider_assignments.find_one({}, {"_id": 0}) == provider
    assert db.horse_corrections.count_documents({}) == 0
    assert db.horse_lifecycle_events.count_documents({}) == 0


def test_unsafe_editor_correction_is_rejected_before_claim_or_partial_valid_edit(client, isolated_app_database):
    db = isolated_app_database
    original = seed(db)
    source = client.get("/api/editor-sources/care_editor_correction", headers=headers(), params={"subject_id": HORSE})
    assert source.status_code == 200, source.text
    body = {"request_id": "identity-unsafe-one", "context": {"subject_id": HORSE, "record_id": None, "source_version": SOURCE_VERSION},
            "base_version": source.json()["source_version"],
            "data": {"reason": "Synthetic mixed update", "updates": {"color": "bay", "owner_id": MANAGER}}}
    response = client.post("/api/editor-commands/care_editor_correction/save", headers=headers(), json=body)
    assert response.status_code == 422, response.text
    assert db.horses.find_one({"id": HORSE}, {"_id": 0}) == original
    assert db.horse_corrections.count_documents({}) == 0
    assert db[COMMAND_RECEIPTS].count_documents({}) == 0


def test_valid_identity_fields_keep_prior_values_reason_and_actor(client, isolated_app_database):
    db = isolated_app_database
    original = seed(db)
    updates = {"name": "Juniper II", "breed": "Warmblood", "color": "bay", "age": 8,
               "height_hands": 16.1, "microchip_number": "REG-21", "tattoo_number": "T-21",
               "registry_numbers": ["R-21"], "date_of_birth": "2018-04-03", "sex": "mare"}
    response = client.post(f"/api/horses/{HORSE}/corrections", headers=headers(),
                           json={"reason": "Registry evidence reviewed", "updates": updates, "evidence_url": "https://example.invalid/evidence"})
    assert response.status_code == 200, response.text
    correction = response.json()
    assert correction["previous"] == {key: original.get(key) for key in updates}
    assert correction["updates"] == updates and correction["created_by_user_id"] == MANAGER
    assert correction["reason"] == "Registry evidence reviewed"
    read = client.get(f"/api/horses/{HORSE}/identity", headers=headers())
    assert read.status_code == 200, read.text
    assert {key: read.json()["horse"][key] for key in updates} == updates
    assert read.json()["corrections"][0]["id"] == correction["id"]
    after = db.horses.find_one({"id": HORSE})
    assert after["owner_id"] == OWNER and after["primary_owner_id"] == OWNER
    assert db.horses.count_documents({}) == 1


def test_owner_cannot_apply_manager_identity_correction(client, isolated_app_database):
    db = isolated_app_database
    original = seed(db)
    response = client.post(f"/api/horses/{HORSE}/corrections", headers=headers(OWNER, "horse_owner"),
                           json={"reason": "Owner request is not manager apply authority", "updates": {"color": "bay"}})
    assert response.status_code == 403, response.text
    assert db.horses.find_one({"id": HORSE}, {"_id": 0}) == original


def test_cross_barn_identity_correction_has_no_effect(client, isolated_app_database):
    db = isolated_app_database
    original = seed(db)
    db.horses.update_one({"id": HORSE}, {"$set": {"barn_id": "different-barn"}})
    response = client.post(f"/api/horses/{HORSE}/corrections", headers=headers(),
                           json={"reason": "Wrong facility probe", "updates": {"color": "bay"}})
    assert response.status_code == 404, response.text
    assert db.horses.find_one({"id": HORSE}, {"_id": 0}) == {**original, "barn_id": "different-barn"}
    assert db.horse_corrections.count_documents({}) == 0

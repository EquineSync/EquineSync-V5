"""Normal JWT owner/manager care reads on dedicated local Mongo; no providers.

FF-08-AC009's current authorized-read and unrelated-user denial clauses are
checked here. Browser navigation and the complete authored case stay separate.
"""
from copy import deepcopy
import pytest
from core.auth import create_token

BARN = "owner_care_read_fixture"


def seed(db):
    db.barns.insert_one({"id": BARN, "status": "active"})
    for uid, role in (("alex", "horse_owner"), ("manager", "barn_manager"), ("removed", "barn_manager"), ("pat", "horse_owner")):
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid, "email": f"{uid}@example.invalid",
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_many([
        {"id": "Juniper", "name": "Juniper", "barn_id": BARN, "owner_id": "alex", "status": "active", "removed_custodian_user_ids": ["removed"]},
        {"id": "Unrelated", "name": "Unrelated", "barn_id": BARN, "owner_id": "pat", "status": "active"},
        {"id": "Elsewhere", "name": "Elsewhere", "barn_id": "other-barn", "owner_id": "alex", "status": "active"},
    ])
    profile = {"id": "Juniper-plan", "horse_id": "Juniper", "barn_id": BARN, "version": 4,
               "feeding": {"grain_feed_type": "Synthetic feed", "amount_value": 2, "amount_unit": "flakes",
                           "schedule": [{"time": "07:00", "label": "Morning", "amount": "2 flakes"}, {"time": "18:00", "label": "Evening", "amount": "3 flakes"}]},
               "turnout": {"pasture_paddock_assignment": "Pasture A", "turnout_group": "Red", "required_apparel": ["Assigned blanket"]}}
    db.horse_care_profiles.insert_one(deepcopy(profile))
    return profile


def headers(uid="alex", role="horse_owner"):
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


def test_owner_and_manager_read_same_current_care_plan_without_granting_owner_edit(client, isolated_app_database):
    db = isolated_app_database; profile = seed(db)
    roster = client.get("/api/owner/horses", headers=headers())
    assert roster.status_code == 200, roster.text
    assert [row["id"] for row in roster.json()["items"]] == ["Juniper"]
    owner = client.get("/api/horse-ledger/Juniper/owner-summary", headers=headers())
    manager = client.get("/api/horse-ledger/Juniper", headers=headers("manager", "barn_manager"))
    assert owner.status_code == manager.status_code == 200
    for section in ("feeding", "turnout"):
        assert owner.json()["visible_sections"][section]["structured"] == profile[section]
        assert manager.json()[section]["structured"] == profile[section]
    denied = client.patch("/api/horse-ledger/Juniper/care-profile", headers=headers(), json={"feeding": {"amount_value": 99}})
    assert denied.status_code == 403, denied.text
    assert db.horse_care_profiles.find_one({"id": profile["id"]}, {"_id": 0}) == profile


@pytest.mark.parametrize("horse", ["Unrelated", "Elsewhere"])
def test_wrong_subject_and_cross_barn_owner_reads_do_not_disclose_care(client, isolated_app_database, horse):
    seed(isolated_app_database)
    response = client.get(f"/api/horse-ledger/{horse}/owner-summary", headers=headers())
    assert response.status_code == 404, response.text
    assert "feeding" not in response.text and "Pasture A" not in response.text


def test_removed_custodian_cannot_use_owner_preview_to_bypass_ledger_revocation(client, isolated_app_database):
    seed(isolated_app_database)
    removed = headers("removed", "barn_manager")
    assert client.get("/api/horse-ledger/Juniper", headers=removed).status_code == 404
    response = client.get("/api/horse-ledger/Juniper/owner-summary", headers=removed)
    assert response.status_code == 404, response.text
    assert "feeding" not in response.text and "Pasture A" not in response.text

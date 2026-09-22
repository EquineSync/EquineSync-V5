"""G1 A13 (V5F-028/029/030): the identity read behind the horse profile's
Identity tab; corrections keep the prior value; merges need a reason and
refuse a profile that was itself merged. In-process."""
from __future__ import annotations

from core.auth import create_token

BARN = "barn_a13"


def _headers(user_id: str, role: str):
    return {"Authorization": f"Bearer {create_token(user_id, role, BARN)}"}


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "A13 Barn", "status": "active"})
    for uid, role, name in (("a13_admin", "admin", "Ada Admin"), ("a13_trainer", "trainer", "Tess Trainer")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": name, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_many([
        {"id": "h_comet", "barn_id": BARN, "name": "Comet", "breed": "Thoroughbred", "status": "active", "microchip_number": "985000"},
        {"id": "h_comet2", "barn_id": BARN, "name": "comet", "breed": "Warmblood", "status": "active"},
        {"id": "h_star", "barn_id": BARN, "name": "Star", "status": "active", "microchip_number": "985000"},
        {"id": "h_other", "barn_id": "barn_elsewhere", "name": "Comet", "status": "active"},
    ])


def test_identity_read_corrections_keep_prior_values_and_merges_need_a_reason(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    admin, trainer = _headers("a13_admin", "admin"), _headers("a13_trainer", "trainer")

    # a trainer is not a manager of identity records
    assert client.get("/api/horses/h_comet/identity", headers=trainer).status_code == 403

    before = client.get("/api/horses/h_comet/identity", headers=admin)
    assert before.status_code == 200, before.text
    body = before.json()
    assert body["passport"] is None and body["corrections"] == [] and body["merged_from"] == [] and body["merged_into"] is None
    assert body["horse"]["microchip_number"] == "985000" and "registry_numbers" in body["identity_fields"]
    # candidates: same name (case-insensitive) and same microchip, in this barn only
    assert {(c["id"], c["match"]) for c in body["duplicate_candidates"]} == {("h_comet2", "name"), ("h_star", "microchip")}

    # a correction needs a reason and keeps the prior value in the history
    assert client.post("/api/horses/h_comet/corrections", headers=admin, json={"reason": "  ", "updates": {"breed": "Warmblood"}}).status_code == 422
    fixed = client.post("/api/horses/h_comet/corrections", headers=admin, json={"reason": "Registry paper checked", "updates": {"breed": "Warmblood", "tattoo_number": "T-77"}})
    assert fixed.status_code == 200, fixed.text
    assert fixed.json()["previous"] == {"breed": "Thoroughbred", "tattoo_number": None} and fixed.json()["created_by_name"] == "Ada Admin"
    assert db.horses.find_one({"id": "h_comet"})["breed"] == "Warmblood"

    # the passport is recorded and read back
    assert client.post("/api/horses/h_comet/passport", headers=admin, json={"passport_number": "P-123", "registry_name": "KWPN"}).status_code == 200

    # reconciliation needs a reason; the duplicate is kept, marked merged into this one
    assert client.post("/api/horses/h_comet/merge", headers=admin, json={"source_horse_id": "h_comet2", "reason": ""}).status_code == 422
    merged = client.post("/api/horses/h_comet/merge", headers=admin, json={"source_horse_id": "h_comet2", "reason": "Entered twice at intake"})
    assert merged.status_code == 200, merged.text
    assert merged.json()["source_horse_name"] == "comet" and merged.json()["target_horse_name"] == "Comet"
    assert client.post("/api/horses/h_comet/merge", headers=admin, json={"source_horse_id": "h_comet2", "reason": "again"}).status_code == 409
    assert client.post("/api/horses/h_comet2/merge", headers=admin, json={"source_horse_id": "h_star", "reason": "x"}).status_code == 409

    after = client.get("/api/horses/h_comet/identity", headers=admin).json()
    assert after["passport"]["passport_number"] == "P-123"
    assert after["corrections"][0]["previous"]["breed"] == "Thoroughbred" and after["corrections"][0]["reason"] == "Registry paper checked"
    assert [m["source_horse_id"] for m in after["merged_from"]] == ["h_comet2"]
    assert {c["id"] for c in after["duplicate_candidates"]} == {"h_star"}  # the merged one no longer suggests itself
    gone = client.get("/api/horses/h_comet2/identity", headers=admin).json()
    assert gone["horse"]["lifecycle_state"] == "merged" and gone["merged_into"]["target_horse_id"] == "h_comet" and gone["duplicate_candidates"] == []

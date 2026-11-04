"""FF-06-R005: a profile merged into another stops being offered in the lists a person picks a horse from, so nothing new
is recorded on it. It still reads by id, and a screen naming work still on it can ask for it.
In-process, on the real app and its database."""
from __future__ import annotations

from core.auth import create_token

BARN = "barn_merged_lists"
OWNER, ADMIN, TRAINER = "ml_owner", "ml_admin", "ml_trainer"


def _headers(user_id: str, role: str):
    return {"Authorization": f"Bearer {create_token(user_id, role, BARN)}"}


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "Merged Lists Barn", "status": "active", "timezone": "America/Denver"})
    for uid, role in ((OWNER, "horse_owner"), (ADMIN, "admin"), (TRAINER, "trainer")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active",
                             "minor_status": "adult"})
    base = {"barn_id": BARN, "status": "active", "owner_id": OWNER, "primary_owner_id": OWNER, "trainer_id": TRAINER}
    db.horses.insert_many([{**base, "id": "kept", "name": "Comet"},
                           {**base, "id": "dup", "name": "Comet again", "lifecycle_state": "merged",
                            "merged_into_horse_id": "kept"}])


def _ids(rows):
    return sorted(row["id"] for row in rows)


def test_the_horse_list_leaves_a_merged_profile_out_unless_asked(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    admin = _headers(ADMIN, "admin")
    assert _ids(client.get("/api/horses", headers=admin).json()) == ["kept"]
    assert _ids(client.get("/api/horses?include_merged=true", headers=admin).json()) == ["dup", "kept"]
    assert _ids(client.get("/api/horses", headers=_headers(OWNER, "horse_owner")).json()) == ["kept"]


def test_the_merged_profile_still_reads_by_id(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    response = client.get("/api/horses/dup", headers=_headers(ADMIN, "admin"))
    assert response.status_code == 200, response.text
    assert response.json()["merged_into_horse_id"] == "kept"


def test_the_owner_lists_leave_it_out(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    owner = _headers(OWNER, "horse_owner")
    assert _ids(client.get("/api/owner/horses", headers=owner).json()["items"]) == ["kept"]
    sharing = client.get("/api/horses/member-sharing", headers=owner)
    assert sharing.status_code == 200, sharing.text
    assert [row["name"] for row in sharing.json()] == ["Comet"]


def test_a_provider_list_leaves_it_out(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.users.insert_one({"id": "ml_vet", "email": "ml_vet@example.test", "full_name": "Vet", "role": "veterinarian",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult"})
    for horse in ("kept", "dup"):
        db.horse_provider_assignments.insert_one({"id": f"grant-{horse}", "barn_id": BARN, "horse_id": horse,
                                                  "provider_user_id": "ml_vet", "category": "vet", "status": "active"})
    response = client.get("/api/horses", headers=_headers("ml_vet", "veterinarian"))
    assert response.status_code == 200, response.text
    assert _ids(response.json()) == ["kept"]

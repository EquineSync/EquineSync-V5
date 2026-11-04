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


def test_the_trainer_center_leaves_it_out(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    trainer = client.get("/api/trainer/operating-center", headers=_headers(TRAINER, "trainer"))
    assert trainer.status_code == 200, trainer.text
    assert _ids(trainer.json()["assigned_horses"]) == ["kept"]


def test_an_owner_approving_a_provider_is_not_offered_it(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    response = client.get("/api/me/client-requests", headers=_headers(OWNER, "horse_owner"))
    assert response.status_code == 200, response.text
    assert _ids(response.json()["horses"]) == ["kept"]


def test_the_message_picker_leaves_it_out_but_a_message_about_it_still_finds_it(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    admin = _headers(ADMIN, "admin")
    response = client.get("/api/messages/recipient-contexts", headers=admin)
    assert response.status_code == 200, response.text
    assert _ids(response.json()["horses"]) == ["kept"]
    assert client.get("/api/messages/recipients?horse_id=dup", headers=admin).status_code == 200


def test_the_owner_portal_can_still_read_it_when_it_asks(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    owner = _headers(OWNER, "horse_owner")
    assert _ids(client.get("/api/owner-portal/horses", headers=owner).json()["items"]) == ["kept"]
    items = client.get("/api/owner-portal/horses?include_merged=true", headers=owner).json()["items"]
    assert {row["id"]: row.get("merged") for row in items} == {"kept": None, "dup": True}


def test_a_payer_for_the_merged_horse_is_not_offered_for_new_work(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.users.insert_one({"id": "ml_payer", "email": "ml_payer@example.test", "full_name": "Payer", "role": "parent", "barn_id": BARN,
                         "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult"})
    base = {"barn_id": BARN, "status": "active", "payer_user_id": "ml_payer", "version": 1, "accepted_version": 1,
            "source_reference": "agreement", "reviewed_terms": {}, "effective_from": "2026-01-01"}
    db.billing_responsibilities.insert_many([{**base, "id": "for-kept", "horse_id": "kept"},
                                             {**base, "id": "for-dup", "horse_id": "dup"}])
    rows = client.get("/api/invoices/payers", headers=_headers(ADMIN, "admin")).json()
    assert {row["payer_assignment_id"] for row in rows if row.get("payer_assignment_id")} == {"for-kept"}


def test_a_family_is_not_offered_a_merged_lesson_horse():
    from core import lesson_horse_choice
    assert lesson_horse_choice._current({"id": "kept", "status": "active"})
    assert not lesson_horse_choice._current({"id": "dup", "status": "active", "lifecycle_state": "merged"})


def test_lists_behind_their_own_gates_keep_the_filter():
    """These reads need a provider grant, a draft-invoice switch, an alert scope or an open visit to reach, so their
    filters are held here by source, as other guards in this suite are."""
    from pathlib import Path
    backend = Path(__file__).resolve().parents[1]
    assert '{**grant_horse_filter(grants), **NOT_MERGED}' in (backend / "routes/service_provider_center.py").read_text()
    assert '"deleted_at": None, **NOT_MERGED}' in (backend / "routes/billing.py").read_text()
    assert 'q: Dict[str, Any] = {"barn_id": barn_id, **NOT_MERGED}' in (backend / "routes/community_help.py").read_text()
    assert "if h not in on_roster and h not in merged]" in (backend / "core/care_group_visits.py").read_text()

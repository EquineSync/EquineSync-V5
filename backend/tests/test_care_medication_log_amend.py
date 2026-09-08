from __future__ import annotations

from datetime import datetime, timezone
import uuid

from core.auth import create_token


BARN_ID = "barn_med_amend"


def _iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _headers(db, *, user_id: str, role: str):
    db.users.insert_one(
        {
            "id": user_id,
            "email": f"{user_id}@example.test",
            "full_name": user_id.replace("_", " ").title(),
            "role": role,
            "barn_id": BARN_ID,
            "email_verified": True,
            "account_status": "active",
            "role_status": "active",
            "created_at": _iso(),
        }
    )
    return {"Authorization": f"Bearer {create_token(user_id, role, BARN_ID)}"}


def _seed_horse(db):
    horse_id = f"med_horse_{uuid.uuid4().hex}"
    db.horses.insert_one(
        {
            "id": horse_id,
            "barn_id": BARN_ID,
            "name": "Medication Amend Horse",
            "status": "active",
            "created_at": _iso(),
        }
    )
    return horse_id


def _seed_medication(db, *, horse_id: str):
    med_id = f"med_{uuid.uuid4().hex}"
    db.medications.insert_one(
        {
            "id": med_id,
            "barn_id": BARN_ID,
            "horse_id": horse_id,
            "name": "Bute",
            "dosage": "1g",
            "frequency": "daily",
            "created_at": _iso(),
        }
    )
    return med_id


def _seed_medication_log(db, *, med_id: str, author_id: str, status: str = "scheduled"):
    log_id = f"med_log_{uuid.uuid4().hex}"
    db.medication_logs.insert_one(
        {
            "id": log_id,
            "barn_id": BARN_ID,
            "medication_id": med_id,
            "scheduled_time": "2026-09-02T08:00:00+00:00",
            "status": status,
            "notes": "original",
            "completed_by": author_id,
            "completed_at": _iso(),
        }
    )
    return log_id


def test_medication_create_rejects_free_text_dosage(client, app_database):
    admin_headers = _headers(app_database, user_id="med_admin", role="admin")
    horse_id = _seed_horse(app_database)

    rejected = client.post(
        "/api/medications",
        headers=admin_headers,
        json={
            "horse_id": horse_id,
            "name": "Bute",
            "dosage": "as needed",
            "frequency": "daily",
        },
    )
    accepted = client.post(
        "/api/medications",
        headers=admin_headers,
        json={
            "horse_id": horse_id,
            "name": "Banamine",
            "dosage": "500 mg",
            "frequency": "daily",
        },
    )

    assert rejected.status_code == 422
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["dosage"] == "500 mg"


def test_author_can_amend_medication_log_with_audit(client, app_database):
    author_headers = _headers(app_database, user_id="med_author", role="groom")
    horse_id = _seed_horse(app_database)
    med_id = _seed_medication(app_database, horse_id=horse_id)
    log_id = _seed_medication_log(app_database, med_id=med_id, author_id="med_author")

    response = client.patch(
        f"/api/medication-logs/{log_id}",
        headers=author_headers,
        json={"status": "given", "notes": "given after breakfast"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "given"
    assert body["notes"] == "given after breakfast"
    assert body["amended_by_user_id"] == "med_author"
    audit = app_database.horse_ledger_audit.find_one(
        {"horse_id": horse_id, "section": "medication_logs", "action": "updated"},
        {"_id": 0},
    )
    assert audit is not None
    assert audit["actor_user_id"] == "med_author"
    assert "medication_logs.status" in audit["field_paths"]
    assert "given after breakfast" not in str(audit)


def test_non_author_staff_cannot_amend_medication_log(client, app_database):
    _headers(app_database, user_id="med_author", role="groom")
    other_headers = _headers(app_database, user_id="med_other", role="trainer")
    horse_id = _seed_horse(app_database)
    med_id = _seed_medication(app_database, horse_id=horse_id)
    log_id = _seed_medication_log(app_database, med_id=med_id, author_id="med_author")

    response = client.patch(
        f"/api/medication-logs/{log_id}",
        headers=other_headers,
        json={"status": "missed"},
    )

    assert response.status_code == 403
    assert app_database.medication_logs.find_one({"id": log_id})["status"] == "scheduled"


def test_manager_can_void_medication_log_with_audit(client, app_database):
    _headers(app_database, user_id="med_author", role="groom")
    manager_headers = _headers(app_database, user_id="med_manager", role="barn_manager")
    horse_id = _seed_horse(app_database)
    med_id = _seed_medication(app_database, horse_id=horse_id)
    log_id = _seed_medication_log(app_database, med_id=med_id, author_id="med_author")

    response = client.post(
        f"/api/medication-logs/{log_id}/void",
        headers=manager_headers,
        json={"reason": "duplicate entry"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "voided"
    assert body["void_reason"] == "duplicate entry"
    audit = app_database.horse_ledger_audit.find_one(
        {"horse_id": horse_id, "section": "medication_logs", "action": "voided"},
        {"_id": 0},
    )
    assert audit is not None
    assert audit["actor_user_id"] == "med_manager"
    assert "duplicate entry" not in str(audit)


def test_medication_log_status_guard_rejects_terminal_reversion(client, app_database):
    admin_headers = _headers(app_database, user_id="med_admin", role="admin")
    horse_id = _seed_horse(app_database)
    med_id = _seed_medication(app_database, horse_id=horse_id)
    log_id = _seed_medication_log(
        app_database,
        med_id=med_id,
        author_id="med_admin",
        status="completed",
    )

    response = client.patch(
        f"/api/medication-logs/{log_id}",
        headers=admin_headers,
        json={"status": "scheduled"},
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "Terminal medication logs cannot return to active status"
    assert app_database.medication_logs.find_one({"id": log_id})["status"] == "completed"

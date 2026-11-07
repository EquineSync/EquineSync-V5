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
        json={"status": "given", "notes": "given after breakfast", "reason": "logged late"},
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
        json={"status": "missed", "reason": "not this person's record"},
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
        json={"status": "scheduled", "reason": "reopening"},
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "Terminal medication logs cannot return to active status"
    assert app_database.medication_logs.find_one({"id": log_id})["status"] == "completed"


# --- FF-10-R003: a correction keeps what was first written ---------------------------------------

def _seeded(app_database, *, user_id="med_manager", role="barn_manager", **log):
    headers = _headers(app_database, user_id=user_id, role=role)
    horse_id = _seed_horse(app_database)
    med_id = _seed_medication(app_database, horse_id=horse_id)
    log_id = _seed_medication_log(app_database, med_id=med_id, author_id=user_id, **log)
    return headers, horse_id, med_id, log_id


def test_a_correction_keeps_the_original_and_says_why(client, app_database):
    headers, _, _, log_id = _seeded(app_database)
    app_database.medication_logs.update_one({"id": log_id}, {"$set": {"notes": "wrong horse's note"}})

    response = client.patch(f"/api/medication-logs/{log_id}", headers=headers,
                            json={"notes": "right note", "reason": "typed on the wrong horse"})

    assert response.status_code == 200, response.text
    assert response.json()["notes"] == "right note"
    [entry] = app_database.medication_logs.find_one({"id": log_id})["corrections"]
    assert (entry["action"], entry["reason"], entry["by_user_id"]) == ("corrected", "typed on the wrong horse", "med_manager")
    assert entry["before"] == {"notes": "wrong horse's note"} and entry["after"] == {"notes": "right note"}


def test_each_correction_is_added_and_none_is_rewritten(client, app_database):
    headers, _, _, log_id = _seeded(app_database)
    for text, why in (("first", "one"), ("second", "two")):
        assert client.patch(f"/api/medication-logs/{log_id}", headers=headers, json={"notes": text, "reason": why}).status_code == 200
    entries = app_database.medication_logs.find_one({"id": log_id})["corrections"]
    assert [(e["before"].get("notes"), e["after"]["notes"], e["reason"]) for e in entries] == [("original", "first", "one"), ("first", "second", "two")]


def test_a_correction_needs_a_reason_and_a_blank_one_changes_nothing(client, app_database):
    headers, _, _, log_id = _seeded(app_database)
    for body in ({"notes": "x"}, {"notes": "x", "reason": "   "}):
        response = client.patch(f"/api/medication-logs/{log_id}", headers=headers, json=body)
        assert response.status_code == 422
    row = app_database.medication_logs.find_one({"id": log_id})
    assert row.get("notes") != "x" and "corrections" not in row


def test_a_void_needs_a_reason_and_keeps_the_status_it_replaced(client, app_database):
    headers, _, _, log_id = _seeded(app_database, status="given")
    assert client.post(f"/api/medication-logs/{log_id}/void", headers=headers, json={}).status_code == 422
    assert app_database.medication_logs.find_one({"id": log_id})["status"] == "given"

    assert client.post(f"/api/medication-logs/{log_id}/void", headers=headers, json={"reason": "duplicate entry"}).status_code == 200
    [entry] = app_database.medication_logs.find_one({"id": log_id})["corrections"]
    assert (entry["action"], entry["before"], entry["after"]) == ("voided", {"status": "given"}, {"status": "voided"})


def test_voiding_twice_adds_nothing_and_needs_no_second_reason(client, app_database):
    headers, _, _, log_id = _seeded(app_database, status="given")
    assert client.post(f"/api/medication-logs/{log_id}/void", headers=headers, json={"reason": "duplicate entry"}).status_code == 200
    again = client.post(f"/api/medication-logs/{log_id}/void", headers=headers, json={})
    assert again.status_code == 200 and again.json()["status"] == "voided"
    assert len(app_database.medication_logs.find_one({"id": log_id})["corrections"]) == 1


def test_a_correction_made_against_a_stale_read_is_refused(client, app_database, monkeypatch):
    """Someone else corrects it between this route's read and its write: "before" would already be untrue."""
    from routes import care
    headers, _, _, log_id = _seeded(app_database)
    real = care.classify_schedule_conflict

    def another_correction_lands_first(**kwargs):
        app_database.medication_logs.update_one({"id": log_id}, {"$set": {"amended_at": "2026-11-07T00:00:00+00:00", "notes": "theirs"}})
        return real(**kwargs)

    monkeypatch.setattr(care, "classify_schedule_conflict", another_correction_lands_first)
    response = client.patch(f"/api/medication-logs/{log_id}", headers=headers,
                            json={"scheduled_time": "2026-09-02T09:00:00+00:00", "reason": "moved"})

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "medication_log_changed"
    row = app_database.medication_logs.find_one({"id": log_id})
    assert row["notes"] == "theirs" and row["scheduled_time"] == "2026-09-02T08:00:00+00:00" and "corrections" not in row


def test_a_void_made_against_a_stale_read_is_refused_and_leaves_no_audit(client, app_database, monkeypatch):
    from routes import care
    headers, horse_id, _, log_id = _seeded(app_database, status="given")
    real = care.is_provider_user

    def another_correction_lands_first(user):
        app_database.medication_logs.update_one({"id": log_id}, {"$set": {"amended_at": uuid.uuid4().hex}})
        return real(user)

    monkeypatch.setattr(care, "is_provider_user", another_correction_lands_first)
    response = client.post(f"/api/medication-logs/{log_id}/void", headers=headers, json={"reason": "duplicate entry"})

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "medication_log_changed"
    assert app_database.medication_logs.find_one({"id": log_id})["status"] == "given"
    assert app_database.horse_ledger_audit.count_documents({"horse_id": horse_id, "action": "voided"}) == 0


def test_moving_off_an_accepted_conflict_keeps_that_it_was_accepted(client, app_database):
    headers, _, _, log_id = _seeded(app_database)
    app_database.medication_logs.update_one({"id": log_id}, {"$set": {"schedule_conflict_state": "override_accepted",
                                                                      "schedule_conflict_details": {"state": "override_accepted"}}})

    response = client.patch(f"/api/medication-logs/{log_id}", headers=headers,
                            json={"scheduled_time": "2026-09-02T13:00:00+00:00", "reason": "moved clear of the overlap"})

    assert response.status_code == 200, response.text
    assert "schedule_conflict_state" not in response.json()
    [entry] = app_database.medication_logs.find_one({"id": log_id})["corrections"]
    assert entry["before"]["schedule_conflict_state"] == "override_accepted"
    assert entry["after"]["schedule_conflict_state"] is None


def test_a_note_too_long_to_keep_twice_is_refused(client, app_database):
    headers, _, _, log_id = _seeded(app_database)
    response = client.patch(f"/api/medication-logs/{log_id}", headers=headers, json={"notes": "x" * 5001, "reason": "too long"})
    assert response.status_code == 422
    assert "corrections" not in app_database.medication_logs.find_one({"id": log_id})


def test_a_longer_note_already_on_the_record_can_still_be_corrected(client, app_database):
    headers, _, _, log_id = _seeded(app_database)
    app_database.medication_logs.update_one({"id": log_id}, {"$set": {"notes": "x" * 6000}})
    fixed = "y" + "x" * 5999
    response = client.patch(f"/api/medication-logs/{log_id}", headers=headers, json={"notes": fixed, "reason": "one word was wrong"})
    assert response.status_code == 200, response.text
    assert app_database.medication_logs.find_one({"id": log_id})["notes"] == fixed


def test_a_clear_move_records_nothing_about_a_conflict_that_never_was(client, app_database):
    headers, _, _, log_id = _seeded(app_database)
    assert client.patch(f"/api/medication-logs/{log_id}", headers=headers,
                        json={"scheduled_time": "2026-09-02T13:00:00+00:00", "reason": "moved"}).status_code == 200
    [entry] = app_database.medication_logs.find_one({"id": log_id})["corrections"]
    assert list(entry["after"]) == ["scheduled_time"]


def _owned(app_database, headers, horse_id, log_id):
    owner = _headers(app_database, user_id="med_owner", role="horse_owner")
    app_database.horses.update_one({"id": horse_id}, {"$set": {"owner_id": "med_owner"}})
    app_database.medication_logs.update_one({"id": log_id}, {"$set": {"notes": "first words"}})
    return owner


def test_the_owner_sees_how_a_record_changed(client, app_database):
    """Founder, 31 Oct 2026: everything about the owner's horse's care is visible to them (FD-28)."""
    headers, horse_id, med_id, log_id = _seeded(app_database)
    owner = _owned(app_database, headers, horse_id, log_id)
    assert client.patch(f"/api/medication-logs/{log_id}", headers=headers, json={"notes": "corrected", "reason": "wrong words"}).status_code == 200

    rows = client.get("/api/medication-logs", headers=owner, params={"medication_id": med_id})

    assert rows.status_code == 200 and [r["id"] for r in rows.json()] == [log_id]
    [entry] = rows.json()[0]["corrections"]
    assert (entry["reason"], entry["before"]) == ("wrong words", {"notes": "first words"})


def test_a_rider_reads_the_record_as_it_stands(client, app_database):
    """The founder's rule names the owner: riding or leasing a horse doesn't make someone one."""
    headers, horse_id, med_id, log_id = _seeded(app_database)
    rider = _headers(app_database, user_id="med_rider", role="rider")
    app_database.horses.update_one({"id": horse_id}, {"$set": {"owner_id": "someone_else", "rider_user_ids": ["med_rider"]}})
    assert client.patch(f"/api/medication-logs/{log_id}", headers=headers, json={"notes": "corrected", "reason": "wrong words"}).status_code == 200

    rows = client.get("/api/medication-logs", headers=rider, params={"medication_id": med_id})

    assert rows.status_code == 200 and [r["notes"] for r in rows.json()] == ["corrected"]
    assert "corrections" not in rows.json()[0] and "wrong words" not in rows.text


def test_barn_staff_read_the_corrections(client, app_database):
    headers, _, med_id, log_id = _seeded(app_database)
    assert client.patch(f"/api/medication-logs/{log_id}", headers=headers, json={"notes": "corrected", "reason": "wrong words"}).status_code == 200
    rows = client.get("/api/medication-logs", headers=headers, params={"medication_id": med_id}).json()
    assert rows[0]["corrections"][0]["reason"] == "wrong words"

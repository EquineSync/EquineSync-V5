"""Normal JWT and isolated loopback-Mongo substitution authority regressions.

These cases exercise current lesson actions only. No messages, providers,
payments or model calls are made, and original family cases remain separate.
"""
from copy import deepcopy

import pytest

from core.auth import create_token
from core.minor_safety import (
    AUTHORITY_SCOPE_LESSON_PARTICIPATION,
    WORKFLOW_LESSON_READY,
    student_workflow_scope,
)

BARN = "lesson_substitution_guard_fixture"


def seed(db, *, authority="valid"):
    db.barns.insert_one({"id": BARN, "status": "active"})
    db.users.insert_many([
        {"id": uid, "barn_id": BARN, "role": role, "full_name": uid,
         "email": f"{uid}@example.invalid", "email_verified": True,
         "account_status": "active", "role_status": "active"}
        for uid, role in (("trainer", "trainer"), ("guardian", "parent"), ("owner", "horse_owner"))
    ])
    db.student_profiles.insert_many([
        {"id": "adult-student", "barn_id": BARN, "minor_status": "adult"},
        {"id": "minor-student", "barn_id": BARN,
         "minor_status": "unknown" if authority == "unknown_age" else "minor_13_to_17"},
    ])
    db.riders.insert_many([
        {"id": "adult", "barn_id": BARN, "full_name": "Adult rider", "student_profile_id": "adult-student"},
        {"id": "minor", "barn_id": BARN, "full_name": "Minor rider", "student_profile_id": "minor-student"},
        {"id": "other-barn", "barn_id": "elsewhere", "full_name": "Other barn rider"},
    ])
    db.horses.insert_one({"id": "horse", "barn_id": BARN, "name": "Synthetic horse"})
    if authority != "missing_guardian":
        link = {"id": "link", "barn_id": BARN, "student_profile_id": "minor-student",
                "guardian_user_id": "guardian", "status": "active", "version": 1,
                "authority_scopes": [AUTHORITY_SCOPE_LESSON_PARTICIPATION]}
        if authority in {"pending", "revoked"}:
            link["status"] = authority
        if authority == "wrong_function":
            link["authority_scopes"] = ["MEDIA_RELEASE"]
        if authority == "expired":
            link["expires_at"] = "2020-01-01T00:00:00Z"
        if authority == "other_barn_guardian":
            link["barn_id"] = "elsewhere"
        db.guardian_links.insert_one(link)
    if authority != "missing_consent":
        db.guardian_workflow_consents.insert_one({
            "id": "consent", "barn_id": "elsewhere" if authority == "other_barn_consent" else BARN, "student_profile_id": "minor-student",
            "guardian_user_id": "guardian", "workflow": WORKFLOW_LESSON_READY,
            "scope_reference": student_workflow_scope("minor-student", WORKFLOW_LESSON_READY),
            "policy_version": "old-policy" if authority == "wrong_policy" else "lesson-ready-v1",
            "status": "revoked" if authority == "revoked_consent" else "granted", "version": 1,
        })


def headers(uid="trainer", role="trainer"):
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


def create(client, rider="adult"):
    response = client.post("/api/lessons", headers=headers(), json={
        "rider_id": rider, "start_time": "2026-11-02T17:00:00-06:00", "duration_min": 45,
    })
    assert response.status_code == 200, response.text
    return response.json()


def substitute(client, identity, **payload):
    return client.post(f"/api/lessons/{identity}/substitute", headers=headers(),
                       json={"reason": "Current scoped substitution review", **payload})


@pytest.mark.parametrize("authority", ["missing_guardian", "pending", "revoked", "wrong_function",
    "expired", "missing_consent", "revoked_consent", "wrong_policy", "unknown_age",
    "other_barn_guardian", "other_barn_consent"])
def test_substitute_minor_uses_same_readiness_boundary_as_create(client, isolated_app_database, authority):
    db = isolated_app_database; seed(db, authority=authority)
    original = create(client)
    blocked_create = client.post("/api/lessons", headers=headers(), json={
        "rider_id": "minor", "start_time": "2026-11-02T17:00:00-06:00"})
    assert blocked_create.status_code == 409, blocked_create.text
    before = db.lessons.find_one({"id": original["id"]}, {"_id": 0})
    events = db.lesson_training_events.count_documents({})
    response = substitute(client, original["id"], substitute_rider_id="minor")
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "STUDENT_WORKFLOW_BLOCKED"
    assert db.lessons.find_one({"id": original["id"]}, {"_id": 0}) == before
    assert db.lesson_training_events.count_documents({}) == events


def test_current_minor_guard_is_recorded_separately_from_original_assignment(client, isolated_app_database):
    db = isolated_app_database; seed(db)
    original = create(client)
    response = substitute(client, original["id"], substitute_rider_id="minor")
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved["rider_id"] == original["rider_id"] == "adult"
    assert saved["guardian_guard_state_token"] == original["guardian_guard_state_token"]
    assert saved["substitute_rider_id"] == "minor"
    assert saved["substitution_guardian_guard_scope_reference"] == student_workflow_scope("minor-student", WORKFLOW_LESSON_READY)
    assert saved["substitution_guardian_guard_policy_version"] == "lesson-ready-v1"
    assert saved["substitution_guardian_guard_state_token"] != original["guardian_guard_state_token"]
    assert db.lesson_training_events.count_documents({"event_type": "lesson.substituted"}) == 1


@pytest.mark.parametrize("change", [{"substitute_horse_id": "horse"}, {"substitute_trainer_id": "trainer"}])
def test_later_substitution_rechecks_retained_replacement_after_guardian_revocation(client, isolated_app_database, change):
    db = isolated_app_database; seed(db)
    original = create(client)
    assert substitute(client, original["id"], substitute_rider_id="minor").status_code == 200
    db.guardian_links.update_one({"id": "link"}, {"$set": {"status": "revoked", "version": 2}})
    before = db.lessons.find_one({"id": original["id"]}, {"_id": 0})
    response = substitute(client, original["id"], **change)
    assert response.status_code == 409, response.text
    assert db.lessons.find_one({"id": original["id"]}, {"_id": 0}) == before


def test_stale_review_token_cannot_authorize_a_new_minor_assignment(client, isolated_app_database):
    db = isolated_app_database; seed(db)
    original = create(client)
    response = substitute(client, original["id"], substitute_rider_id="minor",
                          guardian_state_token=original["guardian_guard_state_token"])
    assert response.status_code == 409, response.text
    assert not db.lessons.find_one({"id": original["id"]}).get("substitute_rider_id")


def test_adult_substitution_stays_supported_without_new_guardian_consent(client, isolated_app_database):
    db = isolated_app_database; seed(db, authority="missing_guardian")
    original = create(client)
    response = substitute(client, original["id"], substitute_rider_id="adult", substitute_horse_id="horse")
    assert response.status_code == 200, response.text


def test_substitution_role_and_subject_fences_stay_enforced(client, isolated_app_database):
    db = isolated_app_database; seed(db)
    original = create(client)
    before = deepcopy(db.lessons.find_one({"id": original["id"]}, {"_id": 0}))
    assert substitute(client, original["id"], substitute_rider_id="other-barn").status_code == 404
    response = client.post(f"/api/lessons/{original['id']}/substitute", headers=headers("owner", "horse_owner"),
                           json={"substitute_rider_id": "minor", "reason": "Not authorized"})
    assert response.status_code == 403, response.text
    assert db.lessons.find_one({"id": original["id"]}, {"_id": 0}) == before


@pytest.mark.parametrize("target", ["missing", "rider_deleted", "rider_archived", "rider_inactive", "student_deleted"])
def test_unavailable_participant_cannot_become_a_substitute(client, isolated_app_database, target):
    db = isolated_app_database; seed(db)
    original = create(client)
    if target == "missing":
        db.riders.delete_one({"id": "minor"})
    elif target == "rider_deleted":
        db.riders.update_one({"id": "minor"}, {"$set": {"deleted_at": "2026-10-18T00:00:00Z"}})
    elif target == "rider_archived":
        db.riders.update_one({"id": "minor"}, {"$set": {"archived_at": "2026-10-18T00:00:00Z"}})
    elif target == "rider_inactive":
        db.riders.update_one({"id": "minor"}, {"$set": {"status": "inactive"}})
    else:
        db.student_profiles.update_one({"id": "minor-student"}, {"$set": {"deleted_at": "2026-10-18T00:00:00Z"}})
    before = db.lessons.find_one({"id": original["id"]}, {"_id": 0})
    response = substitute(client, original["id"], substitute_rider_id="minor")
    assert response.status_code in (404, 409), response.text
    assert db.lessons.find_one({"id": original["id"]}, {"_id": 0}) == before
    assert db.lesson_training_events.count_documents({"event_type": "lesson.substituted"}) == 0


def test_registered_editor_uses_same_guard_and_does_not_certify_a_held_change(client, isolated_app_database):
    from core.editor_commands import COLLECTION
    db = isolated_app_database; seed(db, authority="missing_guardian")
    original = create(client)
    source = client.get("/api/editor-sources/lesson_action", headers=headers(),
                        params={"subject_id": original["id"] + ":substitute", "record_id": original["id"]})
    assert source.status_code == 200, source.text
    payload = {"request_id": "substitution-guardian-held-001", "base_version": source.json()["source_version"],
               "context": {"subject_id": original["id"] + ":substitute", "record_id": original["id"], "source_version": "everyday-editor:v1"},
               "data": {"target_id": original["id"], "payload": {"substitute_rider_id": "minor", "reason": "Current review"}}}
    response = client.post("/api/editor-commands/lesson_action/substitute", headers=headers(), json=payload)
    assert response.status_code == 409, response.text
    assert not db.lessons.find_one({"id": original["id"]}).get("substitute_rider_id")
    receipt = db[COLLECTION].find_one({"request_id": payload["request_id"]})
    assert not receipt or receipt["state"] != "completed"
    assert db.lesson_training_events.count_documents({"event_type": "lesson.substituted"}) == 0


def test_registered_editor_replay_is_once_and_next_change_rechecks_current_authority(client, isolated_app_database):
    db = isolated_app_database; seed(db)
    original = create(client)
    params = {"subject_id": original["id"] + ":substitute", "record_id": original["id"]}
    source = client.get("/api/editor-sources/lesson_action", headers=headers(), params=params)
    assert source.status_code == 200, source.text
    payload = {"request_id": "substitution-guardian-once-001", "base_version": source.json()["source_version"],
               "context": {**params, "source_version": "everyday-editor:v1"},
               "data": {"target_id": original["id"], "payload": {"substitute_rider_id": "minor", "reason": "Current review"}}}
    path = "/api/editor-commands/lesson_action/substitute"
    first = client.post(path, headers=headers(), json=payload)
    assert first.status_code == 200 and first.json()["state"] == "completed", first.text
    saved = db.lessons.find_one({"id": original["id"]}, {"_id": 0})
    repeated = client.post(path, headers=headers(), json=payload)
    assert repeated.status_code == 200 and repeated.json() == first.json(), repeated.text
    assert db.lessons.find_one({"id": original["id"]}, {"_id": 0}) == saved
    assert db.lesson_training_events.count_documents({"event_type": "lesson.substituted"}) == 1

    fresh = client.get("/api/editor-sources/lesson_action", headers=headers(), params=params)
    assert fresh.status_code == 200, fresh.text
    # Lesson source bytes remain unchanged while current consent is revoked.
    db.guardian_workflow_consents.update_one({"id": "consent"}, {"$set": {"status": "revoked", "version": 2}})
    payload.update(request_id="substitution-guardian-next-002", base_version=fresh.json()["source_version"])
    payload["data"]["payload"] = {"substitute_horse_id": "horse", "reason": "Changed horse review"}
    held = client.post(path, headers=headers(), json=payload)
    assert held.status_code == 409, held.text
    assert db.lessons.find_one({"id": original["id"]}, {"_id": 0}) == saved
    assert db.lesson_training_events.count_documents({"event_type": "lesson.substituted"}) == 1


@pytest.mark.parametrize("subject", ["rider", "horse"])
def test_current_stop_on_retained_replacement_blocks_trainer_only_change(client, isolated_app_database, subject):
    db = isolated_app_database; seed(db)
    original = create(client)
    assert substitute(client, original["id"], substitute_rider_id="minor", substitute_horse_id="horse").status_code == 200
    db.safety_stops.insert_one({"id": "current-stop", "barn_id": BARN,
        "subject_id": "minor" if subject == "rider" else "horse", "subject_type": subject, "status": "active"})
    before = db.lessons.find_one({"id": original["id"]}, {"_id": 0})
    events = db.lesson_training_events.count_documents({})
    response = substitute(client, original["id"], substitute_trainer_id="trainer")
    assert response.status_code == 409, response.text
    assert db.lessons.find_one({"id": original["id"]}, {"_id": 0}) == before
    assert db.lesson_training_events.count_documents({}) == events


def test_concurrent_substitutions_bind_replacement_source_even_with_same_timestamp(client, isolated_app_database, monkeypatch):
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime, timezone
    from motor.motor_asyncio import AsyncIOMotorCollection
    from routes import operations
    db = isolated_app_database; seed(db)
    monkeypatch.setattr(operations, "_now_utc", lambda: datetime(2026, 11, 2, 12, tzinfo=timezone.utc))
    original = create(client)
    assert substitute(client, original["id"], substitute_horse_id="horse").status_code == 200
    db.horses.insert_many([{"id": hid, "barn_id": BARN, "name": hid} for hid in ["horse-two", "horse-three"]])
    prior_events = db.lesson_training_events.count_documents({})
    read = AsyncIOMotorCollection.find_one
    release = asyncio.Event()
    count = [0]
    async def same_source(self, query, *args, **kwargs):
        row = await read(self, query, *args, **kwargs)
        if self.name == "lessons" and query.get("id") == original["id"] and count[0] < 2:
            count[0] += 1
            if count[0] == 2:
                release.set()
            await asyncio.wait_for(release.wait(), timeout=5)
        return row
    monkeypatch.setattr(AsyncIOMotorCollection, "find_one", same_source)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda hid: substitute(client, original["id"], substitute_horse_id=hid), ["horse-two", "horse-three"]))
    assert count[0] == 2
    assert sorted(response.status_code for response in responses) == [200, 409], [response.text for response in responses]
    assert db.lesson_training_events.count_documents({}) == prior_events + 1

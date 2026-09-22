"""G1 A16 (V5F-073): a trainer or manager raises a safety stop from a lesson;
the lesson ends now, the subject is blocked from later lessons by the existing
enforcement, and only a manager lifts the stop, with a reason. In-process."""
from __future__ import annotations

from core.auth import create_token

BARN = "barn_a16"


def _headers(user_id: str, role: str):
    return {"Authorization": f"Bearer {create_token(user_id, role, BARN)}"}


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "A16 Barn", "status": "active"})
    for uid, role, name in (("a16_admin", "admin", "Ada Admin"), ("a16_trainer", "trainer", "Tess Trainer"), ("a16_groom", "groom", "Gus Groom")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": name, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    db.riders.insert_one({"id": "rider_a16", "barn_id": BARN, "full_name": "Riley Rider", "status": "active", "minor_status": "adult"})
    db.horses.insert_one({"id": "horse_a16", "barn_id": BARN, "name": "Comet", "status": "active"})


def _lesson(client, headers, start="2026-10-01T10:00:00"):
    return client.post("/api/lessons", headers=headers, json={"rider_id": "rider_a16", "horse_id": "horse_a16", "start_time": start, "duration_min": 45})


def test_trainer_raises_a_stop_and_only_a_manager_lifts_it(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    admin, trainer, groom = _headers("a16_admin", "admin"), _headers("a16_trainer", "trainer"), _headers("a16_groom", "groom")
    lesson = _lesson(client, admin)
    assert lesson.status_code == 200, lesson.text
    lid = lesson.json()["id"]

    # a groom may not raise one; a reason is required; the subject must be on the lesson
    assert client.post(f"/api/lessons/{lid}/safety-stop", headers=groom, json={"subject": "horse", "reason": "spooked"}).status_code == 403
    assert client.post(f"/api/lessons/{lid}/safety-stop", headers=trainer, json={"subject": "horse", "reason": "  "}).status_code == 422
    assert client.post(f"/api/lessons/{lid}/safety-stop", headers=trainer, json={"subject": "arena", "reason": "x"}).status_code == 422

    raised = client.post(f"/api/lessons/{lid}/safety-stop", headers=trainer, json={"subject": "horse", "reason": "Bolted at the gate twice; vet check before any rider goes up."})
    assert raised.status_code == 200, raised.text
    stop = raised.json()
    assert stop["status"] == "active" and stop["subject_id"] == "horse_a16" and stop["subject_name"] == "Comet" and stop["raised_by_name"] == "Tess Trainer"

    # the lesson ended now, with the stop as its reason
    row = db.lessons.find_one({"id": lid})
    assert row["cancelled"] is True and row["safety_stop"] is True and row["safety_stop_id"] == stop["id"] and row["cancel_reason"].startswith("Safety stop:")
    assert db.lesson_training_events.count_documents({"record_id": lid, "event_type": "lesson.safety_stop"}) == 1
    assert db.audit_log.count_documents({"action": "safety_stop.raised", "resource_id": stop["id"]}) == 1

    # a second stop on the same subject is refused while one is active
    assert client.post(f"/api/lessons/{lid}/safety-stop", headers=trainer, json={"subject": "horse", "reason": "again"}).status_code == 409

    # the existing enforcement now refuses a new lesson on that horse (server-side 409)
    blocked = _lesson(client, admin, start="2026-10-02T10:00:00")
    assert blocked.status_code == 409 and "Safety Stop" in blocked.json()["detail"]

    # everyone on staff sees the active stop; a trainer may not lift it
    listed = client.get("/api/safety-stops", headers=trainer)
    assert listed.status_code == 200 and [s["id"] for s in listed.json()] == [stop["id"]]
    assert client.post(f"/api/safety-stops/{stop['id']}/lift", headers=trainer, json={"reason": "fine now"}).status_code == 403
    assert client.post(f"/api/safety-stops/{stop['id']}/lift", headers=admin, json={"reason": ""}).status_code == 422

    lifted = client.post(f"/api/safety-stops/{stop['id']}/lift", headers=admin, json={"reason": "Vet cleared him on 2 Oct."})
    assert lifted.status_code == 200, lifted.text
    assert lifted.json()["status"] == "lifted" and lifted.json()["lifted_by_name"] == "Ada Admin"
    assert client.get("/api/safety-stops", headers=trainer).json() == []
    assert client.get("/api/safety-stops?status=all", headers=trainer).json()[0]["status"] == "lifted"
    assert client.post(f"/api/safety-stops/{stop['id']}/lift", headers=admin, json={"reason": "twice"}).status_code == 409
    assert db.audit_log.count_documents({"action": "safety_stop.lifted", "resource_id": stop["id"]}) == 1

    # and the horse may be scheduled again
    assert _lesson(client, admin, start="2026-10-03T10:00:00").status_code == 200


def test_a_stop_on_the_rider_blocks_the_rider_not_the_horse(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    admin = _headers("a16_admin", "admin")
    db.riders.insert_one({"id": "rider_other", "barn_id": BARN, "full_name": "Other Rider", "status": "active", "minor_status": "adult"})
    lid = _lesson(client, admin).json()["id"]
    assert client.post(f"/api/lessons/{lid}/safety-stop", headers=admin, json={"subject": "rider", "reason": "Concussion protocol."}).status_code == 200
    assert _lesson(client, admin, start="2026-10-02T10:00:00").status_code == 409
    other = client.post("/api/lessons", headers=admin, json={"rider_id": "rider_other", "horse_id": "horse_a16", "start_time": "2026-10-02T11:00:00", "duration_min": 45})
    assert other.status_code == 200, other.text

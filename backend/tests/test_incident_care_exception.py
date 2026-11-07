"""FF-41-R002: an incident links the session it stopped and the care it interrupted. That care closes as not done, with a
reason and what was done instead, and it can't be recorded as done or change a plan. Real app and MongoDB."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from core.auth import create_token

BARN = "barn_exception"
TIME = "2026-11-07T08:00:00+00:00"


def _iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _person(db, uid: str, role: str):
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "created_at": _iso()})
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


def _task(db, task_id="dose", category="medication", horse_id="h_one", **fields):
    db.tasks.insert_one({"id": task_id, "tenant_id": "default", "barn_id": BARN, "title": "Bute", "category": category,
                         "status": "scheduled", "scheduled_at": TIME, "linked_horse_ids": [horse_id], "priority": "normal",
                         "created_at": _iso(), "updated_at": _iso(), **fields})


@pytest.fixture
def world(app_database):
    db = app_database
    db.barns.insert_one({"id": BARN, "name": "Exception Barn", "status": "active"})
    people = {"manager": _person(db, "exc_manager", "barn_manager"), "groom": _person(db, "exc_groom", "groom"),
              "owner": _person(db, "exc_owner", "horse_owner"), "removed": _person(db, "exc_removed", "barn_manager")}
    for horse_id, removed in (("h_one", []), ("h_two", []), ("h_fenced", ["exc_removed"])):
        db.horses.insert_one({"id": horse_id, "barn_id": BARN, "name": horse_id, "status": "active", "created_at": _iso(),
                              "owner_id": "exc_owner", "removed_custodian_user_ids": removed})
    db.incidents.insert_one({"id": "inc_one", "barn_id": BARN, "horse_id": "h_one", "type": "injury", "title": "Kicked",
                             "description": "Stopped the round", "severity": "moderate", "occurred_at": _iso(),
                             "status": "open", "reported_by": "Groom", "reported_by_user_id": "exc_groom",
                             "escalations": [], "created_at": _iso()})
    return db, people


def _except(client, who, incident="inc_one", **fields):
    return client.post(f"/api/incidents/{incident}/care-exceptions", headers=who,
                       json={"task_id": "dose", "reason": "Horse injured, vet called", **fields})


def test_interrupted_care_closes_as_not_done_with_its_reason(client, world):
    db, people = world
    _task(db)
    response = _except(client, people["groom"], substitute_action="Held the dose for the vet")
    assert response.status_code == 200, response.text
    assert db.tasks.find_one({"id": "dose"})["status"] == "skipped"
    completion = db.task_completions.find_one({"task_id": "dose"})
    assert completion["outcome"] == "skipped" and completion["payload_actual"]["reason"] == "Horse injured, vet called"
    entry = db.incidents.find_one({"id": "inc_one"})["care_exceptions"][0]
    assert entry["outcome"] == "not_done" and entry["task_id"] == "dose" and entry["completion_id"] == completion["id"]
    assert entry["substitute_action"] == "Held the dose for the vet" and entry["by_user_id"] == "exc_groom"


def test_nothing_in_the_request_can_record_the_care_as_done(client, world):
    db, people = world
    _task(db)
    response = _except(client, people["manager"], outcome="done", status="completed")
    assert response.status_code == 200, response.text
    assert db.task_completions.find_one({"task_id": "dose"})["outcome"] == "skipped"


def test_a_care_exception_changes_no_medication(client, world):
    db, people = world
    _task(db)
    db.medications.insert_one({"id": "med_one", "barn_id": BARN, "horse_id": "h_one", "name": "Bute", "dosage": "1g",
                               "frequency": "daily", "status": "active"})
    before = db.medications.find_one({"id": "med_one"})
    assert _except(client, people["manager"], substitute_action="Gave 2g instead").status_code == 200
    assert db.medications.find_one({"id": "med_one"}) == before


def test_a_retry_answers_what_it_recorded(client, world):
    db, people = world
    _task(db)
    first = _except(client, people["manager"])
    retry = _except(client, people["manager"], reason="Different words")
    assert first.status_code == retry.status_code == 200, (first.text, retry.text)
    assert retry.json()["duplicate"] is True
    assert retry.json()["care_exception"]["id"] == first.json()["care_exception"]["id"]
    assert len(db.incidents.find_one({"id": "inc_one"})["care_exceptions"]) == 1
    assert db.task_completions.count_documents({"task_id": "dose"}) == 1


@pytest.mark.parametrize("status", ["completed", "skipped", "cancelled"])
def test_care_already_recorded_isn_t_rewritten(client, world, status):
    db, people = world
    _task(db, status=status)
    assert _except(client, people["manager"]).status_code == 409
    assert db.task_completions.count_documents({"task_id": "dose"}) == 0
    assert "care_exceptions" not in db.incidents.find_one({"id": "inc_one"})


def test_a_task_for_another_horse_is_refused(client, world):
    db, people = world
    _task(db, horse_id="h_two")
    assert _except(client, people["manager"]).status_code == 409
    assert db.tasks.find_one({"id": "dose"})["status"] == "scheduled"


def test_a_turnout_task_is_left_to_the_turnout_board(client, world):
    db, people = world
    _task(db, category="turnout_out")
    assert _except(client, people["manager"]).status_code == 409
    assert db.tasks.find_one({"id": "dose"})["status"] == "scheduled"


def test_someone_removed_from_the_horse_can_t_touch_its_task(client, world):
    db, people = world
    _task(db, horse_id="h_fenced")
    db.incidents.insert_one({"id": "inc_none", "barn_id": BARN, "type": "facility", "title": "Gate", "description": "x",
                             "severity": "minor", "occurred_at": _iso(), "status": "open", "reported_by": "G",
                             "reported_by_user_id": "exc_groom", "escalations": [], "created_at": _iso()})
    response = _except(client, people["removed"], incident="inc_none")
    assert response.status_code == 404 and response.json()["detail"] == "Task not found"
    assert db.tasks.find_one({"id": "dose"})["status"] == "scheduled"


def test_only_barn_staff_record_a_care_exception(client, world):
    db, people = world
    _task(db)
    assert _except(client, people["owner"]).status_code == 403
    assert db.tasks.find_one({"id": "dose"})["status"] == "scheduled"


def test_a_resolved_incident_takes_no_exception(client, world):
    db, people = world
    _task(db)
    db.incidents.update_one({"id": "inc_one"}, {"$set": {"status": "resolved"}})
    assert _except(client, people["manager"]).status_code == 409


def test_a_blank_reason_is_refused(client, world):
    db, people = world
    _task(db)
    assert _except(client, people["manager"], reason="   ").status_code == 422
    assert db.tasks.find_one({"id": "dose"})["status"] == "scheduled"


def _lesson(db):
    db.lessons.insert_one({"id": "lesson_one", "barn_id": BARN, "horse_id": "h_one", "status": "scheduled",
                           "start_time": TIME})


def _report(client, who, **fields):
    return client.post("/api/incidents", headers=who, json={"horse_id": "h_one", "type": "injury", "title": "Fall",
                                                            "description": "Stopped the lesson", "occurred_at": _iso(),
                                                            **fields})


def test_an_incident_links_the_lesson_it_stopped_and_shows_its_stop(client, world):
    db, people = world
    _lesson(db)
    db.safety_stops.insert_one({"id": "stop_one", "barn_id": BARN, "lesson_id": "lesson_one", "subject_type": "horse",
                                "subject_id": "h_one", "reason": "Lame", "status": "active"})
    made = _report(client, people["manager"], lesson_id="lesson_one")
    assert made.status_code == 200, made.text
    assert made.json()["lesson_id"] == "lesson_one"
    read = client.get(f"/api/incidents/{made.json()['id']}", headers=people["manager"])
    assert [row["id"] for row in read.json()["safety_stops"]] == ["stop_one"]


def test_an_incident_can_t_link_a_lesson_from_another_barn(client, world):
    db, people = world
    db.lessons.insert_one({"id": "lesson_far", "barn_id": "another_barn", "horse_id": "h_x"})
    assert _report(client, people["manager"], lesson_id="lesson_far").status_code == 404


def test_the_owner_side_is_told_on_the_timeline(client, world):
    db, people = world
    _task(db)
    assert _except(client, people["manager"]).status_code == 200
    timeline = client.get("/api/horses/h_one/timeline", headers=people["owner"], params={"owner_view": True})
    assert timeline.status_code == 200, timeline.text
    assert [row["event_type"] for row in timeline.json()["items"]] == ["task.skipped"]

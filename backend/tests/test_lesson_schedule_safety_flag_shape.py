"""Scheduling-time safety check refuses malformed stored safety state.

Companion to the completion-time hold (test_lesson_completion_current_safety):
creating a lesson or training session must not treat a malformed
``safety_stop_active`` or ``suitability_status`` as "no stop".
"""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_sched_flag"
UNAVAILABLE = "Safety status is unavailable. Refresh the horse and rider records before scheduling."
STOP = "Safety Stop blocks lesson/training participation"
SENTINEL = "PRIVATE FLAG SENTINEL"


def _headers():
    return {"Authorization": f"Bearer {create_token('sched_admin', 'admin', BARN)}", "Content-Type": "application/json"}


def _seed(db, *, horse=None, rider=None):
    db.barns.insert_one({"id": BARN, "name": "Schedule Flag Barn", "status": "active"})
    db.users.insert_one({
        "id": "sched_admin", "email": "sched_admin@example.test", "full_name": "Schedule Admin",
        "role": "admin", "barn_id": BARN, "email_verified": True,
        "account_status": "active", "role_status": "active",
    })
    db.riders.insert_one({"id": "rider_flag", "barn_id": BARN, "full_name": "Flag Rider", "minor_status": "adult", **(rider or {})})
    db.horses.insert_one({"id": "horse_flag", "barn_id": BARN, "name": "Flag Horse", "status": "active", **(horse or {})})


def _lesson(client):
    return client.post("/api/lessons", headers=_headers(), json={
        "rider_id": "rider_flag", "horse_id": "horse_flag", "start_time": "2026-11-10T10:00:00Z",
    })


def _training(client):
    return client.post("/api/training", headers=_headers(), json={
        "horse_id": "horse_flag", "date": "2026-11-10T10:00:00Z", "discipline": "flatwork",
    })


MALFORMED = [
    {"safety_stop_active": "true"},
    {"safety_stop_active": "false"},
    {"safety_stop_active": ""},
    {"safety_stop_active": 1},
    {"safety_stop_active": 0},
    {"safety_stop_active": [True]},
    {"safety_stop_active": {"reason": SENTINEL}},
    {"suitability_status": 7},
    {"suitability_status": [SENTINEL]},
]


@pytest.mark.parametrize("fields", MALFORMED)
def test_malformed_horse_safety_state_refuses_lesson_and_training(client, isolated_app_database, fields):
    _seed(isolated_app_database, horse=fields)
    for response in (_lesson(client), _training(client)):
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == UNAVAILABLE
        assert SENTINEL not in response.text
    assert isolated_app_database.lessons.count_documents({"barn_id": BARN}) == 0
    assert isolated_app_database.training.count_documents({"barn_id": BARN}) == 0


@pytest.mark.parametrize("fields", MALFORMED)
def test_malformed_rider_safety_state_refuses_lesson(client, isolated_app_database, fields):
    _seed(isolated_app_database, rider=fields)
    response = _lesson(client)
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == UNAVAILABLE
    assert SENTINEL not in response.text
    assert isolated_app_database.lessons.count_documents({"barn_id": BARN}) == 0


@pytest.mark.parametrize("fields", [{}, {"safety_stop_active": None}, {"safety_stop_active": False},
                                    {"suitability_status": None}, {"suitability_status": "suitable"}],
                         ids=["absent", "null", "false", "suitability-null", "suitability-ok"])
def test_optional_safety_state_still_schedules(client, isolated_app_database, fields):
    _seed(isolated_app_database, horse=fields, rider=fields)
    lesson = _lesson(client)
    assert lesson.status_code == 200, lesson.text
    training = _training(client)
    assert training.status_code == 200, training.text


@pytest.mark.parametrize("fields", [{"safety_stop_active": True}, {"suitability_status": " Blocked "}])
def test_real_stop_still_reports_the_stop(client, isolated_app_database, fields):
    _seed(isolated_app_database, horse=fields)
    response = _lesson(client)
    assert response.status_code == 409
    assert response.json()["detail"] == STOP


@pytest.mark.parametrize("fields", [{"safety_stop_active": "true"}, {"safety_stop_active": 1}, {"suitability_status": 7}])
def test_malformed_substitute_horse_refuses_lesson_and_training_substitution(client, isolated_app_database, fields):
    _seed(isolated_app_database)
    lesson = _lesson(client)
    training = _training(client)
    assert lesson.status_code == 200 and training.status_code == 200, (lesson.text, training.text)
    isolated_app_database.horses.insert_one({"id": "horse_sub", "barn_id": BARN, "name": "Sub Horse", "status": "active", **fields})
    for path in (f"/api/lessons/{lesson.json()['id']}/substitute", f"/api/training/{training.json()['id']}/substitute"):
        response = client.post(path, headers=_headers(), json={"substitute_horse_id": "horse_sub", "reason": "Lameness"})
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == UNAVAILABLE
    assert isolated_app_database.lessons.find_one({"id": lesson.json()["id"]}).get("substitution_state") is None
    assert isolated_app_database.training.find_one({"id": training.json()["id"]}).get("substitution_state") is None


def test_malformed_substitute_rider_refuses_lesson_substitution(client, isolated_app_database):
    _seed(isolated_app_database)
    lesson = _lesson(client)
    assert lesson.status_code == 200, lesson.text
    isolated_app_database.riders.insert_one({"id": "rider_sub", "barn_id": BARN, "full_name": "Sub Rider",
                                             "minor_status": "adult", "safety_stop_active": "false"})
    response = client.post(f"/api/lessons/{lesson.json()['id']}/substitute", headers=_headers(),
                           json={"substitute_rider_id": "rider_sub", "reason": "Swap"})
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == UNAVAILABLE
    assert isolated_app_database.lessons.find_one({"id": lesson.json()["id"]}).get("substitution_state") is None


def test_recorded_stop_wins_over_malformed_flag(client, isolated_app_database):
    _seed(isolated_app_database, horse={"safety_stop_active": "true"})
    isolated_app_database.safety_stops.insert_one({"id": "stop1", "barn_id": BARN, "subject_id": "horse_flag", "status": "active"})
    response = _lesson(client)
    assert response.status_code == 409
    assert response.json()["detail"] == STOP

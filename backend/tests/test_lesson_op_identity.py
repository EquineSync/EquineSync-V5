"""FF-15-R010 slice 2: a request_id on the direct lesson cancel, complete and reopen routes.

A retry of the request that produced the lesson's current state answers that state, with nothing written or recorded
again (no second event, credit or audit row), instead of "already cancelled" or "already marked complete". The same
id for a different request is refused, and so is a retry whose outcome was since undone. In-process, against a
replica set."""
from __future__ import annotations

from test_safety_stop_ui_routes import BARN, _headers, _seed

TRAINER = ("a16_trainer", "trainer")


def _lesson(client):
    made = client.post("/api/lessons", headers=_headers(*TRAINER), json={
        "rider_id": "rider_a16", "horse_id": "horse_a16", "trainer_id": "a16_trainer",
        "start_time": "2026-10-01T10:00:00", "duration_min": 45})
    assert made.status_code == 200, made.text
    return made.json()["id"]


def _act(client, lid, action, who=TRAINER, **body):
    return client.post(f"/api/lessons/{lid}/{action}", headers=_headers(*who), json=body)


def _events(db, lid, kind):
    return db.lesson_training_events.count_documents({"record_id": lid, "event_type": kind})


def _audits(db, lid, action):
    return db.audit_log.count_documents({"action": action, "resource_id": lid})


def _code(response):
    return response.json()["detail"]["code"]


def test_a_completion_retried_with_its_request_id_draws_one_credit(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("LESSON_COVERAGE_WRITERS_READY", "true")
    db = isolated_app_database
    _seed(db)
    db.trainer_package_purchases.insert_one({
        "id": "purchase", "barn_id": BARN, "rider_id": "rider_a16", "trainer_user_id": "a16_trainer", "status": "active",
        "settlement_status": "settled", "activated_at": "2026-09-01", "lesson_credits_total": 4, "lesson_credits_remaining": 4,
        "lesson_credit_events": [], "refunded_credits": 0, "financial_effect": None, "amount_cents": 10000})
    lid = _lesson(client)
    first = _act(client, lid, "complete", request_id="complete-0001", notes="Good canter work")
    assert first.status_code == 200, first.text
    again = _act(client, lid, "complete", request_id="complete-0001", notes="Good canter work")
    assert again.status_code == 200, again.text
    assert again.json()["completed"] is True and again.json()["package_credit_event_id"] == first.json()["package_credit_event_id"]
    assert db.trainer_package_purchases.find_one({"id": "purchase"})["lesson_credits_remaining"] == 3
    assert _events(db, lid, "lesson.completed") == 1 and _audits(db, lid, "lesson.completed") == 1
    # without the id, a second completion is still refused as before
    assert _act(client, lid, "complete").status_code == 409


def test_one_request_id_for_a_different_completion_is_refused(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    lid = _lesson(client)
    assert _act(client, lid, "complete", request_id="complete-0002", notes="first").status_code == 200
    reused = _act(client, lid, "complete", request_id="complete-0002", notes="something else")
    assert reused.status_code == 409 and _code(reused) == "request_id_reused"
    assert db.lessons.find_one({"id": lid})["completion_notes"] == "first"
    assert _events(db, lid, "lesson.completed") == 1


def test_a_completion_retried_after_it_was_undone_is_refused_not_redone(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    lid = _lesson(client)
    assert _act(client, lid, "complete", request_id="complete-0003").status_code == 200
    assert _act(client, lid, "reopen", reason="Wrong lesson").status_code == 200
    late = _act(client, lid, "complete", request_id="complete-0003")
    assert late.status_code == 409 and _code(late) == "request_superseded"
    assert db.lessons.find_one({"id": lid})["completed"] is False
    assert _events(db, lid, "lesson.completed") == 1


def test_a_later_completion_without_an_id_replaces_the_earlier_one(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    lid = _lesson(client)
    assert _act(client, lid, "complete", request_id="complete-0004").status_code == 200
    assert _act(client, lid, "reopen").status_code == 200
    assert _act(client, lid, "complete").status_code == 200
    assert db.lessons.find_one({"id": lid}).get("complete_request") is None
    stale = _act(client, lid, "complete", request_id="complete-0004")  # not the request behind this completion
    assert stale.status_code == 409 and stale.json()["detail"] == "Lesson is already marked complete"


def test_another_person_sending_the_same_id_is_not_a_retry(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    lid = _lesson(client)
    assert _act(client, lid, "complete", request_id="complete-0005").status_code == 200
    other = _act(client, lid, "complete", who=("a16_admin", "admin"), request_id="complete-0005")
    assert other.status_code == 409 and other.json()["detail"] == "Lesson is already marked complete"


def test_a_cancel_retried_with_its_request_id_records_one_cancel(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    lid = _lesson(client)
    first = _act(client, lid, "cancel", reason="Rider unwell", request_id="cancel-00001")
    assert first.status_code == 200, first.text
    again = _act(client, lid, "cancel", reason="Rider unwell", request_id="cancel-00001")
    assert again.status_code == 200 and again.json()["cancelled"] is True
    assert _events(db, lid, "lesson.cancelled") == 1
    reused = _act(client, lid, "cancel", reason="Weather", request_id="cancel-00001")
    assert reused.status_code == 409 and _code(reused) == "request_id_reused"
    assert _act(client, lid, "cancel", reason="Rider unwell").status_code == 409  # no id: refused as before


def test_a_reopen_retried_with_its_request_id_restores_once(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    lid = _lesson(client)
    assert _act(client, lid, "complete").status_code == 200
    first = _act(client, lid, "reopen", reason="Wrong lesson", request_id="reopen-00001")
    assert first.status_code == 200, first.text
    again = _act(client, lid, "reopen", reason="Wrong lesson", request_id="reopen-00001")
    assert again.status_code == 200 and again.json()["completed"] is False
    assert _events(db, lid, "lesson.reopened") == 1 and _audits(db, lid, "lesson.reopened") == 1
    assert _act(client, lid, "complete").status_code == 200
    late = _act(client, lid, "reopen", reason="Wrong lesson", request_id="reopen-00001")
    assert late.status_code == 409 and _code(late) == "request_superseded"
    assert db.lessons.find_one({"id": lid})["completed"] is True


def test_a_malformed_request_id_is_refused(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    lid = _lesson(client)
    for bad in ("short", "has space in it", "x" * 129):
        assert _act(client, lid, "complete", request_id=bad).status_code == 422
    assert db.lessons.find_one({"id": lid})["completed"] is False

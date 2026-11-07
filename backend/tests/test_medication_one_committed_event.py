"""FF-10-R002: one dose takes one committed event, even when two people record it at the same moment.

A dose on the Medications screen is a Task Engine task, and ``/medication-logs`` is the API's own record, so both are
covered. The race is forced by writing the other person's row between the route's read and its write. Real app and MongoDB.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import DuplicateKeyError

import task_engine
from core import care_task_outcomes as outcomes
from core.auth import create_token
from routes import care

BARN = "barn_one_event"
TIME = "2026-11-07T08:00:00+00:00"
KEY = f"{BARN}|med_one|{TIME}"


def _iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _person(db, uid: str, role: str):
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "created_at": _iso()})
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


@pytest.fixture
def world(app_database, monkeypatch):
    monkeypatch.delenv(outcomes.ENV, raising=False)
    outcomes._claim_index_ready.clear()
    outcomes._med_occurrence_index_ready.clear()
    db = app_database
    db.barns.insert_one({"id": BARN, "name": "One Event Barn", "status": "active"})
    people = {"first": _person(db, "one_first", "barn_manager"), "second": _person(db, "one_second", "barn_manager")}
    db.horses.insert_one({"id": "h_one", "barn_id": BARN, "name": "One", "status": "active", "created_at": _iso(),
                          "owner_id": "one_owner"})
    db.medications.insert_one({"id": "med_one", "barn_id": BARN, "horse_id": "h_one", "name": "Bute", "dosage": "1g",
                               "frequency": "daily", "status": "active", "created_at": _iso()})
    return db, people


def _task(db, task_id="dose", category="medication"):
    db.tasks.insert_one({"id": task_id, "tenant_id": "default", "barn_id": BARN, "title": "Bute", "category": category,
                         "status": "scheduled", "scheduled_at": TIME, "linked_horse_ids": ["h_one"], "priority": "normal",
                         "created_at": _iso(), "updated_at": _iso()})


def _racing_completion(db, monkeypatch, task_id="dose"):
    """The other person's completion lands between this request's read of the task and its write."""
    real = task_engine.TaskEngine.__dict__["_build_completion_doc"]

    def build(*args, **kwargs):
        doc = real.__func__(*args, **kwargs)
        db.task_completions.insert_one({
            **{k: v for k, v in doc.items() if k != "_id"}, "id": "their_completion",
            "client_completion_id": "their-device", "completed_by_user_id": "one_second", "notes": "",
            outcomes.CLAIM_FIELD: task_id})
        monkeypatch.setattr(task_engine.TaskEngine, "_build_completion_doc", real)
        return doc
    monkeypatch.setattr(task_engine.TaskEngine, "_build_completion_doc", staticmethod(build))


def _live(db, task_id="dose"):
    return list(db.task_completions.find({"task_id": task_id, "voided": {"$ne": True}}))


def test_two_people_pressing_given_commit_one_dose(client, world, monkeypatch):
    db, people = world
    _task(db)
    _racing_completion(db, monkeypatch)
    response = client.post("/api/tasks/dose/complete", headers=people["first"],
                           json={"client_completion_id": "my-device", "outcome": "done"})
    assert response.status_code == 200, response.text
    assert [row["id"] for row in _live(db)] == ["their_completion"]
    assert response.json()["completion"]["id"] == "their_completion"
    kept = db.task_completions.find_one({"client_completion_id": "my-device"})
    assert kept["voided"] is True and kept["voided_reason"] == "duplicate_concurrent_completion"


def test_a_given_and_a_refused_at_once_still_commit_one(client, world, monkeypatch):
    db, people = world
    _task(db)
    _racing_completion(db, monkeypatch)
    response = client.post("/api/tasks/dose/skip", headers=people["first"],
                           json={"client_completion_id": "my-device", "refused": True, "reason": "Horse refused"})
    assert response.status_code == 200, response.text
    assert [row["id"] for row in _live(db)] == ["their_completion"]


def test_a_dose_retried_by_its_own_device_returns_the_same_event(client, world):
    db, people = world
    _task(db)
    body = {"client_completion_id": "my-device", "outcome": "done"}
    first = client.post("/api/tasks/dose/complete", headers=people["first"], json=body)
    retry = client.post("/api/tasks/dose/complete", headers=people["first"], json=body)
    assert first.status_code == retry.status_code == 200, (first.text, retry.text)
    assert retry.json()["deduped"] is True
    assert retry.json()["completion"]["id"] == first.json()["completion"]["id"]
    assert len(_live(db)) == 1


def test_a_voided_dose_can_be_recorded_again(client, world):
    db, people = world
    _task(db)
    first = client.post("/api/tasks/dose/complete", headers=people["first"],
                        json={"client_completion_id": "first-try", "outcome": "done"})
    assert first.status_code == 200, first.text
    voided = client.post("/api/tasks/dose/void", headers=people["first"], json={"reason": "Wrong horse"})
    assert voided.status_code == 200, voided.text
    again = client.post("/api/tasks/dose/complete", headers=people["second"],
                        json={"client_completion_id": "second-try", "outcome": "done"})
    assert again.status_code == 200, again.text
    assert [row["client_completion_id"] for row in _live(db)] == ["second-try"]


def test_other_tasks_keep_todays_behaviour_with_the_switch_off(client, world):
    db, people = world
    _task(db, "feed", "feed")
    response = client.post("/api/tasks/feed/complete", headers=people["first"],
                           json={"client_completion_id": "feed-device", "outcome": "done"})
    assert response.status_code == 200, response.text
    assert outcomes.CLAIM_FIELD not in db.task_completions.find_one({"task_id": "feed"})


def _racing_log(db, monkeypatch, **row):
    """The other person's log lands between this request's overlap check and its write."""
    real = care.classify_schedule_conflict
    calls = []

    def classify(**kwargs):
        verdict = real(**kwargs)
        if not calls:
            db.medication_logs.insert_one({"id": "their_log", "barn_id": BARN, "horse_id": "h_one",
                                           "medication_id": "med_one", "scheduled_time": TIME, "status": "given",
                                           "completed_by": "one_second", "completed_at": _iso(),
                                           "occurrence_key": KEY, **row})
        calls.append(1)
        return verdict
    monkeypatch.setattr(care, "classify_schedule_conflict", classify)


def _log_body(**fields):
    return {"medication_id": "med_one", "scheduled_time": TIME, "status": "given", **fields}


def _logs(db):
    return list(db.medication_logs.find({"medication_id": "med_one", "status": {"$ne": "voided"}}))


def test_two_people_logging_one_dose_commit_one_log(client, world, monkeypatch):
    db, people = world
    # The first ordinary write builds the index; a raced row has to meet it.
    assert client.post("/api/medication-logs", headers=people["first"],
                       json=_log_body(scheduled_time="2026-11-06T08:00:00+00:00")).status_code == 200
    _racing_log(db, monkeypatch)
    response = client.post("/api/medication-logs", headers=people["first"], json=_log_body())
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "schedule_conflict_review_required"
    assert [row["id"] for row in db.medication_logs.find({"scheduled_time": TIME})] == ["their_log"]


def test_a_queued_log_that_loses_the_race_is_held_for_review(client, world, monkeypatch):
    db, people = world
    assert client.post("/api/medication-logs", headers=people["first"],
                       json=_log_body(scheduled_time="2026-11-06T08:00:00+00:00")).status_code == 200
    _racing_log(db, monkeypatch)
    response = client.post("/api/medication-logs", headers=people["first"],
                           json=_log_body(client_write_id="queued-dose", queued_at=_iso()))
    assert response.status_code == 202, response.text
    assert [row["id"] for row in db.medication_logs.find({"scheduled_time": TIME})] == ["their_log"]
    assert db.sync_conflicts.count_documents({"barn_id": BARN, "status": "open"}) == 1


def test_a_retry_that_loses_to_its_own_first_try_returns_that_log(client, world, monkeypatch):
    db, people = world
    assert client.post("/api/medication-logs", headers=people["first"],
                       json=_log_body(scheduled_time="2026-11-06T08:00:00+00:00")).status_code == 200
    _racing_log(db, monkeypatch, client_log_id="same-key", completed_by="one_first")
    response = client.post("/api/medication-logs", headers=people["first"], json=_log_body(client_log_id="same-key"))
    assert response.status_code == 200, response.text
    assert response.json()["id"] == "their_log" and response.json()["duplicate"] is True


def test_two_tries_of_one_key_racing_to_insert_return_the_one_log(client, world, monkeypatch):
    db, people = world
    real = AsyncIOMotorCollection.update_one

    async def update_one(self, query, update, **kwargs):
        if self.name == "medication_logs" and kwargs.get("upsert"):
            db.medication_logs.insert_one({"id": "first_try", "barn_id": BARN, "medication_id": "med_one",
                                           "scheduled_time": TIME, "status": "given", "completed_by": "one_first",
                                           "completed_at": _iso(), "client_log_id": "same-key", "occurrence_key": KEY})
            raise DuplicateKeyError("E11000 duplicate key: medication_log_one_per_occurrence")
        return await real(self, query, update, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", update_one)
    response = client.post("/api/medication-logs", headers=people["first"], json=_log_body(client_log_id="same-key"))
    assert response.status_code == 200, response.text
    assert response.json()["id"] == "first_try" and response.json()["duplicate"] is True


def test_someone_else_s_key_on_a_lost_race_answers_only_its_author(client, world, monkeypatch):
    db, people = world
    real = AsyncIOMotorCollection.update_one

    async def update_one(self, query, update, **kwargs):
        if self.name == "medication_logs" and kwargs.get("upsert"):
            db.medication_logs.insert_one({"id": "their_try", "barn_id": BARN, "medication_id": "med_one",
                                           "scheduled_time": TIME, "status": "given", "completed_by": "one_second",
                                           "completed_at": _iso(), "client_log_id": "same-key", "occurrence_key": KEY})
            raise DuplicateKeyError("E11000 duplicate key: medication_log_one_per_occurrence")
        return await real(self, query, update, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", update_one)
    response = client.post("/api/medication-logs", headers=people["first"], json=_log_body(client_log_id="same-key"))
    assert response.status_code == 409, response.text
    assert "their_try" not in response.text


def test_a_voided_log_frees_its_dose(client, world):
    db, people = world
    first = client.post("/api/medication-logs", headers=people["first"], json=_log_body())
    assert first.status_code == 200, first.text
    voided = client.post(f"/api/medication-logs/{first.json()['id']}/void", headers=people["first"],
                         json={"reason": "Wrong horse"})
    assert voided.status_code == 200, voided.text
    assert "occurrence_key" not in db.medication_logs.find_one({"id": first.json()["id"]})
    again = client.post("/api/medication-logs", headers=people["second"], json=_log_body())
    assert again.status_code == 200, again.text


def test_voiding_through_a_correction_frees_the_dose(client, world):
    db, people = world
    first = client.post("/api/medication-logs", headers=people["first"], json=_log_body())
    assert first.status_code == 200, first.text
    voided = client.patch(f"/api/medication-logs/{first.json()['id']}", headers=people["first"],
                          json={"status": "voided", "reason": "Wrong horse"})
    assert voided.status_code == 200, voided.text
    assert client.post("/api/medication-logs", headers=people["second"], json=_log_body()).status_code == 200


def test_moving_a_voided_log_takes_no_dose(client, world):
    db, people = world
    first = client.post("/api/medication-logs", headers=people["first"],
                        json=_log_body(scheduled_time="2026-11-06T08:00:00+00:00"))
    assert first.status_code == 200, first.text
    log_id = first.json()["id"]
    assert client.post(f"/api/medication-logs/{log_id}/void", headers=people["first"],
                       json={"reason": "Wrong horse"}).status_code == 200
    moved = client.patch(f"/api/medication-logs/{log_id}", headers=people["first"],
                         json={"scheduled_time": TIME, "reason": "Tidying the record"})
    assert moved.status_code == 200, moved.text
    assert "occurrence_key" not in db.medication_logs.find_one({"id": log_id})
    assert client.post("/api/medication-logs", headers=people["second"], json=_log_body()).status_code == 200


def test_an_override_on_a_correction_gives_up_the_old_dose(client, world):
    db, people = world
    other = "2026-11-06T08:00:00+00:00"
    assert client.post("/api/medication-logs", headers=people["first"], json=_log_body()).status_code == 200
    second = client.post("/api/medication-logs", headers=people["first"], json=_log_body(scheduled_time=other))
    assert second.status_code == 200, second.text
    moved = client.patch(f"/api/medication-logs/{second.json()['id']}", headers=people["first"],
                         json={"scheduled_time": TIME, "allow_schedule_conflict": True, "reason": "Both were given"})
    assert moved.status_code == 200, moved.text
    assert "occurrence_key" not in db.medication_logs.find_one({"id": second.json()["id"]})
    assert client.post("/api/medication-logs", headers=people["second"],
                       json=_log_body(scheduled_time=other)).status_code == 200


def test_with_no_index_a_log_is_recorded_without_a_claim(client, world, monkeypatch):
    db, people = world

    async def unavailable(*args, **kwargs):
        return False
    monkeypatch.setattr(outcomes, "ensure_med_occurrence_index", unavailable)
    response = client.post("/api/medication-logs", headers=people["first"], json=_log_body())
    assert response.status_code == 200, response.text
    assert "occurrence_key" not in db.medication_logs.find_one({"id": response.json()["id"]})


def test_with_no_index_moving_a_log_lets_go_of_its_old_dose(client, world, monkeypatch):
    db, people = world
    first = client.post("/api/medication-logs", headers=people["first"], json=_log_body())
    assert first.status_code == 200, first.text

    async def unavailable(*args, **kwargs):
        return False
    monkeypatch.setattr(outcomes, "ensure_med_occurrence_index", unavailable)
    moved = client.patch(f"/api/medication-logs/{first.json()['id']}", headers=people["first"],
                         json={"scheduled_time": "2026-11-08T08:00:00+00:00", "reason": "Wrong day"})
    assert moved.status_code == 200, moved.text
    assert "occurrence_key" not in db.medication_logs.find_one({"id": first.json()["id"]})


def test_a_log_posted_as_voided_takes_no_dose(client, world):
    db, people = world
    voided = client.post("/api/medication-logs", headers=people["first"], json=_log_body(status="voided"))
    assert voided.status_code == 200, voided.text
    assert "occurrence_key" not in db.medication_logs.find_one({"id": voided.json()["id"]})
    assert client.post("/api/medication-logs", headers=people["second"], json=_log_body()).status_code == 200


def test_with_no_index_a_dose_is_recorded_without_a_claim(client, world, monkeypatch):
    db, people = world
    _task(db)

    async def unavailable(*args, **kwargs):
        return False
    monkeypatch.setattr(outcomes, "ensure_claim_index", unavailable)
    response = client.post("/api/tasks/dose/complete", headers=people["first"],
                           json={"client_completion_id": "my-device", "outcome": "done"})
    assert response.status_code == 200, response.text
    assert outcomes.CLAIM_FIELD not in db.task_completions.find_one({"task_id": "dose"})


def test_moving_a_log_moves_its_claim_on_the_dose(client, world):
    db, people = world
    first = client.post("/api/medication-logs", headers=people["first"], json=_log_body())
    assert first.status_code == 200, first.text
    moved = client.patch(f"/api/medication-logs/{first.json()['id']}", headers=people["first"],
                         json={"scheduled_time": "2026-11-08T08:00:00+00:00", "reason": "Wrong day"})
    assert moved.status_code == 200, moved.text
    again = client.post("/api/medication-logs", headers=people["second"], json=_log_body())
    assert again.status_code == 200, again.text
    onto = client.patch(f"/api/medication-logs/{first.json()['id']}", headers=people["first"],
                        json={"scheduled_time": TIME, "reason": "Back again"})
    assert onto.status_code == 409, onto.text


def test_moving_a_log_onto_a_dose_someone_just_took_is_refused(client, world, monkeypatch):
    db, people = world
    first = client.post("/api/medication-logs", headers=people["first"],
                        json=_log_body(scheduled_time="2026-11-06T08:00:00+00:00"))
    assert first.status_code == 200, first.text
    _racing_log(db, monkeypatch)
    moved = client.patch(f"/api/medication-logs/{first.json()['id']}", headers=people["first"],
                         json={"scheduled_time": TIME, "reason": "Wrong day"})
    assert moved.status_code == 409, moved.text
    assert moved.json()["detail"]["code"] == "schedule_conflict_review_required"
    assert db.medication_logs.find_one({"id": first.json()["id"]})["scheduled_time"] == "2026-11-06T08:00:00+00:00"


def test_an_explicit_override_stays_a_person_s_recorded_decision(client, world):
    db, people = world
    assert client.post("/api/medication-logs", headers=people["first"], json=_log_body()).status_code == 200
    override = client.post("/api/medication-logs", headers=people["second"],
                           json=_log_body(allow_schedule_conflict=True))
    assert override.status_code == 200, override.text
    assert override.json()["schedule_conflict_state"] == "override_accepted"
    assert "occurrence_key" not in db.medication_logs.find_one({"id": override.json()["id"]})
    assert len(_logs(db)) == 2


def test_an_old_row_with_no_key_still_blocks_its_dose(client, world):
    db, people = world
    db.medication_logs.insert_one({"id": "old_row", "barn_id": BARN, "medication_id": "med_one", "scheduled_time": TIME,
                                   "status": "given", "completed_by": "someone", "completed_at": _iso()})
    response = client.post("/api/medication-logs", headers=people["first"], json=_log_body())
    assert response.status_code == 409, response.text


@pytest.mark.parametrize("spelling", ["2026-11-07T08:00:00Z", "2026-11-07T08:00:00.000Z", "2026-11-07T03:00:00-05:00"])
def test_one_instant_written_another_way_is_the_same_dose(client, world, spelling):
    db, people = world
    assert client.post("/api/medication-logs", headers=people["first"], json=_log_body()).status_code == 200
    again = client.post("/api/medication-logs", headers=people["second"], json=_log_body(scheduled_time=spelling))
    assert again.status_code == 409, again.text
    assert again.json()["detail"]["overlaps"], again.text  # it names the log that holds the dose
    assert len(_logs(db)) == 1


def test_one_instant_written_another_way_held_for_review_when_queued(client, world):
    db, people = world
    assert client.post("/api/medication-logs", headers=people["first"], json=_log_body()).status_code == 200
    queued = client.post("/api/medication-logs", headers=people["second"],
                         json=_log_body(scheduled_time="2026-11-07T08:00:00Z", client_write_id="queued-z", queued_at=_iso()))
    assert queued.status_code == 202, queued.text
    assert len(_logs(db)) == 1


def test_a_time_with_no_zone_is_kept_as_written(client, world):
    db, people = world
    first = client.post("/api/medication-logs", headers=people["first"], json=_log_body(scheduled_time="2026-11-07T08:00:00"))
    assert first.status_code == 200, first.text
    assert db.medication_logs.find_one({"id": first.json()["id"]})["occurrence_key"] == f"{BARN}|med_one|2026-11-07T08:00:00"
    other = client.post("/api/medication-logs", headers=people["second"], json=_log_body())
    assert other.status_code == 200, other.text  # a different string with a zone is not guessed to be the same


def test_a_different_instant_is_a_different_dose(client, world):
    db, people = world
    assert client.post("/api/medication-logs", headers=people["first"], json=_log_body()).status_code == 200
    later = client.post("/api/medication-logs", headers=people["second"], json=_log_body(scheduled_time="2026-11-07T09:00:00Z"))
    assert later.status_code == 200, later.text


def test_moving_a_log_onto_the_same_instant_written_another_way_is_refused(client, world):
    db, people = world
    assert client.post("/api/medication-logs", headers=people["first"], json=_log_body()).status_code == 200
    other = client.post("/api/medication-logs", headers=people["second"], json=_log_body(scheduled_time="2026-11-08T08:00:00Z"))
    assert other.status_code == 200, other.text
    moved = client.patch(f"/api/medication-logs/{other.json()['id']}", headers=people["second"],
                         json={"scheduled_time": "2026-11-07T08:00:00Z", "reason": "Wrong day"})
    assert moved.status_code == 409, moved.text


def test_a_queued_dose_for_a_slot_voided_under_another_spelling_is_refused(client, world):
    db, people = world
    first = client.post("/api/medication-logs", headers=people["first"], json=_log_body())
    assert first.status_code == 200, first.text
    assert client.post(f"/api/medication-logs/{first.json()['id']}/void", headers=people["first"],
                       json={"reason": "Never given"}).status_code == 200
    queued = client.post("/api/medication-logs", headers=people["second"],
                         json=_log_body(scheduled_time="2026-11-07T08:00:00Z", client_write_id="queued-late", queued_at=_iso()))
    assert queued.status_code == 409, queued.text
    assert queued.json()["detail"]["code"] == "medication_log_slot_voided"


def test_a_time_at_the_calendar_s_edge_is_kept_as_written(client, world):
    db, people = world
    response = client.post("/api/medication-logs", headers=people["first"],
                           json=_log_body(scheduled_time="0001-01-01T00:00:00+05:00"))
    assert response.status_code == 200, response.text

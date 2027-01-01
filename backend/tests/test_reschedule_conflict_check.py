"""The manual lesson reschedule runs the shared conflict recheck (core/lesson_conflicts.py).

Founder 2026-10-31T12:48Z (lead session): any conflict blocks a move to a future time, with
no override, as for AI-applied proposals; a move to a time already past is a correction and is
not checked. Real app and MongoDB.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from core.auth import create_token

BARN = "barn_rs"
DAY = None  # the day after tomorrow, UTC (the barn's zone), read per test


@pytest.fixture(autouse=True)
def _day():
    global DAY
    DAY = (datetime.now(timezone.utc) + timedelta(days=2)).date()


def at(hour, minute=0, day=None):
    return datetime(*(day or DAY).timetuple()[:3], hour, minute, tzinfo=timezone.utc).isoformat()


def h(user="trainer_rs", role="trainer"):
    return {"Authorization": f"Bearer {create_token(user, role, BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    d = isolated_app_database
    d.barns.insert_one({"id": BARN, "name": "RS", "status": "active", "timezone": "UTC"})
    for uid, role in (("trainer_rs", "trainer"), ("trainer_2", "trainer"), ("manager_rs", "barn_manager")):
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                            "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult"})
    d.riders.insert_many([
        {"id": "r_adult", "barn_id": BARN, "full_name": "Ada", "minor_status": "adult", "age": 30, "status": "active"},
        {"id": "r_other", "barn_id": BARN, "full_name": "Oli", "minor_status": "adult", "age": 31, "status": "active"},
        {"id": "r_minor", "barn_id": BARN, "full_name": "Tia", "minor_status": "minor_13_to_17", "age": 14, "status": "active",
         "student_profile_id": "s_minor"}])
    d.student_profiles.insert_one({"id": "s_minor", "barn_id": BARN, "minor_status": "minor_13_to_17"})
    lesson = lambda i, rider, start, **f: {"id": i, "barn_id": BARN, "rider_id": rider, "trainer_id": "trainer_rs",
                                           "trainer_name": "T", "start_time": start, "duration_min": 45, "status": "scheduled",
                                           "location_name": "Indoor", **f}
    d.lessons.insert_many([lesson("l_move", "r_adult", at(9)),
                           lesson("l_busy", "r_other", at(14)),          # the trainer is booked 14:00-14:45
                           lesson("l_minor", "r_minor", at(9, day=DAY + timedelta(days=1)))])
    d.arena_schedule_blocks.insert_one({"id": "blk_maint", "barn_id": BARN, "data": {
        "arena_name": "Indoor", "title": "Footing work", "date": DAY.isoformat(), "start_time": "16:00", "end_time": "17:00",
        "status": "maintenance", "booking_mode": "exclusive"}})
    return d


def move(client, lesson="l_move", start=None, user=("trainer_rs", "trainer"), **body):
    return client.post(f"/api/lessons/{lesson}/reschedule", headers=h(*user), json={"start_time": start, "reason": "Synthetic move", **body})


def blocked(response):
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "lesson_conflict_review_required" and "cannot be overridden" in detail["message"]
    return detail["blockers"]


def test_a_future_time_where_the_trainer_is_booked_is_refused_and_nothing_moves(client, db):
    before = db.lessons.find_one({"id": "l_move"})
    assert blocked(move(client, start=at(14, 15)))  # overlaps the trainer's 14:00 lesson
    assert db.lessons.find_one({"id": "l_move"}) == before


def test_a_clear_future_time_moves_the_lesson(client, db):
    moved = move(client, start=at(11))
    assert moved.status_code == 200, moved.text
    assert moved.json()["start_time"] == at(11) and moved.json()["reschedule_history"][-1]["from"] == at(9)


def test_an_arena_clash_at_the_lessons_place_is_refused(client, db):
    assert "arena_agreement_required" in blocked(move(client, start=at(16, 15)))


def test_a_minor_without_guardian_agreement_cannot_be_moved_to_a_future_time(client, db):
    assert "guardian_agreement_required" in blocked(move(client, lesson="l_minor", start=at(11, day=DAY + timedelta(days=1))))


def test_a_past_time_is_a_correction_and_is_not_checked(client, db):
    past = DAY - timedelta(days=3)
    db.lessons.insert_one({"id": "l_busy_past", "barn_id": BARN, "rider_id": "r_other", "trainer_id": "trainer_rs",
                           "start_time": at(14, day=past), "duration_min": 45, "status": "scheduled"})
    moved = move(client, start=at(14, 15, day=past))  # would overlap, but it already happened
    assert moved.status_code == 200, moved.text
    minor = move(client, lesson="l_minor", start=at(8, day=past))
    assert minor.status_code == 200, minor.text


def test_a_move_that_ends_on_another_local_day_is_refused(client, db):
    response = move(client, start=at(23, 30), duration_min=45)
    assert response.status_code == 422 and "same local day" in response.text


def test_a_wall_clock_time_is_read_in_the_barns_zone_and_one_that_does_not_exist_is_refused(client, db):
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": "America/New_York"}})
    year = datetime.now(timezone.utc).year + 1
    # 2:30 is skipped on the US spring change day, the second Sunday of March.
    second_sunday = [d for d in range(8, 15) if datetime(year, 3, d).weekday() == 6][0]
    response = move(client, start=f"{year}-03-{second_sunday:02d}T02:30:00")
    assert response.status_code == 422 and "does not exist" in response.text
    busy_local = datetime.fromisoformat(at(14)).astimezone(ZoneInfo("America/New_York"))
    naive = busy_local.replace(tzinfo=None, minute=15).isoformat()  # the trainer's 14:00 UTC lesson, in New York time
    assert blocked(move(client, start=naive))


def command(client, lesson, request_id, start):
    params = {"subject_id": lesson + ":reschedule", "record_id": lesson}
    source = client.get("/api/editor-sources/lesson_action", headers=h(), params=params)
    assert source.status_code == 200, source.text
    return client.post("/api/editor-commands/lesson_action/reschedule", headers=h(), json={
        "request_id": request_id, "base_version": source.json()["source_version"],
        "context": {**params, "source_version": "everyday-editor:v1"},
        "data": {"target_id": lesson, "payload": {"start_time": start, "duration_min": 45, "reason": None}}})


def test_the_lessons_screen_path_rejects_a_conflict_without_leaving_the_command_pending(client, db):
    from core.editor_commands import COLLECTION
    refused = command(client, "l_move", "rs-cmd-0001", at(14, 15))
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "editor_command_rejected", refused.text
    assert "cannot be overridden" in refused.text
    assert (db[COLLECTION].find_one({"request_id": "rs-cmd-0001"}) or {}).get("state") != "pending"
    assert db.lessons.find_one({"id": "l_move"})["start_time"] == at(9)
    moved = command(client, "l_move", "rs-cmd-0002", at(11))  # the trainer picks another time at once
    assert moved.status_code == 200, moved.text
    assert db.lessons.find_one({"id": "l_move"})["start_time"] == at(11)


def test_a_rider_or_horse_booked_elsewhere_blocks_and_the_lessons_own_old_slot_does_not(client, db):
    db.lessons.insert_one({"id": "l_rider", "barn_id": BARN, "rider_id": "r_adult", "trainer_id": "trainer_2",
                           "start_time": at(18), "duration_min": 45, "status": "scheduled"})
    assert "participant_conflict_review_required" in blocked(move(client, start=at(18, 15)))
    db.lessons.update_one({"id": "l_move"}, {"$set": {"horse_id": "h1"}})
    db.lessons.insert_one({"id": "l_horse", "barn_id": BARN, "rider_id": "r_other", "trainer_id": "trainer_2", "horse_id": "h1",
                           "start_time": at(20), "duration_min": 45, "status": "scheduled"})
    assert "participant_conflict_review_required" in blocked(move(client, start=at(20, 15)))
    assert move(client, start=at(9, 30)).status_code == 200  # overlapping its own old slot


def test_a_legacy_lesson_recorded_under_trainer_user_id_is_that_trainers(client, db):
    db.lessons.update_one({"id": "l_move"}, {"$unset": {"trainer_id": ""}, "$set": {"trainer_user_id": "trainer_rs"}})
    assert blocked(move(client, start=at(14, 15)))       # its trainer's other lesson still conflicts
    assert move(client, start=at(11)).status_code == 200  # and a clear time is not "unknown"


# Founder 2026-10-31T13:33Z (lead session): "Warn, allow the move". Where the recheck cannot tell
# whether a participant is free, the trainer sees a warning and the move goes ahead.
@pytest.mark.parametrize("cannot_tell", [
    lambda db: db.training.insert_one({"id": "t_day", "barn_id": BARN, "trainer_id": "trainer_rs", "horse_id": "h9",
                                       "date": DAY.isoformat(), "status": "planned"}),          # a session with a date only
    lambda db: db.lessons.insert_one({"id": "l_naive", "barn_id": BARN, "rider_id": "r_other", "trainer_id": "trainer_rs",
                                      "start_time": f"{DAY.isoformat()}T07:00:00", "duration_min": 45,
                                      "status": "scheduled"}),                                    # a lesson stored without a zone
    lambda db: db.lessons.update_one({"id": "l_move"}, {"$unset": {"trainer_id": ""}}),           # no trainer recorded
])
def test_cannot_tell_warns_and_the_move_goes_ahead(client, db, cannot_tell):
    cannot_tell(db)
    # A lesson with no trainer is management's to move (a trainer sees only their own lessons).
    who = ("trainer_rs", "trainer") if db.lessons.find_one({"id": "l_move"}).get("trainer_id") else ("manager_rs", "barn_manager")
    moved = move(client, start=at(11), user=who)
    assert moved.status_code == 200, moved.text
    assert moved.json()["conflict_warnings"] == ["participant_availability_unknown"]
    assert db.lessons.find_one({"id": "l_move"})["start_time"] == at(11)


def test_a_wall_clock_time_is_stored_with_the_barns_offset_and_a_doubled_hour_is_refused(client, db):
    moved = move(client, start=f"{DAY.isoformat()}T11:00:00")
    assert moved.status_code == 200 and moved.json()["start_time"] == at(11)  # UTC barn: +00:00
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": "America/New_York"}})
    year = datetime.now(timezone.utc).year + 1
    first_sunday = [d for d in range(1, 8) if datetime(year, 11, d).weekday() == 6][0]
    response = move(client, start=f"{year}-11-{first_sunday:02d}T01:30:00")  # 1:30 happens twice that night
    assert response.status_code == 422 and "happens twice" in response.text


def test_the_screens_path_carries_the_cannot_tell_warning_to_the_receipt(client, db):
    db.training.insert_one({"id": "t_day2", "barn_id": BARN, "trainer_id": "trainer_rs", "horse_id": "h9", "date": DAY.isoformat(),
                            "status": "planned"})
    moved = command(client, "l_move", "rs-cmd-0003", at(11))
    assert moved.status_code == 200, moved.text
    assert moved.json()["result"]["conflict_warnings"] == ["participant_availability_unknown"]


def test_another_trainers_lesson_gets_not_found_never_a_conflict_answer(client, db):
    params = {"subject_id": "l_move:reschedule", "record_id": "l_move"}
    other = {"Authorization": f"Bearer {create_token('trainer_2', 'trainer', BARN)}", "Content-Type": "application/json"}
    source = client.get("/api/editor-sources/lesson_action", headers=other, params=params)
    assert source.status_code == 200, source.text  # the barn-wide source read, as the review probed
    for start in (at(14, 15), at(11)):  # a conflicting time and a clear one answer the same
        response = client.post("/api/editor-commands/lesson_action/reschedule", headers=other, json={
            "request_id": f"rs-other-{start[11:13]}{start[14:16]}", "base_version": source.json()["source_version"],
            "context": {**params, "source_version": "everyday-editor:v1"},
            "data": {"target_id": "l_move", "payload": {"start_time": start, "duration_min": 45, "reason": None}}})
        assert response.status_code == 404, response.text
    assert db.lessons.find_one({"id": "l_move"})["start_time"] == at(9)


def test_a_failed_availability_read_warns_saves_the_move_and_is_logged(client, db, monkeypatch, caplog):
    # Founder 2026-10-31T14:05Z, "Warn and allow": a read failure is treated like missing data.
    from core import schedule_participant_availability as availability
    async def broken(database, barn_id):
        raise RuntimeError("synthetic read failure")
    monkeypatch.setattr(availability, "_zone", broken)
    with caplog.at_level("WARNING"):
        moved = move(client, start=at(11))
    assert moved.status_code == 200, moved.text
    assert moved.json()["conflict_warnings"] == ["participant_availability_unknown"]
    assert db.lessons.find_one({"id": "l_move"})["start_time"] == at(11)
    assert any("lesson reschedule l_move: participant availability could not be read" in r.getMessage() for r in caplog.records)
    caplog.clear()
    db.training.insert_one({"id": "t_quiet", "barn_id": BARN, "trainer_id": "trainer_rs", "date": DAY.isoformat()})
    monkeypatch.undo()
    with caplog.at_level("WARNING"):
        assert move(client, start=at(12)).status_code == 200  # missing data alone warns but is not logged as a failure
    assert not any("participant availability" in r.getMessage() for r in caplog.records)


@pytest.fixture
def recorded_guardian_approval(db):
    from core.minor_safety import WORKFLOW_LESSON_READY, student_workflow_scope

    guardian = "guardian_rs"
    db.users.insert_one({"id": guardian, "role": "parent", "barn_id": BARN, "status": "active",
                         "role_status": "active", "account_status": "active", "email_verified": True,
                         "minor_status": "adult", "email": "guardian_rs@example.test"})
    db.guardian_links.insert_one({"id": "g-rs", "barn_id": BARN, "student_profile_id": "s_minor",
                                 "guardian_user_id": guardian, "status": "active", "consent_status": "granted",
                                 "authority_scopes": ["LESSON_PARTICIPATION"]})
    old = {"id": "v1-rs", "guardian_user_id": guardian, "barn_id": BARN, "student_profile_id": "s_minor",
           "workflow": WORKFLOW_LESSON_READY, "scope_reference": student_workflow_scope("s_minor", WORKFLOW_LESSON_READY),
           "policy_version": "lesson-ready-v1", "status": "granted", "version": 1}
    db.guardian_workflow_consents.insert_one(old)
    return guardian, old


@pytest.mark.parametrize("elapsed", [False, True], ids=["upcoming-original", "elapsed-original"])
def test_guardian_reviews_exact_revised_time_of_same_future_lesson(client, db, recorded_guardian_approval, elapsed):
    guardian, old = recorded_guardian_approval
    if elapsed:
        db.lessons.update_one({"id": "l_minor"}, {"$set": {"start_time": at(9, day=DAY - timedelta(days=4))}})

    def lesson():
        return db.lessons.find_one({"id": "l_minor"})
    original = lesson()["start_time"]
    revised = at(11, day=DAY + timedelta(days=1))
    url = "/api/lessons/l_minor/guardian-time-review"
    headers = h(guardian, "parent")
    result = move(client, "l_minor", revised)
    assert result.status_code == 200, result.text
    assert result.json() == {"id": "l_minor", "state": "guardian_time_review_required", "start_time": original}
    assert lesson()["start_time"] == original
    pending = client.get(url, headers=headers).json()
    assert pending["state"] == "pending" and pending["start_time"] == revised
    answer = {"version": pending["version"], "start_time": revised, "confirm": True}
    for change in ({"version": "lesson-ready-v1"}, {"start_time": at(12, day=DAY + timedelta(days=1))}):
        assert client.post(url, headers=headers, json={**answer, **change}).status_code == 409
    assert client.get(url, headers=h()).status_code == 404
    assert client.get(url, headers=headers).json()["state"] == "pending"
    assert move(client, "l_minor", revised).json()["state"] == "guardian_time_review_required"
    assert lesson()["start_time"] == original
    assert client.post(url, headers=headers, json=answer).status_code == 200
    assert client.get(url, headers=headers).json() == {**pending, "state": "approved"}
    moved = move(client, "l_minor", revised)
    assert moved.status_code == 200 and lesson()["start_time"] == revised
    assert lesson()["guardian_guard_policy_version"] == pending["version"]
    receipt = db.guardian_workflow_consents.find_one({"policy_version": pending["version"]})
    assert (receipt["scope_reference"], receipt["reviewed_start_time"], receipt["granted_by_user_id"]) == (
        "lesson:l_minor", revised, guardian)
    family = client.get("/api/lessons", headers=headers)
    assert family.status_code == 200, family.text
    row = next(item for item in family.json() if item["id"] == "l_minor")
    assert row["start_time"] == revised and row["guardian_time_review"] == {**pending, "state": "approved"}
    assert db.guardian_workflow_consents.find_one({"id": old["id"]}) == old
    assert client.get(url, headers=headers).json()["state"] == "approved"


def test_interrupted_reschedule_receipt_recovers_its_original_pending_outcome(
        client, db, recorded_guardian_approval, monkeypatch):
    from core.editor_commands import COLLECTION
    from motor.motor_asyncio import AsyncIOMotorCollection

    guardian, _ = recorded_guardian_approval
    lesson_id = "l_minor"
    start = at(11, day=DAY + timedelta(days=1))
    immediate = command(client, lesson_id, "rs-pending-normal", start)
    assert immediate.status_code == 200, immediate.text
    expected = immediate.json()["result"]
    assert expected == {"ok": True, "id": lesson_id, "state": "guardian_time_review_required"}

    # Simulate interruption after the lesson transaction and before the outer receipt is sealed.
    request_id = "rs-pending-interrupted"
    original_update = AsyncIOMotorCollection.update_one
    intercepted = []

    async def interrupt_final_ack(collection, query, update, *args, **kwargs):
        if collection.name == COLLECTION and update.get("$set", {}).get("result") == expected:
            intercepted.append(query["_id"])
            return None
        return await original_update(collection, query, update, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(AsyncIOMotorCollection, "update_one", interrupt_final_ack)
        interrupted = command(client, lesson_id, request_id, start)
    assert interrupted.status_code == 409 and interrupted.json()["detail"]["code"] == "editor_receipt_pending"
    claim = db[COLLECTION].find_one({"request_id": request_id})
    assert intercepted == [claim["_id"]] and claim["state"] == "pending"

    # The guardian assents and a different command moves the lesson before the original receipt is recovered.
    url = f"/api/lessons/{lesson_id}/guardian-time-review"
    headers = h(guardian, "parent")
    proposal = client.get(url, headers=headers).json()
    assert client.post(url, headers=headers, json={
        "version": proposal["version"], "start_time": start, "confirm": True}).status_code == 200
    moved = command(client, lesson_id, "rs-applied-later", start)
    assert moved.status_code == 200 and "state" not in moved.json()["result"], moved.text
    receipt = client.get("/api/editor-commands/lesson_action/reschedule/" + request_id, headers=h())
    assert receipt.status_code == 200 and receipt.json()["result"] == expected, receipt.text
    assert db[COLLECTION].find_one({"_id": claim["_id"]})["reconciled_from_domain_proof"] is True
    lesson = db.lessons.find_one({"id": lesson_id})
    assert lesson["start_time"] == start and len(lesson["reschedule_history"]) == 1

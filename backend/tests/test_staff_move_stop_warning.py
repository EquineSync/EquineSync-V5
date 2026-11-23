"""A staff move during an active safety stop goes ahead with a warning (FF-15-R008 open item, founder Q4).

Founder, 18 Nov 2026 23:52:51Z (Founder Questions page): "Q4 warn": a staff move of a lesson whose horse or rider has an
active safety stop is allowed, with a warning on the staff screen. The staff reschedule read no stops at all before
(traced 17 Nov). The warning names only which of the two is stopped, never the stop's reason. Real app and MongoDB.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "barn_sw"
DAY = None  # the day after tomorrow, UTC (the barn's zone), read per test


@pytest.fixture(autouse=True)
def _day():
    global DAY
    DAY = (datetime.now(timezone.utc) + timedelta(days=2)).date()


def at(hour, minute=0, day=None):
    return datetime(*(day or DAY).timetuple()[:3], hour, minute, tzinfo=timezone.utc).isoformat()


def h(user="trainer_sw", role="trainer"):
    return {"Authorization": f"Bearer {create_token(user, role, BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    d = isolated_app_database
    d.barns.insert_one({"id": BARN, "name": "SW", "status": "active", "timezone": "UTC"})
    d.users.insert_one({"id": "trainer_sw", "email": "trainer_sw@example.test", "full_name": "Trainer SW", "role": "trainer",
                        "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                        "minor_status": "adult"})
    d.riders.insert_many([
        {"id": "r_ada", "barn_id": BARN, "full_name": "Ada", "minor_status": "adult", "age": 30, "status": "active"},
        {"id": "r_oli", "barn_id": BARN, "full_name": "Oli", "minor_status": "adult", "age": 31, "status": "active"}])
    d.horses.insert_many([{"id": "h_comet", "barn_id": BARN, "name": "Comet"}, {"id": "h_dash", "barn_id": BARN, "name": "Dash"}])
    d.lessons.insert_one({"id": "l_sw", "barn_id": BARN, "rider_id": "r_ada", "horse_id": "h_comet", "trainer_id": "trainer_sw",
                          "trainer_name": "Trainer SW", "start_time": at(9), "duration_min": 45, "status": "scheduled",
                          "location_name": "Indoor"})
    return d


def stop(db, subject, status="active", barn=BARN):
    db.safety_stops.insert_one({"id": f"ss_{subject}_{status}_{barn}", "barn_id": barn, "subject_id": subject,
                                "status": status, "reason": "Synthetic stop reason"})


def move(client, start):
    return client.post("/api/lessons/l_sw/reschedule", headers=h(), json={"start_time": start, "reason": "Synthetic move"})


def moved_with(client, db, start=None):
    start = start or at(11)
    response = move(client, start)
    assert response.status_code == 200, response.text
    assert db.lessons.find_one({"id": "l_sw"})["start_time"] == start  # the stop never refuses the staff move
    assert "Synthetic stop reason" not in response.text                # nor is its reason returned
    return response.json()


def test_a_stopped_horse_warns_and_the_lesson_still_moves(client, db):
    stop(db, "h_comet")
    assert moved_with(client, db)["safety_stop_warnings"] == [{"subject": "horse", "state": "stopped"}]


def test_a_stopped_rider_warns(client, db):
    stop(db, "r_ada", status="hard_stop")
    assert moved_with(client, db)["safety_stop_warnings"] == [{"subject": "rider", "state": "stopped"}]


def test_a_stopped_horse_and_rider_both_warn(client, db):
    stop(db, "h_comet")
    stop(db, "r_ada")
    assert moved_with(client, db)["safety_stop_warnings"] == [{"subject": "horse", "state": "stopped"},
                                                              {"subject": "rider", "state": "stopped"}]


def test_no_stop_a_lifted_stop_or_another_barns_stop_says_nothing(client, db):
    assert "safety_stop_warnings" not in moved_with(client, db, at(10))
    stop(db, "h_comet", status="lifted")
    stop(db, "r_ada", barn="barn_elsewhere")
    assert "safety_stop_warnings" not in moved_with(client, db, at(11))


def test_the_records_own_stop_flags_warn_as_a_booking_reads_them(client, db):
    db.horses.update_one({"id": "h_comet"}, {"$set": {"safety_stop_active": True}})
    db.riders.update_one({"id": "r_ada"}, {"$set": {"suitability_status": "Not_Suitable"}})
    assert moved_with(client, db)["safety_stop_warnings"] == [{"subject": "horse", "state": "stopped"},
                                                              {"subject": "rider", "state": "stopped"}]


def test_an_unreadable_safety_status_warns_that_it_could_not_be_read(client, db):
    db.horses.update_one({"id": "h_comet"}, {"$set": {"safety_stop_active": "yes"}})
    db.riders.update_one({"id": "r_ada"}, {"$set": {"suitability_status": 3}})
    assert moved_with(client, db)["safety_stop_warnings"] == [{"subject": "horse", "state": "unreadable"},
                                                              {"subject": "rider", "state": "unreadable"}]


def test_the_lessons_substitute_horse_and_rider_are_the_ones_read(client, db):
    db.lessons.update_one({"id": "l_sw"}, {"$set": {"substitute_horse_id": "h_dash", "substitute_rider_id": "r_oli"}})
    stop(db, "h_comet")
    stop(db, "r_ada")  # the planned pair no longer rides this lesson
    assert "safety_stop_warnings" not in moved_with(client, db, at(10))
    stop(db, "h_dash")
    stop(db, "r_oli")
    assert moved_with(client, db, at(11))["safety_stop_warnings"] == [{"subject": "horse", "state": "stopped"},
                                                                      {"subject": "rider", "state": "stopped"}]


def test_a_stop_on_a_horse_whose_row_cant_be_read_here_still_warns(client, db):
    # The stops collection names the horse even when its own row can't be read (as the family-move approval reads it).
    db.lessons.update_one({"id": "l_sw"}, {"$set": {"horse_id": "h_gone"}})
    stop(db, "h_gone")
    assert moved_with(client, db)["safety_stop_warnings"] == [{"subject": "horse", "state": "stopped"}]


def test_a_stop_on_a_rider_whose_row_cant_be_read_here_still_warns(client, db):
    # Reachable when the lesson names an adult student profile, which the guardian check reads; without one, the move
    # itself is refused as possibly a minor's.
    db.student_profiles.insert_one({"id": "s_gone", "barn_id": BARN, "minor_status": "adult"})
    db.lessons.update_one({"id": "l_sw"}, {"$set": {"rider_id": "r_gone", "student_profile_id": "s_gone"}})
    stop(db, "r_gone")
    assert moved_with(client, db)["safety_stop_warnings"] == [{"subject": "rider", "state": "stopped"}]


def test_a_failed_stop_read_warns_unreadable_and_the_move_goes_ahead(client, db, monkeypatch, caplog):
    # CodeRabbit, 19 Nov: a stop read that fails is a status that couldn't be read, never a failed move.
    from motor.motor_asyncio import AsyncIOMotorCollection
    from pymongo.errors import ServerSelectionTimeoutError
    real = AsyncIOMotorCollection.find_one

    def failing(self, *args, **kwargs):
        if self.name == "safety_stops":
            async def unreachable():
                raise ServerSelectionTimeoutError("synthetic stop read failure")
            return unreachable()
        return real(self, *args, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, "find_one", failing)
    with caplog.at_level("WARNING"):
        warnings = moved_with(client, db)["safety_stop_warnings"]
    assert warnings == [{"subject": "horse", "state": "unreadable"}, {"subject": "rider", "state": "unreadable"}]
    assert any("safety stops could not be read; the staff move went ahead" in r.getMessage() for r in caplog.records)


def test_a_move_to_a_past_time_is_a_correction_and_does_not_warn(client, db):
    stop(db, "h_comet")
    assert "safety_stop_warnings" not in moved_with(client, db, at(9, day=DAY - timedelta(days=4)))


def command(client, request_id, start):
    params = {"subject_id": "l_sw:reschedule", "record_id": "l_sw"}
    source = client.get("/api/editor-sources/lesson_action", headers=h(), params=params)
    assert source.status_code == 200, source.text
    return client.post("/api/editor-commands/lesson_action/reschedule", headers=h(), json={
        "request_id": request_id, "base_version": source.json()["source_version"],
        "context": {**params, "source_version": "everyday-editor:v1"},
        "data": {"target_id": "l_sw", "payload": {"start_time": start, "duration_min": 45, "reason": None}}})


def test_the_screens_path_carries_the_warning_to_the_receipt(client, db):
    stop(db, "h_comet")
    moved = command(client, "sw-cmd-0001", at(11))
    assert moved.status_code == 200, moved.text
    assert moved.json()["result"]["safety_stop_warnings"] == [{"subject": "horse", "state": "stopped"}]
    assert "Synthetic stop reason" not in moved.text
    assert db.lessons.find_one({"id": "l_sw"})["start_time"] == at(11)

"""FF-15-R009: a reviewed schedule proposal names recorded participant conflicts.

Real app and MongoDB. The barn has no timezone setting unless a test sets
one, so America/New_York applies: the proposed 2026-11-02 11:15 local for 30
minutes is 16:15Z to 16:45Z.
"""
from __future__ import annotations

from datetime import datetime

import pytest
from pymongo.errors import PyMongoError

from core import schedule_participant_availability as pa
from core.auth import create_token

BARN = "barn_pa"
ROOT = "/api/lesson-change-proposals"


def headers(user="trainer_pa", role="trainer"):
    return {"Authorization": f"Bearer {create_token(user, role, BARN)}", "Content-Type": "application/json"}


def seed(db, *, lesson=None, barn=None):
    db.barns.insert_one({"id": BARN, "name": "PA Barn", "status": "active", **(barn or {})})
    for uid, role in (("trainer_pa", "trainer"), ("admin_pa", "admin")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    db.riders.insert_one({"id": "rider", "barn_id": BARN, "full_name": "Adult Rider", "birthdate": "1990-01-01", "minor_status": "adult"})
    db.horses.insert_one({"id": "horse", "barn_id": BARN, "name": "Horse", "status": "active"})
    db.lessons.insert_one({"id": "lesson", "barn_id": BARN, "trainer_id": "trainer_pa", "rider_id": "rider", "horse_id": "horse",
                           "start_time": "2026-11-02T14:00:00Z", "duration_min": 30, "status": "scheduled", "updated_at": "v1",
                           **(lesson or {})})
    for uid in ("trainer_pa", "admin_pa"):
        db.ai_draft_sources.insert_one({"id": f"source_{uid}", "user_id": uid, "barn_id": BARN, "source_type": "lesson_schedule",
                                        "sha256": "a" * 64, "status": "uploaded"})
        db.ai_draft_jobs.insert_one({"id": f"job_{uid}", "user_id": uid, "barn_id": BARN, "source_type": "lesson_schedule",
                                     "source_id": f"source_{uid}", "source_sha256": "a" * 64, "status": "draft_ready",
                                     "draft_result": {"draft_schedule_candidates": [{"date": "2026-11-02", "start_time": "11:15"}]}})


def selection(user="trainer_pa", **changes):
    return {"job_id": f"job_{user}", "lesson_id": "lesson", "candidate_index": 0, "proposed_date": "2026-11-02",
            "proposed_time": "11:15", "duration_min": 30, "arena_name": "Indoor", "reason": "Review the recorded time.", **changes}


def other(**fields):
    row = {"id": "other", "barn_id": BARN, "trainer_id": "someone", "rider_id": "someone", "horse_id": "someone",
           "start_time": "2026-11-02T16:30:00Z", "duration_min": 30, "status": "scheduled", "updated_at": "o1"}
    row.update(fields)
    return row


def session(**fields):
    row = {"id": "session", "barn_id": BARN, "trainer_id": "someone", "horse_id": "someone",
           "date": "2026-11-02T16:00:00Z", "discipline": "flatwork"}
    row.update(fields)
    return row


def context(client, user="trainer_pa", role="trainer", **changes):
    response = client.post(ROOT + "/context", headers=headers(user, role), json=selection(user, **changes))
    assert response.status_code == 200, response.text
    return response.json()


def states(view):
    return {s: view["participants"]["subjects"][s]["state"] for s in pa.SUBJECTS}


def confirm(client, view):
    return client.post(ROOT + "/confirm", headers=headers(), json={
        **selection(), "request_id": "request-one", "expected_output_version": view["output_version"],
        "context_version": view["context_version"], "confirm_review": True})


def test_no_other_rows_reports_no_recorded_conflict_never_available(client, isolated_app_database):
    seed(isolated_app_database)
    view = context(client)
    assert states(view) == {"trainer": pa.CLEAR, "horse": pa.CLEAR, "rider": pa.CLEAR}
    assert view["participants"]["personal_availability"] == "not_recorded"
    assert view["blockers"] == ["scheduling_agreement_required"]


@pytest.mark.parametrize("fields,subject", [
    ({"trainer_id": "trainer_pa"}, "trainer"), ({"horse_id": "horse"}, "horse"),
    ({"rider_id": "rider"}, "rider"), ({"substitute_horse_id": "horse"}, "horse"),
    ({"start_time": datetime(2026, 11, 2, 16, 30), "trainer_id": "trainer_pa"}, "trainer"),  # BSON date
])
def test_overlapping_lesson_is_a_recorded_conflict(client, isolated_app_database, fields, subject):
    seed(isolated_app_database)
    isolated_app_database.lessons.insert_one(other(**fields))
    view = context(client)
    assert view["participants"]["subjects"][subject] == {"state": pa.CONFLICT, "conflict_count": 1}
    assert [s for s, state in states(view).items() if state != pa.CLEAR] == [subject]
    assert view["blockers"] == ["scheduling_agreement_required", "participant_conflict_review_required"]
    assert "other" not in str(view["participants"]) and "someone" not in str(view["participants"])


def test_substituted_away_participant_does_not_conflict(client, isolated_app_database):
    seed(isolated_app_database)
    isolated_app_database.lessons.insert_one(other(horse_id="horse", substitute_horse_id="spare"))
    assert states(context(client))["horse"] == pa.CLEAR


@pytest.mark.parametrize("fields", [
    {"status": "cancelled"}, {"cancelled": True}, {"status": "completed"}, {"completed": True},
    {"start_time": "2026-11-02T15:45:00Z"},  # ends exactly when the proposal starts
    {"start_time": "2026-11-02T16:45:00Z"},  # starts exactly when the proposal ends
    {"start_time": "2026-11-03T16:30:00Z"},  # next day
    {"barn_id": "foreign"},
])
def test_inactive_adjacent_other_day_or_foreign_lessons_do_not_conflict(client, isolated_app_database, fields):
    seed(isolated_app_database)
    isolated_app_database.lessons.insert_one(other(trainer_id="trainer_pa", **fields))
    assert states(context(client))["trainer"] == pa.CLEAR


@pytest.mark.parametrize("fields", [{"start_time": "next tuesday"}, {"start_time": "2026-11-02T16:30:00"},
                                    {"start_time": "2026-11-02"}, {"start_time": None}, {"duration_min": "30"},
                                    {"duration_min": 0}, {"start_time": datetime(9999, 12, 31, 23, 59), "duration_min": 480},
                                    {"start_time": "2026-11-01T23:30:00"},  # naive, adjacent day
                                    {"start_time": "2026-11-02T10:00:00Z", "duration_min": None}])  # could run to 18:00Z
def test_unreadable_lesson_on_the_day_is_unknown_not_clear(client, isolated_app_database, fields):
    seed(isolated_app_database)
    # The year-9999 BSON date overflows while computing its end; that must not 500.
    isolated_app_database.lessons.insert_one(other(rider_id="rider", **fields))
    view = context(client)
    assert states(view)["rider"] == pa.UNKNOWN
    assert view["blockers"] == ["scheduling_agreement_required", "participant_availability_unknown"]


def test_unreadable_lesson_time_on_another_day_does_not_block(client, isolated_app_database):
    seed(isolated_app_database)
    isolated_app_database.lessons.insert_one(other(rider_id="rider", start_time="2026-10-05T16:30:00"))
    assert states(context(client))["rider"] == pa.CLEAR


@pytest.mark.parametrize("fields,expected", [
    ({"trainer_id": "trainer_pa"}, pa.UNKNOWN),                              # same day, no duration
    ({"horse_id": "horse", "date": "2026-11-02"}, pa.UNKNOWN),               # bare date, same day
    ({"horse_id": "horse", "date": "2026-11-03T16:00:00Z"}, pa.CLEAR),       # other day
    ({"horse_id": "horse", "date": "2026-01-01T09:00:00Z"}, pa.CLEAR),       # history
    ({"horse_id": "horse", "barn_id": "foreign"}, pa.CLEAR),
    ({"horse_id": "horse", "status": "cancelled"}, pa.CLEAR),
])
def test_training_sessions_have_a_day_not_a_window(client, isolated_app_database, fields, expected):
    seed(isolated_app_database)
    isolated_app_database.training.insert_one(session(**fields))
    subject = "trainer" if "trainer_id" in fields else "horse"
    assert states(context(client))[subject] == expected


def test_conflict_wins_over_unknown_for_the_same_subject(client, isolated_app_database):
    seed(isolated_app_database)
    isolated_app_database.lessons.insert_many([other(id="bad", rider_id="rider", start_time="bad"),
                                               other(id="hit", rider_id="rider")])
    assert context(client)["participants"]["subjects"]["rider"] == {"state": pa.CONFLICT, "conflict_count": 1}


def test_lesson_without_horse_reports_horse_not_applicable(client, isolated_app_database):
    seed(isolated_app_database)
    isolated_app_database.lessons.update_one({"id": "lesson"}, {"$unset": {"horse_id": ""}})
    view = context(client)
    assert states(view)["horse"] == pa.NOT_APPLICABLE
    assert view["blockers"] == ["scheduling_agreement_required"]


def test_lesson_without_trainer_reports_trainer_unknown(client, isolated_app_database):
    seed(isolated_app_database)
    isolated_app_database.lessons.update_one({"id": "lesson"}, {"$unset": {"trainer_id": ""}})
    view = context(client, user="admin_pa", role="admin")
    assert states(view)["trainer"] == pa.UNKNOWN
    assert "participant_availability_unknown" in view["blockers"]


def test_barn_timezone_decides_the_window(client, isolated_app_database):
    seed(isolated_app_database, barn={"timezone": "UTC"})
    isolated_app_database.lessons.insert_one(other(trainer_id="trainer_pa", start_time="2026-11-02T11:15:00Z"))
    assert states(context(client))["trainer"] == pa.CONFLICT


def test_default_zone_window_uses_new_york(client, isolated_app_database):
    seed(isolated_app_database)
    isolated_app_database.lessons.insert_one(other(trainer_id="trainer_pa", start_time="2026-11-02T11:15:00Z"))
    assert states(context(client))["trainer"] == pa.CLEAR


def test_far_east_zone_reads_the_previous_utc_day(client, isolated_app_database):
    seed(isolated_app_database, barn={"timezone": "Pacific/Kiritimati"})  # UTC+14: 11:15 local is 21:15Z the day before
    isolated_app_database.lessons.insert_one(other(trainer_id="trainer_pa", start_time="2026-11-01T21:20:00Z"))
    assert states(context(client))["trainer"] == pa.CONFLICT


def test_fall_back_window_is_start_plus_duration_not_wall_clock(client, isolated_app_database):
    # 2026-11-01 01:30 New York (first, EDT) for 60 minutes is 05:30Z to 06:30Z.
    seed(isolated_app_database)
    isolated_app_database.lessons.insert_one(other(trainer_id="trainer_pa", start_time="2026-11-01T06:45:00Z"))
    view = context(client, proposed_date="2026-11-01", proposed_time="01:30", duration_min=60)
    assert states(view)["trainer"] == pa.CLEAR


def test_invalid_barn_timezone_is_unknown(client, isolated_app_database):
    seed(isolated_app_database, barn={"timezone": "Mars/Olympus"})
    view = context(client)
    assert set(states(view).values()) == {pa.UNKNOWN}


def test_truncated_read_is_unknown(client, isolated_app_database):
    seed(isolated_app_database)
    isolated_app_database.training.insert_many([session(id=f"s{n:04d}", horse_id="horse", date="2026-11-03T09:00:00Z")
                                                for n in range(pa.ROW_LIMIT + 1)])
    assert states(context(client))["horse"] == pa.UNKNOWN


@pytest.mark.parametrize("target", ["find_barn_doc", "barn_filter"])
def test_read_failure_is_unknown_for_every_subject(client, isolated_app_database, monkeypatch, target):
    seed(isolated_app_database)
    def broken(*args, **kwargs): raise PyMongoError("down")
    monkeypatch.setattr(pa, target, broken)
    view = context(client)
    assert set(states(view).values()) == {pa.UNKNOWN}
    assert "participant_availability_unknown" in view["blockers"]


@pytest.mark.parametrize("change", [{"start_time": "2026-11-02T16:20:00Z"}, {"status": "cancelled"}])
def test_deciding_row_change_after_review_rejects_confirmation(client, isolated_app_database, change):
    seed(isolated_app_database)
    isolated_app_database.lessons.insert_one(other(trainer_id="trainer_pa"))
    view = context(client)
    isolated_app_database.lessons.update_one({"id": "other"}, {"$set": change})
    response = confirm(client, view)
    assert response.status_code == 201 and response.json()["state"] == "rejected", response.text
    assert response.json()["calendar_changed"] is False


def test_row_moving_into_the_window_after_review_rejects_confirmation(client, isolated_app_database):
    seed(isolated_app_database)
    isolated_app_database.lessons.insert_one(other(trainer_id="trainer_pa", start_time="2026-11-02T09:00:00Z"))
    view = context(client)
    isolated_app_database.lessons.update_one({"id": "other"}, {"$set": {"start_time": "2026-11-02T16:30:00Z"}})
    assert confirm(client, view).json()["state"] == "rejected"


def test_unrelated_row_change_does_not_make_the_review_stale(client, isolated_app_database):
    seed(isolated_app_database)
    isolated_app_database.lessons.insert_one(other(trainer_id="trainer_pa", start_time="2026-11-02T09:00:00Z"))
    view = context(client)
    isolated_app_database.lessons.update_one({"id": "other"}, {"$set": {"updated_at": "o2", "start_time": "2026-11-02T08:00:00Z"}})
    response = confirm(client, view)
    assert response.json()["state"] == "held_for_agreement", response.text
    assert response.json()["reviewed_context"]["participants"]["subjects"]["trainer"]["state"] == pa.CLEAR


def test_conflict_is_retained_in_the_held_proposal_and_changes_nothing(client, isolated_app_database):
    seed(isolated_app_database)
    isolated_app_database.lessons.insert_one(other(horse_id="horse"))
    before = sorted(isolated_app_database.lessons.find({}, {"_id": 0}), key=lambda r: r["id"])
    row = confirm(client, context(client)).json()
    assert row["state"] == "held_for_agreement" and row["calendar_changed"] is False and row["messages_sent"] is False
    assert "participant_conflict_review_required" in row["reviewed_context"]["blockers"]
    assert sorted(isolated_app_database.lessons.find({}, {"_id": 0}), key=lambda r: r["id"]) == before
    assert isolated_app_database.lesson_change_proposals.count_documents({}) == 1


def test_malformed_status_is_not_inactive(client, isolated_app_database):
    seed(isolated_app_database)
    isolated_app_database.lessons.insert_one(other(rider_id="rider", status=["cancelled"]))
    assert states(context(client))["rider"] == pa.CONFLICT


def test_unreadable_length_far_before_the_window_does_not_block(client, isolated_app_database):
    seed(isolated_app_database)
    isolated_app_database.lessons.insert_one(other(rider_id="rider", start_time="2026-11-02T05:00:00Z", duration_min="long"))
    assert states(context(client))["rider"] == pa.CLEAR  # even 480 minutes ends at 13:00Z


def test_offset_timestamps_are_compared_as_instants(client, isolated_app_database):
    seed(isolated_app_database)
    isolated_app_database.lessons.insert_one(other(trainer_id="trainer_pa", start_time="2026-11-02T11:30:00-05:00"))
    assert states(context(client))["trainer"] == pa.CONFLICT


def test_spring_forward_gap_time_is_read_deterministically(client, isolated_app_database):
    # 2026-03-08 02:30 does not exist in New York; zoneinfo reads it at the
    # pre-transition offset (EST), 07:30Z, the same way on every read.
    seed(isolated_app_database)
    isolated_app_database.lessons.insert_one(other(trainer_id="trainer_pa", start_time="2026-03-08T07:35:00Z"))
    view = context(client, proposed_date="2026-03-08", proposed_time="02:30")
    assert states(view)["trainer"] == pa.CONFLICT


@pytest.mark.parametrize("field", ["horse_id", "rider_id"])
def test_malformed_participant_id_on_the_lesson_is_unknown(client, isolated_app_database, field):
    seed(isolated_app_database, lesson={field: {"id": "x"}})
    view = context(client, user="admin_pa", role="admin")
    assert states(view)[field[:-3]] == pa.UNKNOWN


def test_lesson_truncation_is_unknown(client, isolated_app_database):
    seed(isolated_app_database)
    isolated_app_database.lessons.insert_many([other(id=f"l{n:04d}", trainer_id="trainer_pa", start_time="2026-11-03T09:00:00Z")
                                               for n in range(pa.ROW_LIMIT + 1)])
    assert states(context(client))["trainer"] == pa.UNKNOWN


def test_non_mongo_failure_is_unknown_not_500(client, isolated_app_database, monkeypatch):
    seed(isolated_app_database)
    async def broken(*args, **kwargs): raise RuntimeError("decode")
    monkeypatch.setattr(pa, "find_barn_doc", broken)
    assert set(states(context(client)).values()) == {pa.UNKNOWN}


def test_same_day_session_added_after_review_rejects_confirmation(client, isolated_app_database):
    seed(isolated_app_database)
    view = context(client)
    isolated_app_database.training.insert_one(session(horse_id="horse"))
    assert confirm(client, view).json()["state"] == "rejected"



def test_a_trainers_older_lesson_named_only_by_trainer_user_id_still_conflicts(client, isolated_app_database):
    """Older lessons carry the trainer only as trainer_user_id; the lesson routes treat that as the trainer."""
    seed(isolated_app_database)
    row = other(trainer_user_id="trainer_pa")
    row.pop("trainer_id")
    isolated_app_database.lessons.insert_one(row)
    view = context(client)
    assert view["participants"]["subjects"]["trainer"] == {"state": pa.CONFLICT, "conflict_count": 1}


def test_a_lesson_moved_that_names_its_trainer_only_by_trainer_user_id_is_checked_for_that_trainer(client, isolated_app_database):
    seed(isolated_app_database, lesson={"trainer_id": None, "trainer_user_id": "trainer_pa"})
    isolated_app_database.lessons.update_one({"id": "lesson"}, {"$unset": {"trainer_id": ""}})
    isolated_app_database.lessons.insert_one(other(trainer_id="trainer_pa"))
    view = context(client)
    assert view["participants"]["subjects"]["trainer"] == {"state": pa.CONFLICT, "conflict_count": 1}


def test_effective_participants_prefers_substitute_then_trainer_id_then_trainer_user_id():
    assert pa.effective_participants({"trainer_user_id": "legacy"})["trainer"] == "legacy"
    assert pa.effective_participants({"trainer_id": "t", "trainer_user_id": "legacy"})["trainer"] == "t"
    assert pa.effective_participants({"substitute_trainer_id": "s", "trainer_id": "t"})["trainer"] == "s"
    assert pa.effective_participants({"horse_id": "h"})["horse"] == "h"

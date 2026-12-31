"""FF-13-R002 C2: a ride its rider added from their own device (FF-48-R005) on a horse's program week.

Fences: only the enrolled horse's rides, only on days a program runs, only to people the week already admits who may
also read the horse's training log, and never the rider: a reader sees "a ride" and its length, as the log shows it.
Rides are made through the real rider-health routes (a saved ride, then the add route). Real app and MongoDB.
"""
from __future__ import annotations

import uuid

import pytest

from core import rider_health as rh
from core import rider_ride_entries as entries
from core import training_program_week as program_week
from core.auth import create_token
from test_training_program_week import BARN, MON, db, h, ok  # noqa: F401

RIDER = "rider_wk"
RIDER_NAME = "Synthetic Lesson Rider"


def rider_headers(user):
    role = "rider" if user == RIDER else "horse_owner"
    return {"Authorization": f"Bearer {create_token(user, role, BARN)}"}


@pytest.fixture
def rides_db(db, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AI_FEATURES", "rider_health")
    monkeypatch.setattr(rh, "_indexed", False)
    monkeypatch.setattr(entries, "_indexed", False)
    db.users.insert_one({"id": RIDER, "email": f"{RIDER}@example.test", "full_name": RIDER_NAME, "role": "rider",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult", "birthdate": "1990-04-02"})
    # The rider rides Apple in a lesson on Tuesday and Thursday, so their saved ride may go on Apple's log (RH-1).
    db.student_profiles.insert_one({"id": "sp_wk", "barn_id": BARN, "linked_user_id": RIDER})
    db.riders.insert_one({"id": "rider_rec_wk", "barn_id": BARN, "student_profile_id": "sp_wk", "name": RIDER_NAME})
    for lesson_id, start in (("l_ride_tue", "2026-11-03T16:00:00Z"), ("l_ride_thu", "2026-11-05T16:00:00Z")):
        db.lessons.insert_one({"id": lesson_id, "barn_id": BARN, "rider_id": "rider_rec_wk", "horse_id": "h1",
                               "trainer_id": "trainer_wk", "trainer_name": "T", "start_time": start, "duration_min": 45,
                               "status": "scheduled"})
    db.horses.update_one({"id": "h1"}, {"$set": {"trainer_id": "trainer_wk"}})
    return db


def landed(response):
    assert response.status_code in (200, 201), response.text
    return response.json()


def add_ride(client, user, started, ended, horse="h1"):
    """A saved ride through the rider's own routes, then added to the horse's training log. Returns the entry id."""
    hd = rider_headers(user)
    landed(client.post("/api/rider-health/consents", headers=hd, json={
        "request_id": uuid.uuid4().hex, "data_type": "workout", "action": "grant",
        "consent_text_version": rh.CURRENT_TEXT_VERSION}))
    sid = landed(client.post("/api/rider-health/sessions", headers=hd, json={
        "client_session_id": uuid.uuid4().hex, "platform": "ios_healthkit", "device": "apple_watch",
        "started_at": started, "app_version": "1.0"}))["session"]["id"]
    landed(client.put(f"/api/rider-health/sessions/{sid}/segments/segment_0001", headers=hd,
                      json={"started_at": started, "ended_at": ended, "state": "complete"}))
    landed(client.post(f"/api/rider-health/sessions/{sid}/close", headers=hd, json={"ended_at": ended}))
    draft = landed(client.get(f"/api/rider-health/sessions/{sid}/ride-draft", headers=hd))["draft"]
    landed(client.post(f"/api/rider-health/sessions/{sid}/ride-draft/confirm", headers=hd,
                       json={"request_id": uuid.uuid4().hex, "version": draft["version"]}))
    return landed(client.post(f"/api/rider-health/sessions/{sid}/ride-entries", headers=hd,
                              json={"request_id": uuid.uuid4().hex, "horse_id": horse}))["entry"]["id"]


def week(client, user="owner_wk", rides=True):
    query = f"week_of={MON}" + ("&rides=shown" if rides else "")
    return client.get(f"/api/horses/h1/training-week?{query}", headers=h(user))


def rides_by_day(view):
    return {d["date"]: [s for s in d["sessions"] if s["kind"] == "ride_entry"] for d in view["days"]}


@pytest.fixture
def two_rides(client, rides_db):
    # Tuesday 8:00 to 9:00 in Chicago, by the lesson rider; Thursday 45 minutes, by the owner on their own horse.
    lesson_ride = add_ride(client, RIDER, "2026-11-03T14:00:00+00:00", "2026-11-03T15:00:00+00:00")
    own_ride = add_ride(client, "owner_wk", "2026-11-05T14:00:00+00:00", "2026-11-05T14:45:00+00:00")
    return lesson_ride, own_ride


def test_an_owner_sees_each_ride_on_its_day_with_its_length_and_never_its_rider(client, two_rides):
    lesson_ride, own_ride = two_rides
    response = week(client)
    view = ok(response)
    found = rides_by_day(view)
    assert found["2026-11-03"] == [{"kind": "ride_entry", "id": lesson_ride, "duration_min": 60, "counts_toward_review": True}]
    assert found["2026-11-05"] == [{"kind": "ride_entry", "id": own_ride, "duration_min": 45, "counts_toward_review": True}]
    assert sum(len(v) for v in found.values()) == 2
    # Another rider's ride never carries who rode, their records or the ride it came from.
    for secret in (RIDER, RIDER_NAME, "rider_rec_wk", "sp_wk", "session_id", "rider_user_id", "heart_rate"):
        assert secret not in response.text, secret
    assert view["limits"][1] == program_week.RIDES_SHOWN
    assert "Owner rides are not recorded" not in response.text


def test_the_horses_own_trainer_sees_the_rides_and_a_day_with_a_lesson_and_a_ride_is_flagged(client, two_rides):
    view = ok(week(client, user="trainer_wk"))
    tuesday = next(d for d in view["days"] if d["date"] == "2026-11-03")
    assert [s["kind"] for s in tuesday["sessions"]] == ["lesson", "ride_entry"]
    assert tuesday["review"] == "More than one session is recorded for this day; a person should check it."
    assert RIDER_NAME not in str(view) and RIDER not in str(view)
    assert view["limits"][1] == program_week.RIDES_SHOWN


def test_a_program_trainer_who_is_not_the_horses_own_trainer_gets_no_rides(client, two_rides):
    """trainer_2 runs a program for Apple but the training log admits only the horse's own trainer among trainers."""
    response = week(client, user="trainer_2")
    view = ok(response)
    assert all(not found for found in rides_by_day(view).values())
    for ride_id in two_rides:
        assert ride_id not in response.text
    assert view["limits"][1] == program_week.RIDES_NOT_FOR_THIS_READER
    # The week's own readers are unchanged: management with no program here still gets no week.
    assert week(client, user="manager_wk").status_code == 404


def test_barn_management_sees_a_ride_on_a_day_it_reads_only_as_a_ride(client, two_rides):
    """FF-13-R002 C3 (ruled 24 Dec 2026): management reads, in an app that shows days off, every day only as present."""
    response = client.get(f"/api/horses/h1/training-week?week_of={MON}&rides=shown&days_off=shown", headers=h("manager_wk"))
    view = ok(response)
    found = rides_by_day(view)
    masked = [{"kind": "ride_entry", "duration_min": None, "counts_toward_review": True}]
    assert found["2026-11-03"] == masked and found["2026-11-05"] == masked
    for ride_id in two_rides:
        assert ride_id not in response.text
    assert view["limits"][1] == program_week.RIDES_SHOWN


def test_a_ride_on_a_day_no_program_runs_is_left_out(client, two_rides, rides_db):
    rides_db.training_enrollments.update_many({"horse_id": "h1"}, {"$set": {"effective_from": "2026-11-04"}})
    found = rides_by_day(ok(week(client)))
    assert found["2026-11-03"] == [] and [r["duration_min"] for r in found["2026-11-05"]] == [45]
    rides_db.training_enrollments.update_many({"horse_id": "h1"}, {"$set": {"state": "proposed"}})
    assert all(not found for found in rides_by_day(ok(week(client))).values())


def test_only_the_horses_rides_are_shown(client, rides_db):
    rides_db.horses.update_one({"id": "h2"}, {"$set": {"owner_id": "owner_wk"}})
    add_ride(client, "owner_wk", "2026-11-05T14:00:00+00:00", "2026-11-05T15:00:00+00:00", horse="h2")
    assert all(not found for found in rides_by_day(ok(week(client))).values())


def test_a_removed_ride_and_a_deleted_riders_ride_are_not_shown(client, two_rides, rides_db):
    lesson_ride, own_ride = two_rides
    landed(client.post(f"/api/rider-health/ride-entries/{own_ride}/remove", headers=rider_headers("owner_wk"), json={}))
    assert [r["id"] for v in rides_by_day(ok(week(client))).values() for r in v] == [lesson_ride]
    # A deleted account's entries wait for the purge (or a legal hold) and are shown to no one, as on the log.
    rides_db.users.update_one({"id": RIDER}, {"$set": {"account_status": "deleted"}})
    assert all(not found for found in rides_by_day(ok(week(client))).values())


def test_an_older_app_gets_the_week_as_before_and_the_switch_hides_rides(client, two_rides, monkeypatch):
    old = ok(week(client, rides=False))
    assert all(not found for found in rides_by_day(old).values())
    assert old["limits"][1] == program_week.RIDES_NOT_IN_THIS_APP
    monkeypatch.setenv("AI_FEATURES", "")
    off = ok(week(client))
    assert all(not found for found in rides_by_day(off).values())
    assert off["limits"][1] == program_week.LIMITS[1] and "Owner rides are not recorded" in off["limits"][1]
    # FF-13-R002 C3: this read asks for no days off, so it is told they are not shown here (not that none are recorded).
    assert off["limits"][2] == program_week.DAYS_OFF_NOT_IN_THIS_APP
    assert [off["limits"][0], off["limits"][3]] == [program_week.LIMITS[0], program_week.LIMITS[3]]

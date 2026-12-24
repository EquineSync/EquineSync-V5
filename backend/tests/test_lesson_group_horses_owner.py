"""Group lessons, part B: a horse's owner side reads the group lessons the horse is in, with the other horses.

Each horse's owners can see which horses were together in a group lesson, and it is never hidden from them. The read
names the other horses and counts the riders, but never names a rider (core/lesson_group_horses).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import test_lesson_group_openings as gt
from core.auth import create_token

db = gt.db

LESSON_KEYS = {"date", "start_time", "duration_min", "trainer_name", "past", "together", "planned_with",
               "horses_not_chosen", "riders_booked"}


def person(db, uid, role="horse_owner", barn=gt.BARN):
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": f"Person {uid}", "role": role,
                         "barn_id": barn, "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult"})


def horse(db, horse_id, name, owner, barn=gt.BARN, **fields):
    person(db, owner, barn=barn)
    db.horses.insert_one({"id": horse_id, "barn_id": barn, "name": name, "status": "active", "owner_id": owner, **fields})


def read(client, uid, horse_id, role="horse_owner", before=None):
    headers = {"Authorization": f"Bearer {create_token(uid, role, gt.BARN)}"}
    return client.get(f"/api/horses/{horse_id}/group-lessons", headers=headers, params={"before": before} if before else None)


def lessons(client, uid, horse_id, **kw):
    return gt.ok(read(client, uid, horse_id, **kw))["lessons"]


def ride(db, rider, **fields):
    db.lessons.update_one({"rider_id": rider, "group_opening_id": {"$exists": True}}, {"$set": fields})


def record(db, rider, attendance, horse_id=None, start=None):
    row = db.lessons.find_one({"rider_id": rider, "group_opening_id": {"$exists": True}})
    db.lessons.update_one({"id": row["id"]}, {"$push": {"actuals_history": {
        "request_id": f"act-{rider}-{attendance}", "actual_horse_id": horse_id, "attendance": attendance,
        "lesson_start_time": start or row["start_time"]}}})


@pytest.fixture
def two(client, db):
    """A group lesson with Ada on Zephyr and Tia on Bramble, two families' horses."""
    from core.minor_safety import WORKFLOW_LESSON_READY, student_workflow_scope
    opening = gt.ok(gt.make_group(client))
    gt.ok(gt.join(client, opening))
    # Tia is a minor: her guardian joins her once the lesson consent stands, as in test_lesson_group_openings.
    db.guardian_workflow_consents.insert_one({
        "id": "consent_m", "barn_id": gt.BARN, "student_profile_id": "s_m", "guardian_user_id": "guardian_g",
        "workflow": WORKFLOW_LESSON_READY, "scope_reference": student_workflow_scope("s_m", WORKFLOW_LESSON_READY),
        "policy_version": "lesson-ready-v1", "status": "granted", "version": 1})
    gt.ok(gt.join(client, opening, rider="r_m", user="guardian_g"))
    horse(db, "h_z", "Zephyr", "owner_z")
    horse(db, "h_b", "Bramble", "owner_b", barn_name="Bram")
    ride(db, "r_a", horse_id="h_z")
    ride(db, "r_m", horse_id="h_b")
    return opening


def test_an_owner_with_no_rider_in_the_lesson_reads_the_other_horses_and_never_a_rider(client, db, two):
    response = read(client, "owner_z", "h_z")
    [lesson] = gt.ok(response)["lessons"]
    assert set(lesson) == LESSON_KEYS
    assert (lesson["date"], lesson["past"], lesson["planned_with"], lesson["together"]) == (gt.DAY3.isoformat(), False, ["Bram"], [])
    assert (lesson["horses_not_chosen"], lesson["riders_booked"]) == (0, 2)
    for private in ("Ada", "Tia", "Amberly", "Thorn", "r_a", "r_m", "guardian_g", "h_b"):
        assert private not in response.text
    assert [row["planned_with"] for row in lessons(client, "owner_b", "h_b")] == [["Zephyr"]]
    assert response.headers["Cache-Control"] == "private, no-store"


def test_hidden_rider_names_and_hidden_notes_hide_no_horse(client, db, two):
    gt.ok(gt.patch(client, two, show_names=False))
    db.lessons.update_many({"group_opening_id": two["id"]}, {"$set": {"owner_visible": False, "notes": "Private note"}})
    response = read(client, "owner_z", "h_z")
    assert [row["planned_with"] for row in gt.ok(response)["lessons"]] == [["Bram"]]
    assert "Private note" not in response.text


def test_the_lessons_horse_is_the_recorded_one_then_the_substitute(client, db, two):
    horse(db, "h_n", "Nettle", "owner_n")
    ride(db, "r_m", substitute_horse_id="h_n")
    assert lessons(client, "owner_b", "h_b") == []  # swapped out before the lesson: not in it
    assert [row["planned_with"] for row in lessons(client, "owner_n", "h_n")] == [["Zephyr"]]
    # A horse recorded for an earlier start of the lesson, before it moved, isn't this one's.
    record(db, "r_m", "attended", "h_b", start="2026-01-05T10:00:00+00:00")
    assert lessons(client, "owner_b", "h_b") == []
    record(db, "r_m", "attended", "h_b")
    assert [row["planned_with"] for row in lessons(client, "owner_b", "h_b")] == [["Zephyr"]]
    assert lessons(client, "owner_n", "h_n") == []


def test_no_horse_yet_is_counted_and_a_cancel_or_no_show_rides_no_horse(client, db, two):
    ride(db, "r_m", horse_id=None)
    [lesson] = lessons(client, "owner_z", "h_z")
    assert (lesson["planned_with"], lesson["horses_not_chosen"], lesson["riders_booked"]) == ([], 1, 2)
    ride(db, "r_m", horse_id="h_b")
    record(db, "r_m", "no_show", None)
    assert lessons(client, "owner_b", "h_b") == []
    [lesson] = lessons(client, "owner_z", "h_z")
    assert (lesson["planned_with"], lesson["horses_not_chosen"]) == ([], 0)
    ride(db, "r_m", cancelled=True, status="cancelled")
    assert lessons(client, "owner_z", "h_z")[0]["riders_booked"] == 1


def test_a_past_lesson_says_together_only_where_both_are_recorded_and_a_closed_opening_hides_nothing(client, db, two):
    past = (datetime.now(timezone.utc) - timedelta(days=7)).replace(microsecond=0)
    for rider, horse_id in (("r_a", "h_z"), ("r_m", "h_b")):
        gt.lesson(db, f"past-{rider}", rider=rider, start=past.isoformat(), group_opening_id=two["id"],
                  group_date=past.date().isoformat(), horse_id=horse_id)
    db.lesson_openings.update_one({"id": two["id"]}, {"$set": {"status": "closed"}})
    [_, earlier] = lessons(client, "owner_z", "h_z")
    assert (earlier["past"], earlier["together"], earlier["planned_with"]) == (True, [], ["Bram"])
    for lid in ("past-r_a", "past-r_m"):
        db.lessons.update_one({"id": lid}, {"$push": {"actuals_history": {
            "request_id": "act-" + lid, "actual_horse_id": None, "attendance": "attended", "lesson_start_time": past.isoformat()}}})
        shown = lessons(client, "owner_z", "h_z")[1]
        # Together only once both bookings are recorded as attended.
        assert (shown["together"], shown["planned_with"]) == ((["Bram"], []) if lid == "past-r_m" else ([], ["Bram"]))


def test_the_owner_side_and_a_current_lessee_read_it_and_no_one_else(client, db, two):
    person(db, "co_owner")
    db.horses.update_one({"id": "h_z"}, {"$set": {"secondary_owner_ids": ["co_owner"]}})
    assert lessons(client, "co_owner", "h_z")
    person(db, "lessee_z", role="rider")
    ends = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    db.horses.update_one({"id": "h_z"}, {"$set": {"lessee_user_ids": ["lessee_z"]}})
    db.horse_access_grants.insert_one({"id": "lease-1", "horse_id": "h_z", "barn_id": gt.BARN, "grant_type": "lessee",
                                       "grantee_user_id": "lessee_z", "status": "active", "ends_at": ends})
    assert lessons(client, "lessee_z", "h_z", role="rider")
    db.horse_access_grants.update_one({"id": "lease-1"}, {"$set": {"ends_at": "2026-01-01T00:00:00+00:00"}})
    assert read(client, "lessee_z", "h_z", role="rider").status_code == 404
    person(db, "stranger_o")
    for uid, role in (("stranger_o", "horse_owner"), ("owner_b", "horse_owner"), ("trainer_g", "trainer"),
                      ("manager_g", "barn_manager"), ("guardian_g", "parent")):
        assert read(client, uid, "h_z", role=role).status_code == 404, uid
    person(db, "owner_far")  # an owner in this barn, of a horse kept in another
    db.horses.insert_one({"id": "h_far", "barn_id": "another-barn", "name": "Faraway", "status": "active", "owner_id": "owner_far"})
    assert read(client, "owner_far", "h_far").status_code == 404
    assert read(client, "owner_z", "h_missing").status_code == 404


def test_without_group_lessons_the_read_is_not_there(client, db, two, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    assert read(client, "owner_z", "h_z").status_code == 404


def test_fifty_a_page_newest_first_and_the_next_page_has_the_rest(client, db, two):
    first = datetime(2026, 1, 1, 10, tzinfo=timezone.utc)
    for n in range(51):
        start = first + timedelta(days=n)
        gt.lesson(db, f"old-{n}", rider="r_a", start=start.isoformat(), group_opening_id=two["id"],
                  group_date=start.date().isoformat(), horse_id="h_z")
    page = gt.ok(read(client, "owner_z", "h_z"))
    assert len(page["lessons"]) == 50 and page["lessons"][0]["date"] == gt.DAY3.isoformat()
    assert page["lessons"][-1]["date"] == (first + timedelta(days=2)).date().isoformat()
    rest = gt.ok(read(client, "owner_z", "h_z", before=page["next_before"]))
    assert [row["date"] for row in rest["lessons"]] == [(first + timedelta(days=1)).date().isoformat(), first.date().isoformat()]
    assert rest["next_before"] is None

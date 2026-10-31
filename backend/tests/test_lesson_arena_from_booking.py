"""FF-15-R007 hand-off: a lesson moved between arenas shows the booked arena (core/lesson_arena.py).

An arena move is Facilities' FF-19 booking change and keeps the lesson's approval (founder,
31 Oct 2026); the lesson's own location_name stays as it was. Real app and MongoDB.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "barn_la"
SOON = ""


@pytest.fixture(autouse=True)
def _dates_now():
    global SOON
    SOON = (datetime.now(timezone.utc).date() + timedelta(days=3)).isoformat()


def h(user="rider_la"):
    role = {"rider_la": "rider", "rider_lb": "rider"}[user]
    return {"Authorization": f"Bearer {create_token(user, role, BARN)}", "Content-Type": "application/json"}


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "arena_requests")
    d = isolated_app_database
    d.barns.insert_one({"id": BARN, "name": "LA", "status": "active", "timezone": "UTC"})
    for uid in ("rider_la", "rider_lb"):
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": "rider", "barn_id": BARN,
                            "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult"})
    d.student_profiles.insert_many([{"id": "s_la", "barn_id": BARN, "minor_status": "adult", "linked_user_id": "rider_la"},
                                    {"id": "s_lb", "barn_id": BARN, "minor_status": "adult", "linked_user_id": "rider_lb"}])
    d.riders.insert_many([{"id": "r_la", "barn_id": BARN, "full_name": "Ada", "student_profile_id": "s_la", "minor_status": "adult"},
                          {"id": "r_lb", "barn_id": BARN, "full_name": "Bea", "student_profile_id": "s_lb", "minor_status": "adult"}])
    d.lessons.insert_many([{"id": lid, "barn_id": BARN, "rider_id": rider, "trainer_id": "t", "trainer_name": "Taylor",
                            "horse_name": "Cedar", "location_name": "Outdoor ring", "start_time": f"{SOON}T17:00:00+00:00",
                            "duration_min": 45, "updated_at": "2026-10-20T10:00:00+00:00"}
                           for lid, rider in (("l_la", "r_la"), ("l_la2", "r_la"), ("l_lb", "r_lb"))])
    return d


def book(db, lesson="l_la", arena="Indoor arena", *, start=None, barn=BARN, **data):
    db.arena_schedule_blocks.insert_one({
        "id": f"blk_{db.arena_schedule_blocks.count_documents({})}", "barn_id": barn,
        "data": {"arena_name": arena, "title": "PRIVATE-TITLE", "notes": "PRIVATE-NOTES", "owner_name": "PRIVATE-OWNER",
                 "date": SOON, "start_time": "17:00", "status": "lesson", "lesson_id": lesson,
                 "lesson_start": start or f"{SOON}T17:00:00+00:00", **data}})


def prep(client, lesson="l_la", user="rider_la"):
    return ok(client.get(f"/api/my-lessons/{lesson}/preparation", headers=h(user)))["preparation"]


def listed(client, lesson="l_la", user="rider_la"):
    return next(r for r in ok(client.get("/api/my-lessons", headers=h(user)))["lessons"] if r["id"] == lesson)


def test_a_booked_arena_is_shown_where_to_meet_and_nothing_else_of_the_booking(client, db):
    book(db)
    p = prep(client)
    assert (p["facts"]["location_name"], p["facts"]["location_source"]) == ("Indoor arena", "arena_booking")
    assert all(q["field"] != "location_name" for q in p["questions"])
    row = listed(client)
    assert (row["location_name"], row["location_source"]) == ("Indoor arena", "arena_booking")
    other = listed(client, "l_lb", "rider_lb")  # a lesson no booking names keeps its own place
    assert (other["location_name"], other["location_source"]) == ("Outdoor ring", "lesson")
    text = client.get("/api/my-lessons", headers=h()).text + client.get("/api/my-lessons/l_la/preparation", headers=h()).text
    assert "PRIVATE-" not in text


def test_without_facilities_arena_requests_a_booking_link_is_not_trusted(client, db, monkeypatch):
    monkeypatch.delenv("FACILITY_FEATURES")
    book(db)
    assert (prep(client)["facts"]["location_name"], listed(client)["location_source"]) == ("Outdoor ring", "lesson")


@pytest.mark.parametrize("stale", [
    lambda db: book(db, status="requested"),                          # not approved
    lambda db: book(db, status="open"),                               # free time, not a booking
    lambda db: book(db, lesson_start=None),                           # linked with the switch off: never checked
    lambda db: book(db, barn="barn_other"),                           # another barn's booking
    lambda db: book(db, arena="   "),                                 # no arena named
    lambda db: book(db, lesson=["l_la"]),                             # free-form data, not a checked link
    lambda db: (book(db), db.arena_schedule_blocks.update_many({}, {"$set": {"archived_at": "2026-10-30T00:00:00Z"}})),
])
def test_a_booking_that_does_not_hold_the_arena_for_this_lesson_is_ignored(client, db, stale):
    stale(db)
    assert (prep(client)["facts"]["location_name"], listed(client)["location_source"]) == ("Outdoor ring", "lesson")


def test_bookings_that_disagree_ask_the_trainer_instead_of_picking_one(client, db):
    book(db)
    book(db, arena="Outdoor arena", status="reserved")
    p = prep(client)
    assert p["facts"]["location_name"] is None and p["facts"]["location_source"] == "arena_unconfirmed"
    assert any(q["field"] == "location_name" for q in p["questions"])
    row = listed(client)
    assert row["location_name"] is None and row["location_source"] == "arena_unconfirmed"
    book(db, arena=" indoor   ARENA ")  # the same arena written differently is one arena
    db.arena_schedule_blocks.delete_many({"data.arena_name": "Outdoor arena"})
    assert prep(client)["facts"]["location_name"] == "Indoor arena"


def test_a_booking_linked_before_the_lesson_was_rescheduled_asks_the_trainer(client, db):
    book(db, start="2026-01-01T17:00:00+00:00")
    p = prep(client)
    assert (p["facts"]["location_name"], p["facts"]["location_source"]) == (None, "arena_unconfirmed")
    assert any(q["field"] == "location_name" for q in p["questions"])
    book(db)  # a current link beside a stale one is still unconfirmed
    assert listed(client)["location_source"] == "arena_unconfirmed"


def test_too_many_bookings_to_read_asks_rather_than_showing_a_partial_answer(client, db, monkeypatch):
    from core import lesson_arena
    monkeypatch.setattr(lesson_arena, "LIMIT", 1)
    book(db)
    book(db, arena="Indoor arena")
    assert (prep(client)["facts"]["location_name"], listed(client)["location_source"]) == (None, "arena_unconfirmed")


def test_the_read_limit_only_unsettles_the_lessons_it_cut_off(client, db, monkeypatch):
    from core import lesson_arena
    monkeypatch.setattr(lesson_arena, "LIMIT", 1)
    book(db, lesson="l_la2")  # l_la2 is where the read stopped (inserted first: the read must sort by lesson)
    book(db)                 # l_la is read in full
    assert (listed(client)["location_name"], listed(client, "l_la2")["location_source"]) == ("Indoor arena", "arena_unconfirmed")


@pytest.mark.parametrize("change", [{"completed": True}, {"status": "completed"}, {"cancelled": True},
                                    {"start_time": "2026-01-05T17:00:00+00:00"}])  # history shows the place as recorded
def test_only_upcoming_scheduled_lessons_are_looked_up(client, db, change):
    db.lessons.update_one({"id": "l_la"}, {"$set": change})
    book(db, start=db.lessons.find_one({"id": "l_la"})["start_time"])
    row = listed(client)
    assert (row["location_name"], row["location_source"]) == ("Outdoor ring", "lesson")

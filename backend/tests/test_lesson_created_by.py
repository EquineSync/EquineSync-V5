"""Who made a lesson is kept on the lesson and, for a lesson booked directly, in the audit trail.

Founder SC-3t (2026-11-28T12:01:27Z): "SC-3t yes: it counts as approved", whose option reads: "Each lesson and place is
recorded with who made it, so it can be checked afterwards. Nothing stops it at the time". A standing place already
kept its maker. A lesson booked through POST /lessons kept nothing (lead's ruling, 28 Nov 2026 12:09Z: the stamp and
the audit row, as their own change).

Every lesson row is built in one place, so every path stamps ``created_by_user_id``: the signed-in person whose act
builds the row. Only the direct booking writes ``lesson.created``; an approved request, a group join and a calendar
import already keep who asked and who approved, joined or imported (their own tests are beside this file).

Real app and MongoDB (the lesson-request tests' fixture).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from test_lesson_booking_requests import BARN, ask, db, decide, h, ok, opening  # noqa: F401 (db and opening are fixtures)

START = (datetime.now(timezone.utc) + timedelta(days=5)).replace(hour=10, minute=0, second=0, microsecond=0).isoformat()
CREATED = "lesson.created"


def book(client, user="trainer_br", **fields):
    return client.post("/api/lessons", headers=h(user), json={"rider_id": "r_a", "start_time": START, "duration_min": 45,
                                                               "trainer_id": "trainer_br", **fields})


def created_rows(db, lesson_id=None):
    query = {"action": CREATED, **({"resource_id": lesson_id} if lesson_id else {})}
    return list(db.audit_log.find(query, {"_id": 0}))


def test_a_lesson_a_trainer_books_keeps_the_trainer_as_its_maker(client, db):
    lesson = ok(book(client))
    row = db.lessons.find_one({"id": lesson["id"]}, {"_id": 0})
    assert row.get("created_by_user_id") == "trainer_br"
    audited = created_rows(db)
    assert len(audited) == 1, audited
    assert (audited[0]["actor_user_id"], audited[0]["barn_id"], audited[0]["resource_type"], audited[0]["resource_id"]) == (
        "trainer_br", BARN, "lesson", lesson["id"])
    assert (audited[0]["outcome"], audited[0]["metadata"]) == ("success", {"rider_id": "r_a", "trainer_id": "trainer_br"})


def test_a_lesson_management_books_for_a_trainer_names_management_as_its_maker(client, db):
    lesson = ok(book(client, user="manager_br"))
    row = db.lessons.find_one({"id": lesson["id"]}, {"_id": 0})
    assert (row.get("created_by_user_id"), row["trainer_id"]) == ("manager_br", "trainer_br")   # made by one, taught by the other
    audited = created_rows(db, lesson["id"])
    assert len(audited) == 1, audited
    assert (audited[0]["actor_user_id"], audited[0]["metadata"]["trainer_id"]) == ("manager_br", "trainer_br")


def test_a_booking_that_is_refused_keeps_no_lesson_and_no_created_row(client, db):
    refused = book(client, rider_id="r_nobody")
    assert refused.status_code == 404, refused.text
    assert db.lessons.count_documents({}) == 0
    assert created_rows(db) == []


def test_a_booking_refused_inside_its_own_transaction_keeps_no_created_row(client, db):
    # A lessee's planned ride on the horse refuses the booking inside the insert's transaction (409 horse_busy), after
    # every check before it has passed. The created row is written only once the insert has committed, so a refusal
    # there leaves no lesson and no row saying one was made.
    db.horses.insert_one({"id": "h_ride", "barn_id": BARN, "name": "Ridden"})
    db.planned_rides.insert_one({"id": "pr_1", "barn_id": BARN, "horse_id": "h_ride", "rider_user_id": "lessee_x",
                                 "start_time": START, "duration_min": 60, "status": "planned", "note": "Hack out"})
    refused = book(client, horse_id="h_ride")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "horse_busy", refused.text
    assert db.lessons.count_documents({}) == 0
    assert created_rows(db) == []


def test_each_lesson_has_its_own_created_row(client, db):
    first = ok(book(client))
    second = ok(book(client, user="manager_br", start_time=(datetime.fromisoformat(START) + timedelta(days=1)).isoformat()))
    assert [(r["resource_id"], r["actor_user_id"]) for r in sorted(created_rows(db), key=lambda r: r["ts"])] == [
        (first["id"], "trainer_br"), (second["id"], "manager_br")]


def test_an_approved_request_names_its_approver_and_writes_no_second_record(client, db, opening):
    # The request row already keeps who asked and who approved, and lesson_request.decided is its audit row.
    done = ok(decide(client, ok(ask(client, opening)), user="manager_br", decision="approve"))
    row = db.lessons.find_one({"id": done["lesson_id"]}, {"_id": 0})
    assert row.get("created_by_user_id") == "manager_br"
    assert created_rows(db) == []
    request = db.lesson_booking_requests.find_one({"lesson_id": done["lesson_id"]}, {"_id": 0})
    assert (request["requested_by_user_id"], request["decided_by_user_id"]) == ("rider_br", "manager_br")
    decided = list(db.audit_log.find({"action": "lesson_request.decided"}, {"_id": 0}))
    assert [r["actor_user_id"] for r in decided] == ["manager_br"]


def test_a_family_is_not_shown_who_made_the_lesson(client, db):
    lesson = ok(book(client))
    staff = next(r for r in ok(client.get("/api/lessons", headers=h("manager_br"))) if r["id"] == lesson["id"])
    assert staff.get("created_by_user_id") == "trainer_br"                 # management reads it on the lesson
    family = next(r for r in ok(client.get("/api/lessons", headers=h("rider_br"))) if r["id"] == lesson["id"])
    assert "created_by_user_id" not in family

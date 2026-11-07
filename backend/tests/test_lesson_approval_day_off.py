"""FF-15-R002: approving a lesson request refuses a date that is now one of the trainer's days off (lead, 7 Nov).

A day off stops a new request (ask); a request made before the day off was added could still be approved and booked on
it. Now the approval refuses too, in fixed words naming no one, by the same rule: the trainer's days off on any of their
active openings. A replayed approval is answered as it stands. Real app and MongoDB.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

import pytest

import test_lesson_booking_requests as base
from test_lesson_booking_requests import _dates_now, ask, db, decide, extra, h, ok, opening  # noqa: F401 (shared fixtures)
# _dates_now is autouse: imported, it reads base.TODAY/DAY3/WEEKDAY afresh as each test here starts, as it does there.

MESSAGE = "That day is now a day off. Remove the day off to book it."


def _days_off(client, row, dates, rid):
    return ok(client.patch(f"/api/lesson-openings/{row['id']}", headers=h("trainer_br"),
                           json={"request_id": rid, "version": row["version"], "blackout_dates": sorted(dates)}))


def _refused(response):
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert (detail["code"], detail["message"]) == ("blackout", MESSAGE)
    assert "Name " not in detail["message"]                              # names no one: not the trainer, not the rider
    return detail


def test_a_day_off_added_after_the_request_stops_its_approval(client, db, opening):
    req = ok(ask(client, opening))
    _days_off(client, opening, [*opening["blackout_dates"], base.DAY3.isoformat()], "br-off-1")
    detail = _refused(decide(client, req, decision="approve"))
    assert detail["current"]["status"] == "pending" and detail["current"]["version"] == req["version"]
    assert db.lessons.count_documents({}) == 0
    stored = db.lesson_booking_requests.find_one({"id": req["id"]})
    assert (stored["status"], stored["version"]) == ("pending", req["version"])
    assert ok(decide(client, req, rid="br-dec-2", decision="decline", reason="Away that day"))["status"] == "declined"


def test_a_day_off_on_another_of_the_trainers_openings_stops_it_too(client, db, opening):
    req = ok(ask(client, opening))
    other = ok(client.post("/api/lesson-openings", headers=h("trainer_br"), json={
        "request_id": "br-open-2", "weekday": (base.WEEKDAY + 1) % 7, "start": "15:00", "duration_min": 30,
        "valid_from": base.TODAY.isoformat(), "audience": {"kind": "all_riders"}}))
    _days_off(client, other, [base.DAY3.isoformat()], "br-off-other")
    _refused(decide(client, req, decision="approve"))
    assert db.lessons.count_documents({}) == 0


def test_a_removed_day_off_lets_the_approval_book(client, db, opening):
    req = ok(ask(client, opening))
    changed = _days_off(client, opening, [*opening["blackout_dates"], base.DAY3.isoformat()], "br-off-1")
    _refused(decide(client, req, decision="approve"))
    _days_off(client, changed, opening["blackout_dates"], "br-off-gone")
    done = ok(decide(client, req, rid="br-dec-2", decision="approve"))
    assert done["status"] == "approved" and db.lessons.count_documents({"id": done["lesson_id"]}) == 1


def test_a_replayed_approval_is_answered_as_it_stands(client, db, opening):
    req = ok(ask(client, opening))
    done = ok(decide(client, req, decision="approve"))
    _days_off(client, opening, [*opening["blackout_dates"], base.DAY3.isoformat()], "br-off-late")
    again = ok(decide(client, req, decision="approve"))                 # same request id and body: the answer it had
    assert (again["status"], again["lesson_id"]) == ("approved", done["lesson_id"])
    assert db.lessons.count_documents({}) == 1


def test_a_refused_approval_retried_with_the_same_id_is_refused_again(client, db, opening):
    req = ok(ask(client, opening))
    _days_off(client, opening, [*opening["blackout_dates"], base.DAY3.isoformat()], "br-off-1")
    _refused(decide(client, req, decision="approve"))
    _refused(decide(client, req, decision="approve"))                   # nothing was logged, so nothing replays
    assert db.lessons.count_documents({}) == 0


def test_an_extra_request_on_a_new_day_off_is_refused(client, db, opening):
    start = datetime.combine(base.DAY3, time(15, 0), tzinfo=timezone.utc).isoformat()
    req = ok(extra(client, start))
    _days_off(client, opening, [*opening["blackout_dates"], base.DAY3.isoformat()], "br-off-1")
    _refused(decide(client, req, decision="approve"))
    assert db.lessons.count_documents({}) == 0


@pytest.mark.parametrize("case", ["another_trainer", "archived_opening", "another_day"])
def test_a_day_off_that_is_not_this_trainers_for_that_date_does_not_stop_it(client, db, opening, case):
    req = ok(ask(client, opening))
    if case == "another_trainer":
        theirs = ok(client.post("/api/lesson-openings", headers=h("trainer_2"), json={
            "request_id": "br-open-t2", "weekday": base.WEEKDAY, "start": "12:00", "duration_min": 30,
            "valid_from": base.TODAY.isoformat(), "audience": {"kind": "all_riders"}}))
        db.lesson_openings.update_one({"id": theirs["id"]}, {"$set": {"blackout_dates": [base.DAY3.isoformat()]}})
    elif case == "archived_opening":                                    # days off apply while their opening is active
        old = ok(client.post("/api/lesson-openings", headers=h("trainer_br"), json={
            "request_id": "br-open-old", "weekday": (base.WEEKDAY + 2) % 7, "start": "12:00", "duration_min": 30,
            "valid_from": base.TODAY.isoformat(), "audience": {"kind": "all_riders"}}))
        db.lesson_openings.update_one({"id": old["id"]}, {"$set": {"blackout_dates": [base.DAY3.isoformat()], "status": "archived"}})
    else:
        _days_off(client, opening, [*opening["blackout_dates"], (base.DAY3 + timedelta(days=1)).isoformat()], "br-off-next")
    assert ok(decide(client, req, decision="approve"))["status"] == "approved"

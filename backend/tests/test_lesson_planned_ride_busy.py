"""Lead ruling 3 Nov: a lessee's planned ride holds the horse (FF-07-R002 slice R, HLC #1011).

The trainer's own POST /lessons warns of its other overlaps, but a planned ride on the horse refuses it
(409 horse_busy, with: planned_ride) and names nothing of the ride. An approved lesson request, which refuses every
recorded overlap, says what the subject is already booked for. Real app and MongoDB.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from test_lesson_booking_requests import (BARN, _dates_now, ask, db, decide, h, ok,  # noqa: F401 (shared fixtures;
                                          opening)  # _dates_now resets DAY3 when each test starts)


def _start(hour=10, minute=0):
    # The opening fixture's day (three days ahead), as _dates_now set it for this test.
    import test_lesson_booking_requests as br
    return datetime(*br.DAY3.timetuple()[:3], hour, minute).isoformat() + "+00:00"


@pytest.fixture(autouse=True)
def _horses(db):
    db.horses.insert_many([{"id": "h_ride", "barn_id": BARN, "name": "Ridden"}, {"id": "h_other", "barn_id": BARN, "name": "Other"}])


def _ride(db, rid="pr_1", start=None, minutes=60, status="planned", horse="h_ride"):
    db.planned_rides.insert_one({"id": rid, "barn_id": BARN, "horse_id": horse, "rider_user_id": "lessee_x",
                                 "start_time": start or _start(), "duration_min": minutes, "status": status,
                                 "note": "Hack out with a friend"})


def _book(client, rider="r_a", horse="h_ride", start=None):
    return client.post("/api/lessons", headers=h("trainer_br"), json={
        "rider_id": rider, "horse_id": horse, "start_time": start or _start(10, 30), "duration_min": 45,
        "trainer_id": "trainer_br"})


def test_the_trainers_own_booking_is_refused_by_a_planned_ride_and_names_nothing_of_it(client, db):
    _ride(db)
    refused = _book(client)
    assert refused.status_code == 409, refused.text
    detail = refused.json()["detail"]
    assert detail == {"code": "horse_busy", "with": ["planned_ride"],
                      "message": "The horse has a planned ride at this time. Choose another time or horse."}
    assert db.lessons.count_documents({}) == 0


@pytest.mark.parametrize("case", ["after", "cancelled", "other_horse"])
def test_a_ride_that_does_not_hold_the_horse_at_that_time_refuses_nothing(client, db, case):
    _ride(db, status="cancelled" if case == "cancelled" else "planned")
    lesson = ok(_book(client, horse="h_other" if case == "other_horse" else "h_ride",
                      start=_start(11) if case == "after" else None))   # the ride is 10:00 to 11:00
    assert lesson["overlaps"] == []


def test_a_lesson_already_over_is_a_record_and_only_warns_of_a_ride(client, db):
    """A lesson entered after the fact is not refused by a ride still marked planned at that time."""
    past = (datetime.now(timezone.utc) - timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
    _ride(db, start=past.isoformat())
    lesson = ok(_book(client, start=(past + timedelta(minutes=30)).isoformat()))
    assert {"subject": "horse", "state": "recorded_conflict", "with": ["planned_ride"]} in lesson["overlaps"]


def test_a_lesson_still_running_is_refused_by_a_ride_still_to_come(client, db):
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    # The lesson and ride must fall inside one barn day for their overlap to be read, at whatever hour this runs: the
    # barn's clock is set so that now is around midday there (Etc/GMT-N is N hours ahead of UTC).
    ahead = 12 - now.hour
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": f"Etc/GMT{-ahead:+d}"}})
    _ride(db, start=(now + timedelta(minutes=30)).isoformat())
    refused = client.post("/api/lessons", headers=h("trainer_br"), json={
        "rider_id": "r_a", "horse_id": "h_ride", "start_time": (now - timedelta(minutes=1)).isoformat(),
        "duration_min": 120, "trainer_id": "trainer_br"})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "horse_busy", refused.text


def test_the_trainers_own_lesson_on_the_horse_still_only_warns(client, db):
    ok(_book(client, rider="r_b"))
    second = ok(_book(client))                                          # the same horse and trainer, the same time
    assert {"subject": "horse", "state": "recorded_conflict", "with": ["lesson"]} in second["overlaps"]


def test_a_ride_and_a_lesson_on_the_horse_refuse_as_a_planned_ride(client, db):
    ok(_book(client, rider="r_b"))
    _ride(db)
    detail = _book(client).json()["detail"]
    assert detail["code"] == "horse_busy" and detail["with"] == ["planned_ride"]


@pytest.mark.parametrize("booked, wording", [
    ("ride", "The horse already has a planned ride at this time."),
    ("lesson", "The horse already has a lesson at this time."),
    ("both", "The horse already has a lesson and a planned ride at this time."),
])
def test_an_approved_request_says_what_the_horse_is_booked_for(client, db, opening, booked, wording):
    if booked in ("ride", "both"):
        _ride(db)
    if booked in ("lesson", "both"):   # another trainer's lesson, so only the horse is busy
        db.lessons.insert_one({"id": "l_horse", "barn_id": BARN, "rider_id": "r_b", "trainer_id": "trainer_2",
                               "horse_id": "h_ride", "start_time": _start(10, 15), "duration_min": 30, "status": "scheduled"})
    req = ok(ask(client, opening))
    refused = decide(client, req, decision="approve", lesson={"horse_id": "h_ride"})
    assert refused.status_code == 409, refused.text
    detail = refused.json()["detail"]
    assert detail["code"] == "horse_busy" and detail["message"] == f"{wording} Choose another time or decline."
    assert "Hack out" not in refused.text and "lessee_x" not in refused.text

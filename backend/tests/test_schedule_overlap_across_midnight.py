"""A booking crossing barn-local midnight is checked like any other (lead ruling, 3 Nov 2026).

Before, schedule_fences.window gave up on such a booking, so the overlap check answered "unknown", which is not
refused: two rides on one horse at one time could both be booked around midnight. Now its real span is checked across
both barn days, for rides and lessons alike; a clock change during the booking counts as real elapsed time; and the
per-subject fences still serialise two concurrent bookings. Real Mongo (a booking is a transaction).
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from core import lease_terms, schedule_fences
from core import planned_rides
from core import schedule_participant_availability as availability
from test_ff07_r002_planned_rides import BARN, LESSEE, _call, _env, _seed  # noqa: F401
from test_onboarding_recovery_commands import run_db

PATH = "/horses/h-bella/planned-rides"
UNLIMITED = lease_terms.clean({"rights": {"riding": {"mode": "unlimited"}}})
TOMORROW = (datetime.now(timezone.utc) + timedelta(days=1)).date()


def at(hour, minute=0, days=0):
    """A time on the UTC barn's clock, tomorrow or days after it."""
    moment = datetime(TOMORROW.year, TOMORROW.month, TOMORROW.day, hour, minute, tzinfo=timezone.utc)
    return (moment + timedelta(days=days)).isoformat()


async def _barn_on_utc(db):
    await _seed(db, UNLIMITED)
    await db.barns.update_one({"id": BARN}, {"$set": {"timezone": "UTC"}})


async def _book(db, start, minutes=60):
    return await _call(db, LESSEE, "POST", PATH, {"start_time": start, "duration_min": minutes})


@pytest.mark.requires_mongo
def test_two_rides_across_midnight_cannot_both_land(_require_mongo):
    async def check(db):
        await _barn_on_utc(db)
        first = await _book(db, at(23, 30), 90)        # 23:30 to 01:00 the next barn day
        assert first.status_code == 200 and first.json()["overlaps"] == [], first.text
        again = await _book(db, at(23, 30), 90)
        assert again.status_code == 409 and again.json()["detail"]["code"] == "horse_busy"
        assert await db[planned_rides.COLLECTION].count_documents({}) == 1
    run_db(check)


@pytest.mark.requires_mongo
def test_a_booking_across_midnight_is_refused_on_either_side_and_clear_beyond_it(_require_mongo):
    async def check(db):
        await _barn_on_utc(db)
        await db.lessons.insert_many([
            {"id": "before", "barn_id": BARN, "horse_id": "h-bella", "start_time": at(22, 0), "duration_min": 60, "status": "scheduled"},
            {"id": "after", "barn_id": BARN, "horse_id": "h-bella", "start_time": at(1, 0, days=1), "duration_min": 60, "status": "scheduled"}])
        # Overlaps the lesson before midnight.
        head = await _book(db, at(22, 30), 120)
        assert head.status_code == 409 and head.json()["detail"]["code"] == "horse_busy", head.text
        # Overlaps the lesson after midnight, on the next barn day.
        tail = await _book(db, at(23, 30), 120)
        assert tail.status_code == 409 and tail.json()["detail"]["code"] == "horse_busy", tail.text
        # Between the two, crossing midnight, clear.
        clear = await _book(db, at(23, 30), 60)
        assert clear.status_code == 200 and clear.json()["overlaps"] == [], clear.text
        # A same-day booking inside a ride already crossing midnight is refused too.
        inside = await _book(db, at(0, 15, days=1), 30)
        assert inside.status_code == 409, inside.text
    run_db(check)


@pytest.mark.requires_mongo
def test_a_record_with_only_a_day_is_unknown_on_either_day_of_the_booking(_require_mongo):
    async def check(db):
        await _barn_on_utc(db)
        await db.training.insert_one({"id": "t-1", "barn_id": BARN, "horse_id": "h-bella",
                                      "date": (TOMORROW + timedelta(days=1)).isoformat()})
        crossing = await _book(db, at(23, 30), 60)     # touches the session's day
        assert crossing.status_code == 200, crossing.text
        assert crossing.json()["overlaps"] == [{"subject": "horse", "state": "unknown"}]
        # Ending exactly at midnight, it never reaches that day.
        await db[planned_rides.COLLECTION].delete_many({})
        ending = await _book(db, at(23, 0), 60)
        assert ending.status_code == 200 and ending.json()["overlaps"] == [], ending.text
    run_db(check)


@pytest.mark.requires_mongo
def test_a_lesson_across_midnight_gets_a_recorded_conflict(_require_mongo):
    async def check(db):
        await _barn_on_utc(db)
        assert (await _book(db, at(23, 30), 90)).status_code == 200
        lesson = {"id": "les-new", "barn_id": BARN, "horse_id": "h-bella", "start_time": at(23, 45), "duration_min": 60}
        overlaps = await schedule_fences.lesson_overlaps(db, dict(LESSEE), lesson, None)
        assert overlaps == [{"subject": "horse", "state": "recorded_conflict", "with": ["planned_ride"]}]
    run_db(check)


@pytest.mark.requires_mongo
def test_two_concurrent_bookings_across_midnight_cannot_both_land(_require_mongo):
    async def check(db):
        await _barn_on_utc(db)
        both = await asyncio.gather(_book(db, at(23, 30), 90), _book(db, at(23, 45), 90))
        assert sorted(r.status_code for r in both) == [200, 409], [r.text for r in both]
        assert await db[planned_rides.COLLECTION].count_documents({}) == 1
    run_db(check)


def test_a_clock_change_during_the_booking_is_real_elapsed_time():
    """Havana's clocks go forward at midnight: on 8 Mar 2026, 00:00 jumps to 01:00. Denver's go back on 1 Nov 2026:
    at 02:00 MDT it is 01:00 MST again."""
    havana = ZoneInfo("America/Havana")
    forward = schedule_fences.window("2026-03-07T23:30:00", 60, havana)
    assert (forward["date"], forward["end_date"], forward["end_time"], forward["minutes"]) == ("2026-03-07", "2026-03-08", "01:30", 60)
    assert forward["start_at"] == "2026-03-08T04:30:00+00:00"
    # Through a fall-back night: 120 real minutes from 00:30 MDT end at 01:30 MST.
    back = schedule_fences.window("2026-11-01T00:30:00", 120, ZoneInfo("America/Denver"))
    assert (back["end_date"], back["end_time"], back["minutes"]) == ("2026-11-01", "01:30", 120)
    # The check compares real instants: a row in the skipped hour's real time overlaps.
    start = datetime.fromisoformat(forward["start_at"])
    row = {"id": "r", "horse_id": "h", "start_time": "2026-03-08T05:15:00+00:00", "duration_min": 30}
    view, _ = availability.classify((start, start + timedelta(minutes=60)), date(2026, 3, 7), {"horse": "h"},
                                    [("lessons", row)], havana, last_day=date(2026, 3, 8))
    assert view["subjects"]["horse"]["state"] == availability.CONFLICT

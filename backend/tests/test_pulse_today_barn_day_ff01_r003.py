"""FF-01-R003: GET /pulse/today counts the barn's own day, the day GET /tasks/today serves, not the UTC day.

The lead (#1749, 28 Nov 2026): "For a barn in US Central the UTC day turns over at 6 pm, so after 6 pm the pulse counts
tomorrow's work and drops this evening's: the same fault #1743 removed from `GET /dashboard/summary`." And: "item 1
needs the 7 pm US Central case and a barn ahead of UTC, as #1743 has."

The pulse reads one thing by the day: its work card, the count of this barn's tasks scheduled in the day, those still
to do as pending and those done as completed. A barn whose zone is UTC reads as before, and a barn with no zone reads
the default zone's day, as GET /tasks/today does.

The clock is pinned, never read: the pulse's own clock (routes.pulse._now_utc) and the one GET /tasks/today reads are
set to one instant for the whole test, and every time in the data is built from that instant on the barn's clock. Real
app, normal JWTs, real MongoDB.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import task_engine
from core import barn_clock
from core.auth import create_token
from routes import pulse

BARN = "ff01r003pulse_barn"
HORSE = "ff01r003pulse_horse"
CENTRAL = "America/Chicago"
AHEAD = "Pacific/Auckland"

# The barn's clock at each pinned moment: a fixed day and wall time, read in the barn's zone. Winter and summer, so the
# day's bounds follow the barn's offset on that date (UTC-6, then UTC-5), never a fixed one. At 7 pm in winter the UTC
# day turned over an hour ago.
MOMENTS = {
    "morning": ((2031, 1, 15), (8, 0)),
    "evening": ((2031, 1, 15), (19, 0)),
    "winter_a_minute_before_midnight": ((2031, 1, 15), (23, 59)),
    "winter_a_minute_after_midnight": ((2031, 1, 16), (0, 1)),
    "summer_a_minute_before_midnight": ((2031, 7, 15), (23, 59)),
    "summer_a_minute_after_midnight": ((2031, 7, 16), (0, 1)),
}

# The four minutes at the two ends of a day: (days after the pinned moment's own day on the barn's clock, hour, minute),
# and whether that minute is on the day.
EDGES = {
    "the_last_minute_before_the_day": ((-1, 23, 59), False),
    "the_days_first_minute": ((0, 0, 0), True),
    "the_days_last_minute": ((0, 23, 59), True),
    "the_first_minute_after_the_day": ((1, 0, 0), False),
}

# What the work card reads at each edge, as (pending, completed, count), with one task to do and one done at that minute.
ONLY_THE_DAYS_OWN_MINUTES = {edge: ((1, 1, 2) if on_the_day else (0, 0, 0)) for edge, (_, on_the_day) in EDGES.items()}


def _moment(name: str, zone: str = CENTRAL) -> datetime:
    (year, month, day), (hour, minute) = MOMENTS[name]
    return datetime(year, month, day, hour, minute, tzinfo=ZoneInfo(zone)).astimezone(timezone.utc)


def _on_the_barns_clock(now: datetime, zone: str, days: int, hour: int, minute: int = 0) -> datetime:
    """`days` after the pinned moment's own day on the barn's clock, at that wall time."""
    day = now.astimezone(ZoneInfo(zone)).date() + timedelta(days=days)
    return datetime.combine(day, time(hour, minute), ZoneInfo(zone))


@pytest.fixture
def clock(monkeypatch):
    """Pins the pulse's own clock and the one GET /tasks/today reads to one instant."""
    def pin(now: datetime) -> datetime:
        monkeypatch.setattr(pulse, "_now_utc", lambda: now)
        monkeypatch.setattr(task_engine, "now_utc", lambda: now)
        return now
    return pin


def _world(db, zone=CENTRAL):
    """A barn on `zone` (none at all when `zone` is None), one horse and its manager's headers."""
    db.barns.insert_one({"id": BARN, "name": "Synthetic barn", "status": "active",
                         **({"timezone": zone} if zone else {})})
    db.horses.insert_one({"id": HORSE, "barn_id": BARN, "name": "Synthetic horse", "status": "active"})
    uid = "ff01r003pulse_manager"
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": "Synthetic Manager",
                         "role": "barn_manager", "barn_id": BARN, "email_verified": True, "account_status": "active",
                         "role_status": "active"})
    return {"Authorization": f"Bearer {create_token(uid, 'barn_manager', BARN)}"}


def _task(db, task_id: str, when: datetime, status: str = "scheduled", category: str = "feed"):
    """A task as the engine stores it: its time is a UTC instant."""
    stamp = task_engine.iso(when)
    db.tasks.insert_one({"id": task_id, "tenant_id": "default", "barn_id": BARN, "title": f"Synthetic {task_id}",
                         "category": category, "status": status, "scheduled_at": stamp, "linked_horse_ids": [HORSE],
                         "priority": "normal", "created_at": stamp, "updated_at": stamp})


def _work(client, headers):
    """The pulse's work card for this barn, as (pending, completed, count)."""
    response = client.get("/api/pulse/today", headers=headers)
    assert response.status_code == 200, response.text[:300]
    body = response.json()
    assert (body["scope"]["kind"], body["scope"]["barn_id"]) == ("facility", BARN)
    card = body["cards"]["todays_work"]
    assert card["visible"] is True
    return card["pending"], card["completed"], card["count"]


def _today(client, headers):
    response = client.get("/api/tasks/today", headers=headers)
    assert response.status_code == 200, response.text[:300]
    body = response.json()
    return body, [task for group in body["groups"].values() for task in group]


def _read_at_each_edge(client, db, headers, now: datetime, zone: str):
    """The work card read once for each edge, with one task to do and one done at that minute and no other task."""
    read = {}
    for edge, (slot, _) in EDGES.items():
        db.tasks.delete_many({})
        when = _on_the_barns_clock(now, zone, *slot)
        _task(db, "to-do", when)
        _task(db, "done", when, "completed")
        read[edge] = _work(client, headers)
    return read


def test_at_7pm_in_us_central_that_evenings_work_still_counts_and_tomorrow_mornings_does_not(
        client, isolated_app_database, clock):
    db, now = isolated_app_database, clock(_moment("evening"))
    headers = _world(db)

    def at(days, hour, minute=0):
        return _on_the_barns_clock(now, CENTRAL, days, hour, minute)

    # Today on the barn's clock: the morning and evening feeds done, the evening dose and the night feed still to do.
    _task(db, "feed-am", at(0, 7), "completed")
    _task(db, "feed-pm", at(0, 17), "completed")
    _task(db, "dose-pm", at(0, 17, 30), category="medication")
    _task(db, "feed-night", at(0, 21))
    # Tomorrow morning's, already on the board.
    _task(db, "feed-am-tomorrow", at(1, 7))
    _task(db, "dose-am-tomorrow", at(1, 8), category="medication")

    # By the UTC day (6 pm to 6 pm on this barn's clock) this read (3, 0, 3): the night feed and tomorrow morning's
    # two as pending, and nothing done.
    assert _work(client, headers) == (2, 2, 4)

    # The same day GET /tasks/today serves at this moment, and the same tasks.
    today, listed = _today(client, headers)
    assert (today["timezone"], today["local_date"]) == (CENTRAL, now.astimezone(ZoneInfo(CENTRAL)).date().isoformat())
    assert sorted(t["id"] for t in listed) == ["dose-pm", "feed-am", "feed-night", "feed-pm"]


@pytest.mark.parametrize("moment", [
    "winter_a_minute_before_midnight",
    "winter_a_minute_after_midnight",
    "summer_a_minute_before_midnight",
    "summer_a_minute_after_midnight",
])
def test_either_side_of_the_barns_midnight_only_the_days_own_minutes_count(
        client, isolated_app_database, clock, moment):
    """A minute before the barn's midnight and a minute after it, in winter and in daylight time: the day's first and
    last minute count, and the minute before the day and the minute after it do not. By the UTC day, before midnight
    the day's first minute was dropped and the minute after the day counted; after midnight the day's last minute was
    dropped and the minute before the day counted."""
    db, now = isolated_app_database, clock(_moment(moment))
    headers = _world(db)
    assert _read_at_each_edge(client, db, headers, now, CENTRAL) == ONLY_THE_DAYS_OWN_MINUTES


@pytest.mark.parametrize("slot,on_the_day", [
    pytest.param((0, 16, 0), True, id="this_afternoon"),
    pytest.param((-1, 16, 0), False, id="yesterday_afternoon"),
])
def test_a_barn_ahead_of_utc_counts_its_own_day_too(client, isolated_app_database, clock, slot, on_the_day):
    """A barn thirteen hours ahead of UTC, at 8 am: on the UTC clock it is still the evening before. By the UTC day
    this afternoon was not today and yesterday afternoon was."""
    db, now = isolated_app_database, clock(_moment("morning", AHEAD))
    headers = _world(db, zone=AHEAD)
    when = _on_the_barns_clock(now, AHEAD, *slot)
    _task(db, "to-do", when)
    _task(db, "done", when, "completed")
    assert _work(client, headers) == ((1, 1, 2) if on_the_day else (0, 0, 0))


def test_a_barn_with_no_zone_reads_the_default_zones_day_as_tasks_today_does(client, isolated_app_database, clock):
    """No zone on the barn: GET /tasks/today reads the default zone's day, and so does the pulse. The moment is 7 pm on
    that zone's clock."""
    default = barn_clock.DEFAULT_TIMEZONE
    db, now = isolated_app_database, clock(_moment("evening", default))
    headers = _world(db, zone=None)

    def at(days, hour):
        return _on_the_barns_clock(now, default, days, hour)

    _task(db, "feed-noon", at(0, 12), "completed")
    _task(db, "feed-pm", at(0, 17), "completed")
    _task(db, "feed-night", at(0, 21))
    _task(db, "feed-am-tomorrow", at(1, 7))

    today, listed = _today(client, headers)
    assert today["timezone"] == default
    assert sorted(t["id"] for t in listed) == ["feed-night", "feed-noon", "feed-pm"]
    done = sum(t["status"] == "completed" for t in listed)
    assert (len(listed) - done, done, len(listed)) == (1, 2, 3)
    # By the UTC day this read (2, 0, 2): the night feed and tomorrow morning's as pending, and nothing done.
    assert _work(client, headers) == (1, 2, 3)


def test_a_barn_whose_zone_is_utc_reads_the_utc_day_as_before(client, isolated_app_database, clock):
    """A pin, true before the change and after it: the same instant as the Central barn's 7 pm, read by a barn on
    UTC."""
    db, now = isolated_app_database, clock(_moment("evening"))
    headers = _world(db, zone="UTC")
    assert _read_at_each_edge(client, db, headers, now, "UTC") == ONLY_THE_DAYS_OWN_MINUTES


def test_a_barn_whose_zone_name_cannot_be_read_takes_the_utc_day_as_tasks_today_does(
        client, isolated_app_database, clock):
    """A pin as well: a zone name that is no zone reads as UTC on GET /tasks/today, and so it does on the pulse."""
    db, now = isolated_app_database, clock(_moment("evening"))
    headers = _world(db, zone="Not/AZone")
    assert _today(client, headers)[0]["timezone"] == "UTC"
    assert _read_at_each_edge(client, db, headers, now, "UTC") == ONLY_THE_DAYS_OWN_MINUTES

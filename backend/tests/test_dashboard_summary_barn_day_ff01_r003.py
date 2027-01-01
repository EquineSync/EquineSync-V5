"""FF-01-R003: GET /dashboard/summary counts the barn's own day, the day GET /tasks/today serves, not the UTC day.

The lead (28 Nov 2026): "GET /dashboard/summary counting by the UTC day while /today uses the barn's local day is a
defect on a live path. Failing test first: a barn in US Central at 7 pm local still counts that evening's feed and does
not count tomorrow morning's; and the same either side of local midnight."

For a barn in US Central the UTC day turns over at 6 pm (7 pm in summer), so in the evening the dashboard dropped the
day's work and showed tomorrow's. Every figure the handler counted by the UTC day is here: feed pending and the day's
feed total, medications due, doses refused or not given "recorded today", and lessons today. A barn whose zone is UTC
reads as before, and a barn with no zone reads the default zone's day, as /tasks/today does.

The clock is pinned, never read: the summary's own clock (routes.dashboard._now_utc) and the engine's
(task_engine.now_utc, which GET /tasks/today and the skip route read) are set to one instant, and every time in the
data is built from that instant on the barn's clock. Real app, normal JWTs, real MongoDB.

Also here (issues #1749, items 2 and 3, and #1746): the lessons tile reads the starts the staff list of a day's lessons
reads (GET /lessons?day=), every one of them however many there are, through an index the app's startup makes.
"""
from __future__ import annotations

import inspect
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import task_engine
from core import barn_clock, care_dose_outcomes, lifespan
from core.auth import create_token
from routes import dashboard

BARN = "ff01r003day_barn"
HORSE = "ff01r003day_horse"
CENTRAL = "America/Chicago"

# The barn's clock at each pinned moment: a fixed day and wall time, read in the barn's zone. Winter and summer, so the
# day's bounds follow the barn's offset on that date (UTC-6, then UTC-5), never a fixed one. At 7 pm in winter the UTC
# day turned over an hour ago; at 7 pm in daylight time it is midnight UTC exactly.
MOMENTS = {
    "morning": ((2031, 1, 15), (8, 0)),
    "evening": ((2031, 1, 15), (19, 0)),
    "before_midnight": ((2031, 1, 15), (23, 59)),
    "after_midnight": ((2031, 1, 16), (0, 1)),
    "summer_evening": ((2031, 7, 15), (19, 0)),
}


def _moment(name: str, zone: str = CENTRAL) -> datetime:
    (year, month, day), (hour, minute) = MOMENTS[name]
    return datetime(year, month, day, hour, minute, tzinfo=ZoneInfo(zone)).astimezone(timezone.utc)


def _on_the_barns_clock(now: datetime, zone: str, days: int, hour: int, minute: int = 0) -> datetime:
    """`days` after the pinned moment's own day on the barn's clock, at that wall time."""
    day = now.astimezone(ZoneInfo(zone)).date() + timedelta(days=days)
    return datetime.combine(day, time(hour, minute), ZoneInfo(zone))


@pytest.fixture
def clock(monkeypatch):
    """Pins the summary's own clock and the engine's to one instant."""
    # The missed-dose count is not behind the dose switch, so these tests hold whatever the process sets it to. With
    # it on, the dose check reads the real clock (core.care_dose_outcomes.check) and refuses a dose recorded at the
    # pinned instant, in 2031, as a time ahead.
    monkeypatch.delenv(care_dose_outcomes.ENV, raising=False)

    def pin(now: datetime) -> datetime:
        monkeypatch.setattr(dashboard, "_now_utc", lambda: now)
        monkeypatch.setattr(task_engine, "now_utc", lambda: now)
        return now
    return pin


def _world(db, zone=CENTRAL):
    """A barn on `zone` (none at all when `zone` is None), one horse and its manager's headers."""
    db.barns.insert_one({"id": BARN, "name": "Synthetic barn", "status": "active",
                         **({"timezone": zone} if zone else {})})
    db.horses.insert_one({"id": HORSE, "barn_id": BARN, "name": "Synthetic horse", "status": "active"})
    uid = "ff01r003day_manager"
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": "Synthetic Manager",
                         "role": "barn_manager", "barn_id": BARN, "email_verified": True, "account_status": "active",
                         "role_status": "active"})
    return {"Authorization": f"Bearer {create_token(uid, 'barn_manager', BARN)}"}


def _task(db, task_id: str, category: str, when: datetime, status: str = "scheduled"):
    """A task as the engine stores it: its time is a UTC instant (task_engine.iso)."""
    stamp = task_engine.iso(when)
    db.tasks.insert_one({"id": task_id, "tenant_id": "default", "barn_id": BARN, "title": f"Synthetic {task_id}",
                         "category": category, "status": status, "scheduled_at": stamp, "linked_horse_ids": [HORSE],
                         "priority": "normal", "created_at": stamp, "updated_at": stamp})


def _as_a_screen_writes(when: datetime) -> str:
    """new Date(...).toISOString(): what the Lessons form sends as a start and a device sends as completed_at."""
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _summary(client, headers):
    response = client.get("/api/dashboard/summary", headers=headers)
    assert response.status_code == 200, response.text[:300]
    return response.json()


def _today(client, headers):
    response = client.get("/api/tasks/today", headers=headers)
    assert response.status_code == 200, response.text[:300]
    body = response.json()
    return body, [task for group in body["groups"].values() for task in group]


def test_at_7pm_in_us_central_that_evenings_feed_still_counts_and_tomorrow_mornings_does_not(
        client, isolated_app_database, clock):
    db, now = isolated_app_database, clock(_moment("evening"))
    headers = _world(db)

    def at(days, hour, minute=0):
        return _on_the_barns_clock(now, CENTRAL, days, hour, minute)

    # Today on the barn's clock: two feeds done, the 5 pm feed and the night check still to do.
    _task(db, "feed-am", "feed", at(0, 7), "completed")
    _task(db, "feed-noon", "feed", at(0, 12), "completed")
    _task(db, "feed-pm", "feed", at(0, 17))
    _task(db, "feed-night", "feed", at(0, 21))
    # Tomorrow's, already on the board.
    _task(db, "feed-am-tomorrow", "feed", at(1, 7))
    _task(db, "feed-noon-tomorrow", "feed", at(1, 12))
    _task(db, "dose-am", "medication", at(0, 8), "completed")
    _task(db, "dose-pm", "medication", at(0, 17, 30))
    _task(db, "dose-am-tomorrow", "medication", at(1, 8))
    _task(db, "dose-pm-tomorrow", "medication", at(1, 17, 30))

    body = _summary(client, headers)
    # By the UTC day (6 pm to 6 pm on this barn's clock) these read 3, 3 and 2: the night check and tomorrow's work.
    assert (body["feed_pending"], body["feed_today_total"], body["meds_due"]) == (2, 4, 1)

    # The same day GET /tasks/today serves at this moment, and the same feed.
    today, listed = _today(client, headers)
    assert (today["timezone"], today["local_date"]) == (CENTRAL, now.astimezone(ZoneInfo(CENTRAL)).date().isoformat())
    feed = sorted(t["id"] for t in listed if t["category"] == "feed")
    assert feed == ["feed-am", "feed-night", "feed-noon", "feed-pm"] and body["feed_today_total"] == len(feed)
    assert body["meds_due"] == sum(t["category"] == "medication" and t["status"] != "completed" for t in listed)


# One time of day at one pinned moment: (days after the moment's own day on the barn's clock, hour, minute).
@pytest.mark.parametrize("moment,slot,on_the_day", [
    pytest.param("evening", (0, 17, 0), True, id="evening-that_evenings_feed_time"),
    pytest.param("evening", (0, 7, 0), True, id="evening-that_morning"),
    pytest.param("evening", (0, 21, 0), True, id="evening-later_that_night"),
    pytest.param("evening", (1, 7, 0), False, id="evening-tomorrow_morning"),
    pytest.param("evening", (-1, 21, 0), False, id="evening-the_night_before"),
    pytest.param("before_midnight", (0, 0, 0), True, id="before_midnight-the_days_first_minute"),
    pytest.param("before_midnight", (0, 23, 59), True, id="before_midnight-the_days_last_minute"),
    pytest.param("before_midnight", (1, 0, 0), False, id="before_midnight-the_next_days_first_minute"),
    pytest.param("before_midnight", (1, 7, 0), False, id="before_midnight-tomorrow_morning"),
    pytest.param("after_midnight", (0, 0, 0), True, id="after_midnight-the_new_days_first_minute"),
    pytest.param("after_midnight", (0, 23, 59), True, id="after_midnight-the_new_days_last_minute"),
    pytest.param("after_midnight", (-1, 23, 59), False, id="after_midnight-the_old_days_last_minute"),
    pytest.param("after_midnight", (-1, 17, 0), False, id="after_midnight-the_old_days_evening_feed_time"),
    pytest.param("morning", (-1, 21, 0), False, id="morning-last_night"),
    pytest.param("morning", (0, 21, 0), True, id="morning-tonight"),
    pytest.param("summer_evening", (0, 17, 0), True, id="summer_evening-that_evenings_feed_time"),
    pytest.param("summer_evening", (0, 0, 0), True, id="summer_evening-the_days_first_minute"),
    pytest.param("summer_evening", (1, 0, 0), False, id="summer_evening-the_next_days_first_minute"),
    pytest.param("summer_evening", (1, 7, 0), False, id="summer_evening-tomorrow_morning"),
])
def test_feed_and_medication_count_on_the_barns_own_day_and_no_other(
        client, isolated_app_database, clock, moment, slot, on_the_day):
    db, now = isolated_app_database, clock(_moment(moment))
    headers = _world(db)
    when = _on_the_barns_clock(now, CENTRAL, *slot)
    # One still to do and one done in each category: the done one is in the day's feed total, never pending or due.
    for category in ("feed", "medication"):
        _task(db, f"{category}-to-do", category, when)
        _task(db, f"{category}-done", category, when, "completed")
    body = _summary(client, headers)
    counted = (body["feed_pending"], body["feed_today_total"], body["meds_due"])
    assert counted == ((1, 2, 1) if on_the_day else (0, 0, 0))


@pytest.mark.parametrize("moment,recorded,on_the_day", [
    pytest.param("evening", (0, 17, 30), True, id="evening-refused_at_that_evenings_dose"),
    pytest.param("evening", (0, 8, 0), True, id="evening-refused_that_morning"),
    pytest.param("evening", (0, 18, 30), True, id="evening-refused_half_an_hour_ago"),
    pytest.param("evening", (-1, 21, 0), False, id="evening-refused_the_night_before"),
    pytest.param("morning", (-1, 21, 0), False, id="morning-refused_last_night"),
    pytest.param("morning", (0, 7, 30), True, id="morning-refused_this_morning"),
    pytest.param("after_midnight", (-1, 23, 30), False, id="after_midnight-refused_before_midnight"),
    pytest.param("after_midnight", (0, 0, 0), True, id="after_midnight-refused_at_midnight"),
])
def test_a_refused_dose_is_missed_on_the_barns_day_it_was_recorded(
        client, isolated_app_database, clock, moment, recorded, on_the_day):
    db, now = isolated_app_database, clock(_moment(moment))
    headers = _world(db)
    when = _on_the_barns_clock(now, CENTRAL, *recorded)
    # A dose and a feed, each refused at that time: a refused feed is never a missed dose.
    for category in ("medication", "feed"):
        _task(db, f"{category}-refused", category, when - timedelta(minutes=30))
        refused = client.post(f"/api/tasks/{category}-refused/skip", headers=headers,
                              json={"client_completion_id": f"ff01r003day-{category}", "refused": True,
                                    "reason": "would not take it", "completed_at": _as_a_screen_writes(when)})
        assert refused.status_code == 200, refused.text[:300]
    assert _summary(client, headers)["meds_missed"] == (1 if on_the_day else 0)


# A lesson's start is stored as it was sent: the Lessons form sends a UTC instant, a booked opening is written on the
# barn's clock with its offset (core/lesson_openings), and a start with no offset is the barn's own wall time.
WRITTEN = {
    "as_the_lessons_form_sends_it": _as_a_screen_writes,
    "as_a_booked_opening_is_written": lambda when: when.isoformat(),
    "as_the_barns_wall_time": lambda when: when.replace(tzinfo=None).isoformat(),
}


@pytest.mark.parametrize("written", sorted(WRITTEN))
@pytest.mark.parametrize("moment,start,on_the_day", [
    pytest.param("evening", (0, 20, 0), True, id="evening-tonights_lesson"),
    pytest.param("evening", (0, 10, 0), True, id="evening-that_mornings_lesson"),
    pytest.param("evening", (1, 9, 0), False, id="evening-tomorrow_mornings_lesson"),
    pytest.param("after_midnight", (-1, 20, 0), False, id="after_midnight-last_nights_lesson"),
    pytest.param("after_midnight", (0, 20, 0), True, id="after_midnight-tonights_lesson"),
])
def test_a_lesson_counts_on_the_barns_own_day_however_its_start_was_written(
        client, isolated_app_database, clock, moment, start, on_the_day, written):
    db, now = isolated_app_database, clock(_moment(moment))
    headers = _world(db)
    when = _on_the_barns_clock(now, CENTRAL, *start)
    db.lessons.insert_one({"id": "ff01r003day_lesson", "barn_id": BARN, "horse_id": HORSE, "status": "scheduled",
                           "start_time": WRITTEN[written](when), "duration_min": 60})
    assert _summary(client, headers)["lessons_today"] == (1 if on_the_day else 0)


# Every way a start is written above, and one written with another zone's offset: an hour ahead of this barn's.
WRITTEN_AT_THE_EDGES = {
    **WRITTEN,
    "with_another_zones_offset": lambda when: when.astimezone(ZoneInfo("America/New_York")).isoformat(),
}


@pytest.mark.parametrize("written", sorted(WRITTEN_AT_THE_EDGES))
@pytest.mark.parametrize("start,on_the_day", [
    pytest.param((-1, 23, 59), False, id="the_last_minute_before_the_day"),
    pytest.param((0, 0, 0), True, id="the_days_first_minute"),
    pytest.param((0, 23, 59), True, id="the_days_last_minute"),
    pytest.param((1, 0, 0), False, id="the_first_minute_after_the_day"),
])
@pytest.mark.parametrize("moment", ["morning", "evening"])
def test_a_lesson_at_either_edge_of_the_barns_day_counts_on_its_own_side_of_midnight(
        client, isolated_app_database, clock, moment, start, on_the_day, written):
    """The lead (28 Nov 2026): "tests at both edges of the barn's day and for a lesson whose stored start has a
    different offset from the barn's". Both midnights of the barn's day, a minute either side, read in the morning and
    in the evening, with the start written each way: as a UTC instant, with the barn's own offset, with none, and with
    another zone's."""
    db, now = isolated_app_database, clock(_moment(moment))
    headers = _world(db)
    when = _on_the_barns_clock(now, CENTRAL, *start)
    db.lessons.insert_one({"id": "ff01r003day_lesson", "barn_id": BARN, "horse_id": HORSE, "status": "scheduled",
                           "start_time": WRITTEN_AT_THE_EDGES[written](when), "duration_min": 60})
    assert _summary(client, headers)["lessons_today"] == (1 if on_the_day else 0)


@pytest.mark.parametrize("slot,on_the_day", [
    pytest.param((0, 0, 0), True, id="the_utc_days_first_minute"),
    pytest.param((0, 23, 59), True, id="the_utc_days_last_minute"),
    pytest.param((-1, 23, 59), False, id="the_day_befores_last_minute"),
    pytest.param((1, 0, 0), False, id="the_next_days_first_minute"),
])
def test_a_barn_whose_zone_is_utc_reads_the_utc_day_as_before(client, isolated_app_database, clock, slot, on_the_day):
    """A pin: the same instant as the Central barn's 7 pm, read by a barn on UTC."""
    db, now = isolated_app_database, clock(_moment("evening"))
    headers = _world(db, zone="UTC")
    when = _on_the_barns_clock(now, "UTC", *slot)
    for category in ("feed", "medication"):
        _task(db, f"{category}-to-do", category, when)
        _task(db, f"{category}-done", category, when, "completed")
    db.lessons.insert_many([
        {"id": f"ff01r003day_lesson_{n}", "barn_id": BARN, "horse_id": HORSE, "status": "scheduled",
         "start_time": write(when), "duration_min": 60} for n, write in enumerate(WRITTEN.values())])
    body = _summary(client, headers)
    counted = (body["feed_pending"], body["feed_today_total"], body["meds_due"], body["lessons_today"])
    assert counted == ((1, 2, 1, 3) if on_the_day else (0, 0, 0, 0))


@pytest.mark.parametrize("recorded,on_the_day", [
    pytest.param((0, 0, 0), True, id="refused_in_the_utc_days_first_minute"),
    pytest.param((-1, 23, 59), False, id="refused_in_the_day_befores_last_minute"),
])
def test_a_utc_barns_missed_doses_are_read_by_the_utc_day_as_before(
        client, isolated_app_database, clock, recorded, on_the_day):
    db, now = isolated_app_database, clock(_moment("evening"))
    headers = _world(db, zone="UTC")
    when = _on_the_barns_clock(now, "UTC", *recorded)
    _task(db, "medication-refused", "medication", when - timedelta(minutes=30))
    refused = client.post("/api/tasks/medication-refused/skip", headers=headers,
                          json={"client_completion_id": "ff01r003day-utc", "refused": True,
                                "reason": "would not take it", "completed_at": _as_a_screen_writes(when)})
    assert refused.status_code == 200, refused.text[:300]
    assert _summary(client, headers)["meds_missed"] == (1 if on_the_day else 0)


AHEAD = "Pacific/Auckland"


@pytest.mark.parametrize("slot,on_the_day", [
    pytest.param((0, 16, 0), True, id="this_afternoon"),
    pytest.param((0, 9, 0), True, id="this_morning"),
    pytest.param((-1, 16, 0), False, id="yesterday_afternoon"),
])
def test_a_barn_ahead_of_utc_counts_its_own_day_too(client, isolated_app_database, clock, slot, on_the_day):
    """A barn thirteen hours ahead of UTC, at 8 am: on the UTC clock it is still the evening before. By the UTC day
    this afternoon was not today and yesterday afternoon was, and the lesson the form sent for this morning is written
    with yesterday's date."""
    db, now = isolated_app_database, clock(_moment("morning", AHEAD))
    headers = _world(db, zone=AHEAD)
    when = _on_the_barns_clock(now, AHEAD, *slot)
    for category in ("feed", "medication"):
        _task(db, f"{category}-to-do", category, when)
        _task(db, f"{category}-done", category, when, "completed")
    db.lessons.insert_many([
        {"id": f"ff01r003day_lesson_{n}", "barn_id": BARN, "horse_id": HORSE, "status": "scheduled",
         "start_time": write(when), "duration_min": 60} for n, write in enumerate(WRITTEN.values())])
    body = _summary(client, headers)
    counted = (body["feed_pending"], body["feed_today_total"], body["meds_due"], body["lessons_today"])
    assert counted == ((1, 2, 1, 3) if on_the_day else (0, 0, 0, 0))


@pytest.mark.parametrize("zone,moment,start,offset_hours,on_the_day", [
    pytest.param(AHEAD, "morning", (0, 0, 30), -12, True, id="written_two_days_back_and_today_on_the_barns_clock"),
    pytest.param("Pacific/Pago_Pago", "evening", (0, 23, 30), 14, True,
                 id="written_two_days_on_and_today_on_the_barns_clock"),
    pytest.param(AHEAD, "morning", (1, 13, 0), -12, False, id="written_today_and_tomorrow_on_the_barns_clock"),
])
def test_a_start_written_with_a_far_offset_counts_on_the_barns_day_alone(
        client, isolated_app_database, clock, zone, moment, start, offset_hours, on_the_day):
    """No screen writes these, but POST /lessons takes a start with any ISO offset (-12:00 to +14:00), so a start's
    written date can be two days from the barn's. The read takes the starts written from two days before the barn's
    day to three after, and each start's own day on the barn's clock decides."""
    db, now = isolated_app_database, clock(_moment(moment, zone))
    headers = _world(db, zone=zone)
    when = _on_the_barns_clock(now, zone, *start)
    written = when.astimezone(timezone(timedelta(hours=offset_hours))).isoformat()
    db.lessons.insert_one({"id": "ff01r003day_lesson", "barn_id": BARN, "horse_id": HORSE, "status": "scheduled",
                           "start_time": written, "duration_min": 60})
    assert _summary(client, headers)["lessons_today"] == (1 if on_the_day else 0)


def test_a_barn_with_no_zone_reads_the_day_tasks_today_reads(client, isolated_app_database, clock):
    """No zone on the barn: GET /tasks/today reads core.barn_clock's default zone, and so does the summary. The moment
    is 7 pm on that zone's clock."""
    default = barn_clock.DEFAULT_TIMEZONE
    db, now = isolated_app_database, clock(_moment("evening", default))
    headers = _world(db, zone=None)
    _task(db, "feed-noon", "feed", _on_the_barns_clock(now, default, 0, 12), "completed")
    _task(db, "feed-pm", "feed", _on_the_barns_clock(now, default, 0, 17))
    _task(db, "feed-am-tomorrow", "feed", _on_the_barns_clock(now, default, 1, 7))
    today, listed = _today(client, headers)
    assert today["timezone"] == default
    assert sorted(t["id"] for t in listed) == ["feed-noon", "feed-pm"]
    body = _summary(client, headers)
    assert (body["feed_pending"], body["feed_today_total"]) == (1, 2)


# Ways a start is stored that no screen writes. POST /lessons takes ISO's basic form (a date with no dashes), as the
# barn's wall time or as a UTC instant. A space after a start is not written by POST /lessons today; a row that
# carries one is listed by GET /lessons?day=, which reads the start without it.
STORED_AS_NO_SCREEN_WRITES = {
    "in_isos_basic_form": lambda when: when.replace(tzinfo=None).strftime("%Y%m%dT%H%M%S"),
    "in_isos_basic_form_as_a_utc_instant": lambda when: when.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
    "with_a_space_after_it": lambda when: when.replace(tzinfo=None).isoformat() + " ",
}


@pytest.mark.parametrize("written", sorted(STORED_AS_NO_SCREEN_WRITES))
@pytest.mark.parametrize("start,on_the_day", [
    pytest.param((0, 14, 0), True, id="this_afternoon"),
    pytest.param((0, 0, 0), True, id="the_days_first_minute"),
    pytest.param((0, 23, 59), True, id="the_days_last_minute"),
    pytest.param((-1, 23, 59), False, id="the_last_minute_before_the_day"),
    pytest.param((1, 0, 0), False, id="the_first_minute_after_the_day"),
])
def test_a_lesson_stored_in_isos_basic_form_or_with_a_space_after_it_counts_on_the_barns_own_day(
        client, isolated_app_database, clock, start, on_the_day, written):
    """The lead (issue #1749 item 2, 28 Nov 2026): "The dashboard's lessons tile reads fewer start forms than the staff
    list of a day's lessons." and "So a lesson made by an API caller with a basic-form start is listed for the day and
    not counted on the tile." A lesson today on the barn's clock stored either way is counted, at the day's first and
    last minute too, and not a minute outside it."""
    db, now = isolated_app_database, clock(_moment("evening"))
    headers = _world(db)
    when = _on_the_barns_clock(now, CENTRAL, *start)
    db.lessons.insert_one({"id": "ff01r003day_lesson", "barn_id": BARN, "horse_id": HORSE, "status": "scheduled",
                           "start_time": STORED_AS_NO_SCREEN_WRITES[written](when), "duration_min": 60})
    assert _summary(client, headers)["lessons_today"] == (1 if on_the_day else 0)


def test_the_tile_counts_the_lessons_the_staff_list_of_the_day_lists(client, isolated_app_database, clock):
    """The lead (issue #1749 item 2, 28 Nov 2026): "Wanted: one shared read for the tile and the list, so they cannot
    disagree." One barn at one pinned instant, 7 pm on its clock. Today's lessons are stored every way this file and
    the list's own tests know: a UTC instant, the barn's offset, no offset, another zone's offset, ISO's basic form, a
    space after the start, and a date alone; with a lesson a minute either side of the day each way, and another
    barn's lesson. The tile's count is the number of rows GET /lessons?day=<the barn's own date> returns to the same
    manager. No horse here is fenced from the manager and the day has fewer than 500 lessons, so the list's two own
    rules (its fence and its 500) do not come into it."""
    db, now = isolated_app_database, clock(_moment("evening"))
    headers = _world(db)
    day = now.astimezone(ZoneInfo(CENTRAL)).date()
    on_the_day, outside = {}, {}
    ways = {**WRITTEN_AT_THE_EDGES, **STORED_AS_NO_SCREEN_WRITES}
    for hour, (way, write) in enumerate(sorted(ways.items()), start=9):
        on_the_day[f"{way}-today"] = write(_on_the_barns_clock(now, CENTRAL, 0, hour))
        on_the_day[f"{way}-the_days_first_minute"] = write(_on_the_barns_clock(now, CENTRAL, 0, 0, 0))
        on_the_day[f"{way}-the_days_last_minute"] = write(_on_the_barns_clock(now, CENTRAL, 0, 23, 59))
        outside[f"{way}-the_minute_before_the_day"] = write(_on_the_barns_clock(now, CENTRAL, -1, 23, 59))
        outside[f"{way}-the_minute_after_the_day"] = write(_on_the_barns_clock(now, CENTRAL, 1, 0, 0))
    on_the_day["a_date_alone"] = day.isoformat()
    on_the_day["a_date_alone_in_isos_basic_form"] = day.strftime("%Y%m%d")
    outside["the_date_before"] = (day - timedelta(days=1)).isoformat()
    outside["the_date_after_in_isos_basic_form"] = (day + timedelta(days=1)).strftime("%Y%m%d")
    db.lessons.insert_many(
        [{"id": name, "barn_id": BARN, "horse_id": HORSE, "status": "scheduled", "start_time": start,
          "duration_min": 60} for name, start in {**on_the_day, **outside}.items()]
        + [{"id": "another_barns_lesson_today", "barn_id": "ff01r003day_another_barn", "status": "scheduled",
            "start_time": _as_a_screen_writes(_on_the_barns_clock(now, CENTRAL, 0, 10)), "duration_min": 60}])

    listed = client.get("/api/lessons", headers=headers, params={"day": day.isoformat()})
    assert listed.status_code == 200, listed.text[:300]
    # The list, as its own tests hold it: every lesson of the day and no other.
    assert sorted(row["id"] for row in listed.json()) == sorted(on_the_day)
    assert _summary(client, headers)["lessons_today"] == len(listed.json())


def test_the_tile_counts_every_lesson_of_the_day_past_five_thousand(client, isolated_app_database, clock):
    """The lead (issue #1749 item 3, 28 Nov 2026): "The tile's read stops at 5,000 rows without saying so." and "Past
    that the count is low and nothing marks it." 5,001 lessons on the barn's day are counted as 5,001: the read has no
    row cap."""
    db, now = isolated_app_database, clock(_moment("evening"))
    headers = _world(db)
    start = _as_a_screen_writes(_on_the_barns_clock(now, CENTRAL, 0, 10))
    db.lessons.insert_many([{"id": f"ff01r003day_lesson_{n}", "barn_id": BARN, "horse_id": HORSE,
                             "status": "scheduled", "start_time": start, "duration_min": 60} for n in range(5001)])
    assert _summary(client, headers)["lessons_today"] == 5001


LESSONS_KEYS = [("barn_id", 1), ("start_time", 1)]


def _lessons_indexes_on_barn_and_start(db):
    """The lessons indexes on exactly (barn_id, start_time), whatever their names: {name: info}."""
    return {name: info for name, info in db.lessons.index_information().items()
            if [tuple(key) for key in info["key"]] == LESSONS_KEYS}


def test_startup_makes_the_lessons_index_on_barn_and_start(client, isolated_app_database):
    """The lead (issue #1746, 28 Nov 2026): "The index (barn_id, start_time) on lessons, created in the startup block
    ... with a test that startup creates it and that the dashboard's read uses it (an explain on a seeded
    collection)." The test client has run the app's startup against this database. Exactly one index on those keys,
    found by its keys (core/lifespan._ensure_index_on_keys gives it MongoDB's own name), and not unique, so no row
    already there can stop it being made."""
    made = _lessons_indexes_on_barn_and_start(isolated_app_database)
    assert len(made) == 1, sorted(isolated_app_database.lessons.index_information())
    assert not next(iter(made.values())).get("unique")


def test_the_lessons_index_is_made_in_a_startup_step_of_its_own_that_never_stops_a_boot():
    """The lead (#1759, 28 Nov 2026, 22:01Z): "Use _ensure_index_on_keys in a step of its own, the file's newer
    convention for exactly this case (its docstring says hand-made and Atlas indexes exist). A only moves the failure
    where it skips nothing; B removes it." So an index on these keys made by hand under another name is left as it is,
    and a failure to make it is logged by name and costs speed, never a start or another index."""
    source = inspect.getsource(lifespan)
    assert ('            try:\n'
            '                await _ensure_index_on_keys(db.lessons, [("barn_id", 1), ("start_time", 1)])\n'
            '            except Exception:\n'
            '                logger.exception("lessons-by-barn index creation failed') in source
    # Not in the trainer-elsewhere step, where its failure would skip the indexes after it.
    step = source[source.index("for trainer_field in ("):source.index('logger.exception("trainer-elsewhere index')]
    assert '("barn_id", 1), ("start_time", 1)' not in step


def _stages(plan):
    """Every stage of a query plan, whatever its shape."""
    if isinstance(plan, dict):
        if "stage" in plan:
            yield plan
        for value in plan.values():
            yield from _stages(value)
    elif isinstance(plan, list):
        for value in plan:
            yield from _stages(value)


def test_the_tiles_read_of_lessons_scans_the_index_in_both_its_branches(
        client, isolated_app_database, clock, monkeypatch):
    """The lead (issue #1746, 28 Nov 2026): "a test that startup creates it and that the dashboard's read uses it (an
    explain on a seeded collection)." Four thousand lessons across ten barns, forty days of them, the day before's and
    the day after's stored in ISO's basic form. The read the summary itself sends is caught and explained: no
    collection scan, both of its ranges (the dashed dates and the basic form's) bounded on the index startup made, and
    only the keys of this barn's starts written in the window are read, not the barn's history."""
    from motor.motor_asyncio import AsyncIOMotorCollection
    db, now = isolated_app_database, clock(_moment("evening"))
    headers = _world(db)
    rows = []
    for barn in [BARN] + [f"ff01r003day_barn_{n}" for n in range(9)]:
        for n in range(400):
            # Ten a day, from twenty days before the barn's day to nineteen after.
            days = n % 40 - 20
            when = _on_the_barns_clock(now, CENTRAL, days, 8 + n % 10)
            write = STORED_AS_NO_SCREEN_WRITES["in_isos_basic_form"] if days in (-1, 1) else _as_a_screen_writes
            rows.append({"id": f"{barn}_lesson_{n}", "barn_id": barn, "status": "scheduled", "start_time": write(when),
                         "duration_min": 60})
    db.lessons.insert_many(rows)

    sent, real = [], AsyncIOMotorCollection.find

    def find(collection, *args, **kwargs):
        if collection.name == "lessons":
            sent.append(args)
        return real(collection, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "find", find)
    assert _summary(client, headers)["lessons_today"] == 10
    monkeypatch.setattr(AsyncIOMotorCollection, "find", real)
    assert len(sent) == 1, sent
    query, projection = sent[0]

    plan = db.command("explain", {"find": "lessons", "filter": query, "projection": projection},
                      verbosity="executionStats")
    winning = plan["queryPlanner"]["winningPlan"]
    assert "COLLSCAN" not in str(winning), winning
    scans = [stage for stage in _stages(winning) if stage["stage"] == "IXSCAN"]
    (index_name,) = _lessons_indexes_on_barn_and_start(db)
    assert scans and all(stage["indexName"] == index_name for stage in scans), winning
    bounds = " ".join(str(stage["indexBounds"]["start_time"]) for stage in scans)
    first = now.astimezone(ZoneInfo(CENTRAL)).date() - timedelta(days=2)
    assert first.isoformat() in bounds and first.strftime("%Y%m%d") in bounds, bounds
    assert "MinKey" not in bounds and "MaxKey" not in bounds, bounds
    written_in_the_window = db.lessons.count_documents(query)
    stats = plan["executionStats"]
    # Five days of the barn's forty: ten starts a day, a few either side by the written date.
    assert 40 <= written_in_the_window <= 70 and stats["nReturned"] == written_in_the_window
    assert stats["totalKeysExamined"] <= written_in_the_window + 4, stats["totalKeysExamined"]
    assert stats["totalDocsExamined"] <= written_in_the_window, stats["totalDocsExamined"]


@pytest.mark.parametrize("start_iso,end_iso", [
    pytest.param("2026-03-08T06:00:00+00:00", "2026-03-09T05:00:00+00:00", id="spring-23-hours"),
    pytest.param("2026-11-01T05:00:00+00:00", "2026-11-02T06:00:00+00:00", id="fall-25-hours"),
])
def test_feed_barn_today_matches_dashboard_and_excludes_next_midnight(
        client, isolated_app_database, clock, start_iso, end_iso):
    db = isolated_app_database
    start, end = datetime.fromisoformat(start_iso), datetime.fromisoformat(end_iso)
    clock(end - timedelta(hours=1))
    headers = _world(db)

    _task(db, "previous-day", "feed", start - timedelta(seconds=1))
    _task(db, "barn-start", "feed", start)
    _task(db, "day-interior", "feed", start + timedelta(hours=12), "completed")
    _task(db, "last-second", "feed", end - timedelta(seconds=1))
    _task(db, "next-midnight", "feed", end)

    expected = {"barn-start", "day-interior", "last-second"}
    response = client.get("/api/tasks", headers=headers, params={"category": "feed", "barn_today": "true"})
    assert response.status_code == 200, response.text[:300]
    assert {task["id"] for task in response.json()["items"]} == expected

    summary = _summary(client, headers)
    assert (summary["feed_pending"], summary["feed_today_total"]) == (2, len(expected))

    legacy = client.get("/api/tasks", headers=headers,
                        params={"category": "feed", "start": start_iso, "end": end_iso})
    assert legacy.status_code == 200, legacy.text[:300]
    assert {task["id"] for task in legacy.json()["items"]} == expected | {"next-midnight"}

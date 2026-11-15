"""Calendar import, step C1 (founder, 15 Nov 2026): a calendar file previewed as rows; nothing is written.

Real app and MongoDB. The barn keeps Chicago time. Future events are in 2099; past ones are read relative to the
clock inside each test, so nothing here depends on the day it runs.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core import calendar_import as ci
from core.auth import create_token

BARN = "barn_cal"
ROLES = {"trainer_cal": "trainer", "trainer_two": "trainer", "manager_cal": "barn_manager", "groom_cal": "groom"}


def h(user="trainer_cal"):
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,programs,calendar_import")
    monkeypatch.setattr(ci, "FUTURE_DAYS", 365 * 100)   # 2099 events stay inside the window; the cap has its own test
    d = isolated_app_database
    d.barns.insert_one({"id": BARN, "name": "Cal Barn", "status": "active", "timezone": "America/Chicago"})
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                            "email_verified": True, "account_status": "active", "role_status": "active",
                            "minor_status": "adult"})
    d.riders.insert_many([{"id": "r_ada", "barn_id": BARN, "full_name": "Ada Lovelace", "minor_status": "adult"},
                          {"id": "r_bea", "barn_id": BARN, "full_name": "Bea Smith", "minor_status": "adult"},
                          {"id": "r_ada2", "barn_id": BARN, "full_name": "Ada King", "minor_status": "adult"},
                          {"id": "r_gone", "barn_id": BARN, "full_name": "Old Rider", "deleted": True}])
    d.horses.insert_many([{"id": "h_apple", "barn_id": BARN, "name": "Apple"},
                          {"id": "h_berry", "barn_id": BARN, "name": "Berry"}])
    return d


def cal(*events: str) -> str:
    return "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Test//EN\r\n" + "".join(events) + "END:VCALENDAR\r\n"


def ev(uid: str, summary: str, start: str, *extra: str, end: str = None) -> str:
    """An event; its start in Chicago time unless it ends in Z, or unless ``extra`` gives its own DTSTART line."""
    lines = [f"UID:{uid}", f"SUMMARY:{summary}"]
    if not any(x.startswith("DTSTART") for x in extra):
        lines.append(f"DTSTART:{start}" if start.endswith("Z") else f"DTSTART;TZID=America/Chicago:{start}")
    if end:
        lines.append(f"DTEND;TZID=America/Chicago:{end}")
    return "BEGIN:VEVENT\r\n" + "\r\n".join(lines + list(extra)) + "\r\nEND:VEVENT\r\n"


def preview(client, text, user="trainer_cal", **body):
    return client.post("/api/calendar-import/preview", headers=h(user), json={"ics": text, **body})


def rows(client, text, **kw):
    response = preview(client, text, **kw)
    assert response.status_code == 200, response.text
    return response.json()["rows"]


def one(client, text, **kw):
    got = rows(client, text, **kw)
    assert len(got) == 1, got
    return got[0]


def past_stamp(days: int) -> str:
    when = datetime.now(timezone.utc) - timedelta(days=days)
    return when.strftime("%Y%m%dT150000Z")


# ---------------------------------------------------------------- the switch and who may import

def test_switch_off_hides_the_preview(client, db, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,programs")
    assert preview(client, cal()).status_code == 404


def test_a_trainer_previews_their_own_calendar_only(client, db):
    assert preview(client, cal(), trainer_user_id="trainer_two").status_code == 403
    assert preview(client, cal()).json()["trainer_user_id"] == "trainer_cal"


def test_management_names_a_current_trainer(client, db):
    assert preview(client, cal(), user="manager_cal").status_code == 422
    assert preview(client, cal(), user="manager_cal", trainer_user_id="groom_cal").status_code == 422
    assert preview(client, cal(), user="manager_cal", trainer_user_id="trainer_two").json()["trainer_user_id"] == "trainer_two"


def test_other_roles_cannot_import(client, db):
    assert preview(client, cal(), user="groom_cal").status_code == 403


def test_text_that_isnt_a_calendar_is_refused_in_words(client, db):
    response = preview(client, "name,date\nApple,2099-01-01\n")
    assert response.status_code == 422 and response.json()["detail"]["code"] == "not_a_calendar"


def test_nothing_is_written(client, db):
    before = {c: db[c].count_documents({}) for c in ("lessons", "training", "lesson_openings", "lesson_standing_commitments")}
    rows(client, cal(ev("u1", "Lesson Ada Lovelace", "20990105T160000"),
                     ev("u2", "Lesson Bea Smith", "20990105T160000", "RRULE:FREQ=WEEKLY;BYDAY=MO")))
    assert before == {c: db[c].count_documents({}) for c in before}


# ---------------------------------------------------------------- what each event becomes

def test_a_future_lesson_naming_a_rider(client, db):
    row = one(client, cal(ev("u1", "Lesson - Ada Lovelace on Apple", "20990105T160000", end="20990105T164500")))
    assert (row["kind"], row["status"], row["rider_id"]) == ("lesson", "ready", "r_ada")
    assert row["start"] == "2099-01-05T16:00:00-06:00" and row["duration_min"] == 45
    assert row["horses"] == [{"id": "h_apple", "name": "Apple"}]


def test_a_weekly_lesson_is_a_standing_weekly_lesson_per_day(client, db):
    got = rows(client, cal(ev("u1", "Bea Smith lesson", "20990105T170000",
                              "RRULE:FREQ=WEEKLY;BYDAY=MO,WE;UNTIL=20990301T000000Z")))
    assert [(r["kind"], r["status"], r["rider_id"], r["weekly"]["weekday"], r["weekly"]["start_time"], r["weekly"]["ends_on"])
            for r in got] == [("standing_lesson", "ready", "r_bea", 0, "17:00", "2099-02-28"),
                              ("standing_lesson", "ready", "r_bea", 2, "17:00", "2099-02-28")]
    assert got[0]["weekly"]["starts_on"] == "2099-01-05" and got[1]["weekly"]["starts_on"] == "2099-01-07"
    assert got[0]["key"] != got[1]["key"]


def test_a_weekly_series_counted_in_lessons_ends_on_its_third_monday(client, db):
    row = one(client, cal(ev("u1", "Bea Smith lesson", "20990105T170000", "RRULE:FREQ=WEEKLY;COUNT=3")))
    assert row["weekly"]["ends_on"] == "2099-01-19"   # 5, 12 and 19 Jan


@pytest.mark.parametrize("rule", ["FREQ=DAILY", "FREQ=WEEKLY;INTERVAL=2;BYDAY=MO", "FREQ=MONTHLY;BYDAY=1MO"])
def test_a_repeat_a_weekly_hold_cant_hold_is_held(client, db, rule):
    row = one(client, cal(ev("u1", "Lesson Bea Smith", "20990105T170000", f"RRULE:{rule}")))
    assert row["status"] == "held" and "not once a week" in row["reasons"][0]


def test_past_training_is_a_log_and_future_training_is_planned(client, db):
    got = rows(client, cal(ev("p1", "Schooling Apple", past_stamp(3)), ev("f1", "Schooling Berry", "20990105T090000")))
    assert [(r["kind"], r["status"], r["horse_id"]) for r in got] == [
        ("past_training", "ready", "h_apple"), ("future_training", "ready", "h_berry")]
    assert got[1]["reasons"] == ["Planned on the horse's training program when imported; held if no program covers the day."]


@pytest.mark.parametrize("summary,expected", [
    ("Dentist", "Not a lesson or training"),
    ("Old Rider lesson", None),   # a removed rider never matches
])
def test_other_events_are_skipped(client, db, summary, expected):
    row = one(client, cal(ev("u1", summary, "20990105T090000")))
    if expected:
        assert (row["kind"], row["status"]) == ("skipped", "skipped") and row["reasons"][0].startswith(expected)
    else:
        assert row["rider_id"] is None and row["status"] == "needs_choice"


def test_all_day_cancelled_past_lesson_and_far_events_are_skipped(client, db):
    got = rows(client, cal(ev("a", "Lesson Ada Lovelace", "20990105", "DTSTART;VALUE=DATE:20990105"),
                           ev("c", "Lesson Ada Lovelace", "20990105T090000", "STATUS:CANCELLED"),
                           ev("p", "Lesson Ada Lovelace", past_stamp(2)),
                           ev("t", "Schooling Apple", past_stamp(500))))
    assert [r["status"] for r in got] == ["skipped"] * 4
    assert [r["reasons"][0][:20] for r in got] == ["An all-day event, wi", "Cancelled in the cal", "A past lesson: only ",
                                                   "Training more than a"]


def test_one_off_events_more_than_a_year_ahead_are_skipped(client, db, monkeypatch):
    monkeypatch.setattr(ci, "FUTURE_DAYS", 365)
    got = rows(client, cal(ev("l", "Lesson Ada Lovelace", "20990105T160000"), ev("t", "Schooling Apple", "20990105T090000"),
                           ev("s", "Lesson Bea Smith", "20990105T170000", "RRULE:FREQ=WEEKLY")))
    assert [(r["kind"], r["status"]) for r in got] == [("skipped", "skipped"), ("skipped", "skipped"),
                                                      ("standing_lesson", "ready")]   # a series has no far end
    assert got[0]["reasons"] == got[1]["reasons"] == ["More than a year ahead."]


def test_a_change_to_one_week_of_a_series_is_skipped(client, db):
    row = one(client, cal(ev("u1", "Lesson Bea Smith", "20990112T180000", "RECURRENCE-ID;TZID=America/Chicago:20990112T170000")))
    assert row["status"] == "skipped" and "one week of a repeating event" in row["reasons"][0]


def test_repeating_training_is_held(client, db):
    row = one(client, cal(ev("u1", "Schooling Apple", "20990105T090000", "RRULE:FREQ=WEEKLY")))
    assert row["status"] == "held"


# ---------------------------------------------------------------- matching riders and horses

def test_two_riders_or_a_first_name_only_need_a_choice(client, db):
    two = one(client, cal(ev("u1", "Lesson Ada Lovelace and Bea Smith", "20990105T090000")))
    assert two["status"] == "needs_choice" and two["rider_id"] is None and len(two["riders"]) == 2
    first = one(client, cal(ev("u2", "Lesson with Ada", "20990105T090000")))
    assert first["status"] == "needs_choice" and {r["id"] for r in first["riders"]} == {"r_ada", "r_ada2"}


def test_no_rider_needs_a_choice(client, db):
    row = one(client, cal(ev("u1", "Private lesson", "20990105T090000")))
    assert (row["kind"], row["status"], row["rider_id"]) == ("lesson", "needs_choice", None)


# ---------------------------------------------------------------- already here (founder: "same rider, trainer and start")

def test_a_lesson_already_here_is_not_offered_again(client, db):
    db.lessons.insert_one({"id": "l1", "barn_id": BARN, "rider_id": "r_ada", "trainer_id": "trainer_cal",
                           "start_time": "2099-01-05T22:00:00+00:00"})
    row = one(client, cal(ev("u1", "Lesson Ada Lovelace", "20990105T160000")))
    assert row["status"] == "already_here"
    other_trainer = one(client, cal(ev("u1", "Lesson Ada Lovelace", "20990105T160000")),
                        user="manager_cal", trainer_user_id="trainer_two")
    assert other_trainer["status"] == "ready"


def test_training_already_logged_that_day_is_not_offered_again(client, db):
    day = (datetime.now(timezone.utc) - timedelta(days=3)).date().isoformat()
    db.training.insert_one({"id": "t1", "barn_id": BARN, "horse_id": "h_apple", "trainer_id": "trainer_cal", "date": day})
    row = one(client, cal(ev("p1", "Schooling Apple", past_stamp(3))))
    assert row["status"] == "already_here"


def test_a_standing_hold_already_here_is_not_offered_again(client, db):
    db.lesson_openings.insert_one({"id": "lop1", "barn_id": BARN, "trainer_user_id": "trainer_cal", "status": "active",
                                   "weekday": 0, "start": "17:00"})
    db.lesson_standing_commitments.insert_one({"id": "lsc1", "barn_id": BARN, "opening_id": "lop1", "rider_id": "r_bea",
                                               "status": "active"})
    row = one(client, cal(ev("u1", "Bea Smith lesson", "20990105T170000", "RRULE:FREQ=WEEKLY")))
    assert row["status"] == "already_here"


# ---------------------------------------------------------------- reading untrusted text

def test_folded_lines_and_escapes_are_read(client, db):
    text = cal("BEGIN:VEVENT\r\nUID:u1\r\nSUMMARY:Lesson\\, Ada \r\n Lovelace\\; arena 2\r\n"
               "DTSTART;TZID=America/Chicago:20990105T160000\r\nEND:VEVENT\r\n")
    row = one(client, text)
    assert row["title"] == "Lesson, Ada Lovelace; arena 2" and row["rider_id"] == "r_ada"


@pytest.mark.parametrize("tzid,start", [("Central Standard Time", "2099-01-05T16:00:00-06:00"),
                                        ("/mozilla.org/20070129_1/America/Chicago", "2099-01-05T16:00:00-06:00"),
                                        ("America/New_York", "2099-01-05T15:00:00-06:00")])
def test_time_zones_are_read_and_shown_in_the_barns_time(client, db, tzid, start):
    row = one(client, cal(ev("u1", "Lesson Ada Lovelace", "x", f'DTSTART;TZID="{tzid}":20990105T160000')))
    assert row["start"] == start


def test_utc_and_floating_times(client, db):
    utc = one(client, cal(ev("u1", "Lesson Ada Lovelace", "20990105T220000Z")))
    floating = one(client, cal(ev("u2", "Lesson Ada Lovelace", "x", "DTSTART:20990105T160000")))
    assert utc["start"] == floating["start"] == "2099-01-05T16:00:00-06:00"   # floating: the barn's own time


def test_an_unknown_zone_or_broken_event_is_held_not_an_error(client, db):
    got = rows(client, cal(ev("u1", "Lesson Ada Lovelace", "x", "DTSTART;TZID=Mars/Base:20990105T160000"),
                           ev("u2", "Lesson Ada Lovelace", "x", "DTSTART:not-a-time"),
                           "BEGIN:VEVENT\r\nUID:u3\r\nthis line has no colon\r\nEND:VEVENT\r\n"))
    assert [r["status"] for r in got] == ["held", "held", "held"]
    assert got[0]["reasons"] == ["Its time zone isn't one this import knows."]


def test_an_alarm_inside_an_event_isnt_read_as_the_event(client, db):
    row = one(client, cal(ev("u1", "Lesson Ada Lovelace", "20990105T160000",
                             "BEGIN:VALARM", "SUMMARY:Reminder", "TRIGGER:-PT15M", "END:VALARM")))
    assert row["title"] == "Lesson Ada Lovelace"


def test_the_event_cap_reports_what_wasnt_read(client, db, monkeypatch):
    monkeypatch.setattr(ci, "MAX_EVENTS", 2)
    got = preview(client, cal(*(ev(f"u{i}", "Lesson Ada Lovelace", "20990105T160000") for i in range(4)))).json()
    assert len(got["rows"]) == 2 and got["problems"] == ["2 more events weren't read: import at most 2 events at a time."]


# ---------------------------------------------------------------- review of C1 (each case below failed before its fix)

def test_a_lesson_stored_without_an_offset_is_the_barns_time(client, db):
    db.lessons.insert_one({"id": "l1", "barn_id": BARN, "rider_id": "r_ada", "trainer_id": "trainer_cal",
                           "start_time": "2099-01-05T16:00:00"})   # wall clock, read at the barn (Chicago)
    assert one(client, cal(ev("u1", "Lesson Ada Lovelace", "20990105T160000")))["status"] == "already_here"
    assert one(client, cal(ev("u2", "Lesson Ada Lovelace", "20990105T100000")))["status"] == "ready"


def test_a_series_counted_in_lessons_ends_on_its_last_lesson(client, db):
    # Wed 7 Jan 2099, Mondays and Wednesdays, three lessons: 7, 12 and 14 Jan.
    got = rows(client, cal(ev("u1", "Bea Smith lesson", "20990107T170000", "RRULE:FREQ=WEEKLY;BYDAY=MO,WE;COUNT=3")))
    assert {r["weekly"]["ends_on"] for r in got} == {"2099-01-14"}


def test_a_series_whose_first_lesson_isnt_on_a_rule_day_counts_it_first(client, db):
    # RFC 5545: DTSTART (Tue 6 Jan) is the first lesson, then Mondays 12 and 19 Jan.
    got = rows(client, cal(ev("u1", "Bea Smith lesson", "20990106T170000", "RRULE:FREQ=WEEKLY;BYDAY=MO;COUNT=3")))
    assert {r["weekly"]["ends_on"] for r in got} == {"2099-01-19"}


def test_many_long_counted_series_are_read_quickly(client, db):
    import time
    events = [ev(f"u{i}", "Bea Smith lesson", "20990105T170000", "RRULE:FREQ=WEEKLY;BYDAY=MO;COUNT=1000") for i in range(2000)]
    started = time.monotonic()
    got = rows(client, cal(*events))
    assert len(got) == 2000 and got[0]["weekly"]["ends_on"] == "2118-02-28"   # 5 Jan 2099 + 999 weeks
    assert time.monotonic() - started < 10


def test_a_weekly_lesson_exported_in_utc_keeps_the_barns_weekday(client, db):
    # 01:00 UTC on Tuesday 6 Jan is 19:00 on Monday 5 Jan in Chicago (the series ends before the clocks change).
    row = one(client, cal(ev("u1", "Bea Smith lesson", "20990106T010000Z",
                             "RRULE:FREQ=WEEKLY;BYDAY=TU;UNTIL=20990224T010000Z")))
    assert (row["weekly"]["weekday"], row["weekly"]["start_time"]) == (0, "19:00")


# ---------------------------------------------------------------- CodeRabbit on #1523 (each failed before its fix)

def test_an_event_never_closed_is_held_with_words(client, db):
    text = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:open1\r\nSUMMARY:Lesson Ada Lovelace\r\n"
            "DTSTART;TZID=America/Chicago:20990105T160000\r\n"
            "BEGIN:VEVENT\r\nUID:open2\r\nSUMMARY:Lesson Bea Smith\r\nDTSTART;TZID=America/Chicago:20990105T170000\r\n")
    got = rows(client, text)
    assert [(r["uid"], r["status"]) for r in got] == [("open1", "held"), ("open2", "held")]
    assert got[0]["reasons"] == ["This event isn't closed in the calendar file (it has no END:VEVENT)."]


def test_an_end_time_that_cant_be_read_holds_the_event(client, db):
    row = one(client, cal(ev("u1", "Lesson Ada Lovelace", "20990105T160000", "DTEND;TZID=Mars/Base:20990105T164500")))
    assert (row["status"], row["reasons"]) == ("held", ["Its end time can't be read."])


def test_until_bounds_each_lessons_start(client, db):
    # Mondays at 17:00 Chicago; UNTIL is 06:00 Chicago on Monday 12 Jan, before that day's lesson: last lesson 5 Jan.
    row = one(client, cal(ev("u1", "Bea Smith lesson", "20990105T170000", "RRULE:FREQ=WEEKLY;UNTIL=20990112T120000Z")))
    assert row["weekly"]["ends_on"] == "2099-01-11"


def test_a_horse_the_owner_removed_this_trainer_from_never_matches(client, db):
    from core import horse_ledger_grants as hlg
    db.horses.update_one({"id": "h_apple"}, {"$set": {"owner_id": "someone", hlg.REMOVED_FIELD: ["trainer_cal"]}})
    row = one(client, cal(ev("p1", "Schooling Apple", past_stamp(3))))
    assert row["horse_id"] is None and row["horses"] == []


def test_a_lesson_recorded_by_trainer_user_id_is_already_here(client, db):
    db.lessons.insert_one({"id": "l1", "barn_id": BARN, "rider_id": "r_ada", "trainer_user_id": "trainer_cal",
                           "start_time": "2099-01-05T22:00:00+00:00"})
    assert one(client, cal(ev("u1", "Lesson Ada Lovelace", "20990105T160000")))["status"] == "already_here"


def test_a_hold_ending_before_the_series_starts_isnt_already_here(client, db):
    db.lesson_openings.insert_one({"id": "lop1", "barn_id": BARN, "trainer_user_id": "trainer_cal", "status": "active",
                                   "weekday": 0, "start": "17:00"})
    db.lesson_standing_commitments.insert_one({"id": "lsc1", "barn_id": BARN, "opening_id": "lop1", "rider_id": "r_bea",
                                               "status": "active", "starts_on": "2098-01-05", "ends_on": "2098-12-31"})
    assert one(client, cal(ev("u1", "Bea Smith lesson", "20990105T170000", "RRULE:FREQ=WEEKLY")))["status"] == "ready"


@pytest.mark.parametrize("length,minutes", [("PT3600S", 60), ("PT1H0M0S", 60), ("PT45M", 45), ("P1W", 480)])
def test_every_rfc_length_is_read(client, db, length, minutes):
    row = one(client, cal(ev("u1", "Lesson Ada Lovelace", "20990105T160000", f"DURATION:{length}")))
    assert (row["status"], row["duration_min"]) == ("ready", minutes)


def test_an_end_at_or_before_the_start_holds_the_event(client, db):
    row = one(client, cal(ev("u1", "Lesson Ada Lovelace", "20990105T160000", end="20990105T150000")))
    assert (row["status"], row["reasons"]) == ("held", ["It ends before it starts."])


def test_a_utc_series_ending_before_the_clocks_change_is_ready(client, db):
    # 17:00 UTC Mondays is 11:00 in Chicago until Chicago's clocks go forward (Sunday 8 Mar 2099); the last lesson is
    # Monday 2 Mar, so the series never moves.
    row = one(client, cal(ev("u1", "Bea Smith lesson", "20990209T170000Z", "RRULE:FREQ=WEEKLY;UNTIL=20990302T170000Z")))
    assert (row["status"], row["weekly"]["start_time"], row["weekly"]["ends_on"]) == ("ready", "11:00", "2099-03-02")


def test_a_lesson_a_substitute_took_over_is_theirs(client, db):
    db.lessons.insert_one({"id": "l1", "barn_id": BARN, "rider_id": "r_ada", "substitute_rider_id": "r_bea",
                           "trainer_id": "trainer_cal", "start_time": "2099-01-05T22:00:00+00:00"})
    assert one(client, cal(ev("u1", "Lesson Bea Smith", "20990105T160000")))["status"] == "already_here"
    assert one(client, cal(ev("u2", "Lesson Ada Lovelace", "20990105T160000")))["status"] == "ready"


def test_a_lesson_this_trainer_took_over_as_substitute_is_theirs(client, db):
    db.lessons.insert_one({"id": "l1", "barn_id": BARN, "rider_id": "r_ada", "trainer_id": "trainer_two",
                           "substitute_trainer_id": "trainer_cal", "start_time": "2099-01-05T22:00:00+00:00"})
    assert one(client, cal(ev("u1", "Lesson Ada Lovelace", "20990105T160000")))["status"] == "already_here"
    other = one(client, cal(ev("u1", "Lesson Ada Lovelace", "20990105T160000")), user="manager_cal",
                trainer_user_id="trainer_two")
    assert other["status"] == "ready"   # handed to a substitute: no longer trainer_two's at that time


def test_extra_dates_added_to_an_event_are_held(client, db):
    row = one(client, cal(ev("u1", "Lesson Ada Lovelace", "20990105T160000", "RDATE;TZID=America/Chicago:20990112T160000")))
    assert row["status"] == "held" and "RDATE" in row["reasons"][0]


def test_a_hold_covering_part_of_the_series_is_held_not_already_here(client, db):
    db.lesson_openings.insert_one({"id": "lop1", "barn_id": BARN, "trainer_user_id": "trainer_cal", "status": "active",
                                   "weekday": 0, "start": "17:00"})
    db.lesson_standing_commitments.insert_one({"id": "lsc1", "barn_id": BARN, "opening_id": "lop1", "rider_id": "r_bea",
                                               "status": "active", "starts_on": "2099-01-05", "ends_on": "2099-01-11"})
    row = one(client, cal(ev("u1", "Bea Smith lesson", "20990105T170000", "RRULE:FREQ=WEEKLY;UNTIL=20990223T230000Z")))
    assert row["status"] == "held" and "only part of the series" in row["reasons"][0]


def test_every_skipped_week_is_listed_and_an_unreadable_one_is_flagged(client, db):
    row = one(client, cal(ev("u1", "Bea Smith lesson", "20990105T170000", "RRULE:FREQ=WEEKLY",
                             "EXDATE;TZID=America/Chicago:20990112T170000,20990119T170000,20990126T170000,20990202T170000",
                             "EXDATE:not-a-date")))
    assert row["skipped_weeks"] == ["2099-01-12", "2099-01-19", "2099-01-26", "2099-02-02"]
    assert "2099-02-02" in row["reasons"][0] and row["reasons"][1].startswith("The calendar skips weeks of this series that")


def test_a_manager_removed_from_a_horse_doesnt_see_it_through_another_trainer(client, db):
    from core import horse_ledger_grants as hlg
    db.horses.update_one({"id": "h_apple"}, {"$set": {"owner_id": "someone", hlg.REMOVED_FIELD: ["manager_cal"]}})
    row = one(client, cal(ev("p1", "Schooling Apple", past_stamp(3))), user="manager_cal", trainer_user_id="trainer_two")
    assert row["horse_id"] is None and row["horses"] == []


def test_until_on_the_clocks_back_night_keeps_the_repeated_hours_lesson(client, db):
    # 01:45 Chicago on Sunday 1 Nov 2099 comes round twice; RFC 5545 takes the first (CDT, 06:45Z), before UNTIL 07:30Z.
    row = one(client, cal(ev("u1", "Bea Smith lesson", "20991025T014500", "RRULE:FREQ=WEEKLY;UNTIL=20991101T073000Z")))
    assert row["weekly"]["ends_on"] == "2099-11-01"


def test_a_long_running_series_is_checked_on_the_weeks_still_to_come(client, db):
    # Begun in 2005, when Mexico City and Chicago changed clocks together; Mexico City stopped in 2022, so its 17:00 is
    # now 18:00 in Chicago from March to November. A check on DTSTART's first year would pass it.
    row = one(client, cal(ev("u1", "Bea Smith lesson", "x", "DTSTART;TZID=America/Mexico_City:20050105T170000",
                             "RRULE:FREQ=WEEKLY")))
    assert row["status"] == "held" and "moves when the clocks change" in row["reasons"][0]


def test_a_multi_day_series_with_one_day_moved_by_the_clocks_is_held(client, db):
    # Mondays and Sundays at 17:00 UTC: Monday 2 Mar is 11:00 in Chicago, Sunday 8 Mar (clocks forward) is 12:00.
    row = rows(client, cal(ev("u1", "Bea Smith lesson", "20990302T170000Z",
                              "RRULE:FREQ=WEEKLY;BYDAY=MO,SU;UNTIL=20990308T170000Z")))[0]
    assert row["status"] == "held" and "moves when the clocks change" in row["reasons"][0]


@pytest.mark.parametrize("length", ["P", "-P", "PT", "P1DT", "PT1X", "-PT15M", "PT0M", ""])
def test_a_length_naming_nothing_is_held(client, db, length):
    row = one(client, cal(ev("u1", "Lesson Ada Lovelace", "20990105T160000", f"DURATION:{length}")))
    assert (row["status"], row["reasons"]) == ("held", ["Its length can't be read."])


def test_an_event_that_isnt_ours_is_skipped_whatever_its_length(client, db):
    row = one(client, cal(ev("u1", "Dentist", "20990105T160000", "DURATION:nonsense")))
    assert (row["kind"], row["status"]) == ("skipped", "skipped")


def test_a_series_whose_barn_time_moves_for_one_autumn_week_is_held(client, db):
    # London's clocks go back the last Sunday of October; Chicago's a week later. That one week, 17:00 London is an
    # hour earlier at the barn. A four-weekly sample could step over it.
    row = one(client, cal(ev("u1", "Bea Smith lesson", "x", "DTSTART;TZID=Europe/London:20990105T170000",
                             "RRULE:FREQ=WEEKLY")))
    assert row["status"] == "held"


def test_a_series_set_in_utc_that_moves_with_the_clocks_is_held(client, db):
    row = one(client, cal(ev("u1", "Bea Smith lesson", "20990106T010000Z", "RRULE:FREQ=WEEKLY;BYDAY=TU")))
    assert row["status"] == "held" and "moves when the clocks change" in row["reasons"][0]


def test_weeks_the_calendar_skips_are_named(client, db):
    row = one(client, cal(ev("u1", "Bea Smith lesson", "20990105T170000", "RRULE:FREQ=WEEKLY",
                             "EXDATE;TZID=America/Chicago:20990119T170000,20990202T170000")))
    assert row["status"] == "ready"
    assert row["reasons"] == ["The calendar skips 2 weeks of this series (2099-01-19, 2099-02-02). A standing weekly "
                              "lesson holds every week, so cancel those weeks after importing."]


@pytest.mark.parametrize("rule", ["FREQ=WEEKLY;BYMONTH=6,7,8", "FREQ=WEEKLY;BYWEEKNO=1", "FREQ=WEEKLY;BYMONTHDAY=1"])
def test_a_weekly_rule_for_only_some_months_or_weeks_is_held(client, db, rule):
    row = one(client, cal(ev("u1", "Lesson Bea Smith", "20990105T170000", f"RRULE:{rule}")))
    assert row["status"] == "held" and "only in some months" in row["reasons"][0]


@pytest.mark.parametrize("extra,reason", [
    ("DTSTART;TZID=America:20990105T160000", "Its time zone isn't one this import knows."),   # a tzdata folder
    ("DTSTART:00010101T010000Z", "Part of this event can't be read."),                         # the calendar's edge
    ("RRULE:FREQ=WEEKLY;COUNT=99999999", "Its number of lessons can't be read."),
])
def test_hostile_values_hold_their_event_never_the_preview(client, db, extra, reason):
    lines = [extra] if extra.startswith("DTSTART") else ["DTSTART;TZID=America/Chicago:20990105T160000", extra]
    row = one(client, cal(ev("u1", "Lesson Bea Smith", "x", *lines)))
    assert (row["status"], row["reasons"]) == ("held", [reason])


def test_a_flood_of_folded_lines_is_read_quickly_and_held(client, db):
    import time
    folded = "SUMMARY:Lesson" + "\r\n a" * 200_000
    text = cal("BEGIN:VEVENT\r\nUID:u1\r\n" + folded + "\r\nDTSTART:20990105T160000Z\r\nEND:VEVENT\r\n")
    started = time.monotonic()
    row = one(client, text)
    assert row["status"] == "held" and time.monotonic() - started < 10


def test_archived_or_merged_horses_never_match(client, db):
    db.horses.insert_many([{"id": "h_old", "barn_id": BARN, "name": "Clover", "archived_at": "2026-01-01"},
                           {"id": "h_dup", "barn_id": BARN, "name": "Apple", "lifecycle_state": "merged"}])
    assert one(client, cal(ev("p1", "Schooling Clover", past_stamp(3))))["horse_id"] is None
    assert one(client, cal(ev("p2", "Schooling Apple", past_stamp(3))))["horse_id"] == "h_apple"   # not "pick the horse"


def test_management_cant_name_another_barns_trainer(client, db):
    db.users.insert_one({"id": "trainer_far", "email": "far@example.test", "full_name": "Far", "role": "trainer",
                         "barn_id": "barn_far", "email_verified": True, "account_status": "active", "role_status": "active"})
    assert preview(client, cal(), user="manager_cal", trainer_user_id="trainer_far").status_code == 422


def test_a_hold_that_has_ended_isnt_already_here(client, db):
    db.lesson_openings.insert_one({"id": "lop1", "barn_id": BARN, "trainer_user_id": "trainer_cal", "status": "active",
                                   "weekday": 0, "start": "17:00"})
    db.lesson_standing_commitments.insert_one({"id": "lsc1", "barn_id": BARN, "opening_id": "lop1", "rider_id": "r_bea",
                                               "status": "active", "ends_on": "2020-01-06"})
    assert one(client, cal(ev("u1", "Bea Smith lesson", "20990105T170000", "RRULE:FREQ=WEEKLY")))["status"] == "ready"

"""FF-01-R003 (R003-3): the staff lessons list for one barn-local day.

The lead (23 Nov 2026): "an optional `day` param on staff GET /lessons, the barn's local day. Use a coarse start_time
window, then an exact local-day check". Without it the list is the newest 500 by start_time, so a barn with more than
500 future lessons booked would lose today's. A lesson's naive start is the barn's local time and a date alone is that
date (core.own_lessons.with_offset). Fixed dates only: no clock in ids, no time-of-day skips.
"""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "ff01r003d_barn"
DAY = "2026-11-23"        # America/Denver is UTC-7 in November


def _person(db, uid="mgr", role="barn_manager"):
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                         "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult"})
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


@pytest.fixture
def seeded(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Ff Day Barn", "status": "active", "timezone": "America/Denver"})
    db.horses.insert_one({"id": "h_fenced", "barn_id": BARN, "name": "Fenced", "removed_custodian_user_ids": ["removed"]})
    db.lessons.insert_many([
        {"id": "late_on_day", "barn_id": BARN, "start_time": "2026-11-23T23:30:00-07:00"},       # 23:30 local
        {"id": "early_next_day", "barn_id": BARN, "start_time": "2026-11-24T00:30:00-07:00"},    # 00:30 the next day
        {"id": "utc_next_date", "barn_id": BARN, "start_time": "2026-11-24T06:30:00Z"},          # 23:30 local on the 23rd
        {"id": "utc_same_date", "barn_id": BARN, "start_time": "2026-11-23T06:30:00Z"},          # 23:30 local on the 22nd
        {"id": "naive_local", "barn_id": BARN, "start_time": "2026-11-23T10:00:00"},             # barn time
        # A naive start is the barn's own: 05:00 on the 23rd in Denver (22:00 the 22nd were it UTC), and 02:00 on the
        # 24th in Denver (19:00 the 23rd were it UTC).
        {"id": "naive_early", "barn_id": BARN, "start_time": "2026-11-23T05:00:00"},
        {"id": "naive_next", "barn_id": BARN, "start_time": "2026-11-24T02:00:00"},
        {"id": "garbage", "barn_id": BARN, "start_time": "2026-11-23Tgarbage"},
        {"id": "trainer_on_day", "barn_id": BARN, "start_time": "2026-11-23T18:00:00Z", "trainer_id": "tr1"},
        {"id": "date_only", "barn_id": BARN, "start_time": "2026-11-23"},
        {"id": "date_before", "barn_id": BARN, "start_time": "2026-11-22"},
        {"id": "far_away", "barn_id": BARN, "start_time": "2026-12-01T17:00:00Z"},
        {"id": "fenced_on_day", "barn_id": BARN, "horse_id": "h_fenced", "start_time": "2026-11-23T17:00:00Z"},
        {"id": "no_start", "barn_id": BARN}])
    return db


def _ids(client, headers, **params):
    response = client.get("/api/lessons", headers=headers, params=params)
    assert response.status_code == 200, response.text[:300]
    return sorted(row["id"] for row in response.json())


def test_the_day_is_the_barns_local_day_across_two_utc_dates(client, seeded):
    assert _ids(client, _person(seeded), day=DAY) == [
        "date_only", "fenced_on_day", "late_on_day", "naive_early", "naive_local", "trainer_on_day", "utc_next_date"]


def test_without_a_day_the_list_is_as_before(client, seeded):
    response = client.get("/api/lessons", headers=_person(seeded))
    assert response.status_code == 200 and len(response.json()) == 14
    assert not any("start_at" in row for row in response.json())   # start_at is only for a day read


def test_each_lesson_of_the_day_carries_its_start_as_the_barn_reads_it(client, seeded):
    """start_at: a naive start with the barn's offset (core.own_lessons.with_offset), an aware one as stored, a date
    alone as that date, so a screen never reads a naive time in its own zone."""
    response = client.get("/api/lessons", headers=_person(seeded), params={"day": DAY})
    by_id = {row["id"]: row for row in response.json()}
    assert by_id["naive_local"]["start_at"] == "2026-11-23T10:00:00-07:00"
    assert by_id["utc_next_date"]["start_at"] == "2026-11-24T06:30:00+00:00"   # an aware start is written by isoformat()
    assert by_id["date_only"]["start_at"] == "2026-11-23"


def test_a_trainer_reads_only_their_own_lessons_of_the_day(client, seeded):
    assert _ids(client, _person(seeded, "tr1", "trainer"), day=DAY) == ["trainer_on_day"]


def test_east_of_utc_the_day_begins_on_the_utc_date_before(client, isolated_app_database):
    """The window's lower bound: 23:30Z on the 22nd is 00:30 on the 23rd in Berlin."""
    db = isolated_app_database
    db.barns.insert_one({"id": "ff01r003d_berlin", "name": "Ff Berlin", "status": "active", "timezone": "Europe/Berlin"})
    db.lessons.insert_many([
        {"id": "berlin_first", "barn_id": "ff01r003d_berlin", "start_time": "2026-11-22T23:30:00Z"},
        {"id": "berlin_eve", "barn_id": "ff01r003d_berlin", "start_time": "2026-11-22T22:30:00Z"},   # 23:30 the 22nd
        # A naive 23:30 is Berlin's own 23:30 on the 23rd. Read in UTC or any American zone instead, it would land on the
        # 24th in Berlin, so this row holds the naive-as-barn-time rule on any machine.
        {"id": "berlin_naive_late", "barn_id": "ff01r003d_berlin", "start_time": "2026-11-23T23:30:00"}])
    db.users.insert_one({"id": "berlin_mgr", "email": "berlin_mgr@example.test", "full_name": "B", "role": "barn_manager",
                         "barn_id": "ff01r003d_berlin", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    headers = {"Authorization": f"Bearer {create_token('berlin_mgr', 'barn_manager', 'ff01r003d_berlin')}"}
    assert _ids(client, headers, day=DAY) == ["berlin_first", "berlin_naive_late"]


def test_the_day_is_found_however_many_later_lessons_are_booked(client, seeded):
    """The window's reason: without it the list is the newest 500 by start_time, so later bookings hide today's."""
    seeded.lessons.insert_many([{"id": f"later{n:03d}", "barn_id": BARN, "start_time": "2026-11-25T12:00:00Z"}
                                for n in range(500)])
    assert "late_on_day" in _ids(client, _person(seeded), day=DAY)


def test_a_start_stored_with_spaces_is_still_read_as_barn_time(client, seeded):
    # A trailing space (LessonIn.start_time is a plain str): the window admits it, and start_at must still be barn time.
    seeded.lessons.insert_one({"id": "padded", "barn_id": BARN, "start_time": "2026-11-23T10:00:00 "})
    response = client.get("/api/lessons", headers=_person(seeded), params={"day": DAY})
    by_id = {row["id"]: row for row in response.json()}
    assert by_id["padded"]["start_at"] == "2026-11-23T10:00:00-07:00"


def test_the_fence_still_applies_within_the_day(client, seeded):
    assert "fenced_on_day" not in _ids(client, _person(seeded, "removed"), day=DAY)


def test_a_start_in_isos_basic_form_is_on_its_day_and_read_with_dashes(client, seeded):
    """CodeRabbit (#1691): LessonIn.start_time takes what datetime.fromisoformat takes, ISO's basic form too, whose date
    has no dashes and so sorts outside a window of dashed dates. Such a start is still on its day, and start_at writes it
    out with dashes, so a screen can read it."""
    from routes.operations import _lesson_start
    assert _lesson_start("20261123T10:00:00") == "20261123T10:00:00"   # the API takes it as sent
    seeded.lessons.insert_many([
        {"id": "basic_naive", "barn_id": BARN, "start_time": "20261123T10:00:00"},       # barn time
        {"id": "basic_utc", "barn_id": BARN, "start_time": "20261124T06:30:00Z"},        # 23:30 on the 23rd in Denver
        {"id": "basic_date", "barn_id": BARN, "start_time": "20261123"},                 # a date alone, as date_only
        {"id": "basic_next", "barn_id": BARN, "start_time": "20261124T10:00:00"}])       # the 24th at the barn
    response = client.get("/api/lessons", headers=_person(seeded), params={"day": DAY})
    by_id = {row["id"]: row for row in response.json()}
    assert {"basic_naive", "basic_utc", "basic_date"} <= set(by_id) and "basic_next" not in by_id
    assert by_id["basic_naive"]["start_at"] == "2026-11-23T10:00:00-07:00"
    assert by_id["basic_utc"]["start_at"] == "2026-11-24T06:30:00+00:00"
    assert by_id["basic_date"]["start_at"] == "2026-11-23"


def test_the_next_days_lessons_never_crowd_out_the_day(client, seeded):
    """CodeRabbit (#1691): the window holds the day after too, which sorts first. The day is chosen before the list's 500,
    so 500 lessons tomorrow (05:00 on the 24th in Denver, inside the window) never hide today's."""
    seeded.lessons.insert_many([{"id": f"tomorrow{n:03d}", "barn_id": BARN, "start_time": "2026-11-24T12:00:00Z"}
                                for n in range(500)])
    assert "late_on_day" in _ids(client, _person(seeded), day=DAY)


def test_a_lesson_with_no_start_is_never_read_for_a_day(client, seeded, monkeypatch):
    """The lead (23 Nov 2026), on 624e0686: the basic-form branch reads only starts that are text, so a row with a null
    or missing start (no_start) is not read on every day request only to be dropped, and the day stays right."""
    import routes.operations as operations
    seeded.lessons.insert_one({"id": "null_start", "barn_id": BARN, "start_time": None})
    read, real = [], operations._on_local_day
    monkeypatch.setattr(operations, "_on_local_day", lambda value, *rest: read.append(value) or real(value, *rest))
    assert _ids(client, _person(seeded), day=DAY) == [
        "date_only", "fenced_on_day", "late_on_day", "naive_early", "naive_local", "trainer_on_day", "utc_next_date"]
    assert read and all(isinstance(value, str) for value in read), read


def test_a_day_read_stops_at_the_days_500th_lesson(client, seeded, monkeypatch):
    """CodeRabbit (#1691): the window is read newest first and the read stops at the day's 500th lesson, so a day read
    never loads the whole window, or every basic-form start in the barn's history, to choose the day."""
    import routes.operations as operations
    seeded.lessons.insert_many([{"id": f"crowd{n:04d}", "barn_id": BARN, "start_time": "2026-11-23T12:00:00"}
                                for n in range(1000)])
    read, real = [], operations._on_local_day
    monkeypatch.setattr(operations, "_on_local_day", lambda value, *rest: read.append(value) or real(value, *rest))
    assert len(_ids(client, _person(seeded), day=DAY)) == 500
    assert len(read) < 520, len(read)   # the day's 500, and only the few rows that sort above them


def test_a_day_lists_at_most_the_lists_500(client, seeded):
    seeded.lessons.insert_many([{"id": f"busy{n:03d}", "barn_id": BARN, "start_time": "2026-11-23T12:00:00"}
                                for n in range(500)])
    assert len(_ids(client, _person(seeded), day=DAY)) == 500


def _barn(db, barn, zone, rows):
    db.barns.insert_one({"id": barn, "name": barn, "status": "active", "timezone": zone})
    db.lessons.insert_many([{**row, "barn_id": barn} for row in rows])
    db.users.insert_one({"id": f"{barn}_mgr", "email": f"{barn}@example.test", "full_name": "M", "role": "barn_manager",
                         "barn_id": barn, "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult"})
    return {"Authorization": f"Bearer {create_token(f'{barn}_mgr', 'barn_manager', barn)}"}


def test_a_start_written_two_days_from_the_barns_date_is_still_on_its_day(client, isolated_app_database):
    """The independent review at fbfa76ea, and the lead (23 Nov 2026): offsets run from -12:00 to +14:00, so an aware
    start's written date can be two days from the barn's. The window is [day-2, day+3) for a dashed date and for ISO's
    basic form alike; a start written one day beyond either end is absent (and is not on the day)."""
    db = isolated_app_database
    west = _barn(db, "ff01r003d_west", "Etc/GMT+12", [   # UTC-12
        {"id": "plus14_on_day", "start_time": "2026-11-25T01:00:00+14:00"},       # 11:00Z on the 24th: 23:00 the 23rd
        {"id": "plus14_basic_on_day", "start_time": "20261125T01:00:00+14:00"},
        {"id": "plus14_beyond", "start_time": "2026-11-26T01:00:00+14:00"},       # written day+3: 23:00 the 24th
        {"id": "plus14_basic_beyond", "start_time": "20261126T01:00:00+14:00"}])
    east = _barn(db, "ff01r003d_east", "Pacific/Kiritimati", [   # UTC+14
        {"id": "minus12_on_day", "start_time": "2026-11-21T22:30:00-12:00"},      # 10:30Z on the 22nd: 00:30 the 23rd
        {"id": "minus12_basic_on_day", "start_time": "20261121T22:30:00-12:00"},
        {"id": "minus12_beyond", "start_time": "2026-11-20T22:30:00-12:00"},      # written day-3: 00:30 the 22nd
        {"id": "minus12_basic_beyond", "start_time": "20261120T22:30:00-12:00"}])
    assert _ids(client, west, day=DAY) == ["plus14_basic_on_day", "plus14_on_day"]
    assert _ids(client, east, day=DAY) == ["minus12_basic_on_day", "minus12_on_day"]


def test_basic_form_starts_on_other_days_are_never_read(client, seeded, monkeypatch):
    """The review at fbfa76ea: the basic-form branch has its own compact-date bounds, so a day read never reads the
    barn's basic-form history (which sorts above every dashed date of the same year and later)."""
    import routes.operations as operations
    others = ["20261126T10:00:00", "20261120T10:00:00", "20270301T10:00:00", "20991231T10:00:00", "20240101T10:00:00"]
    seeded.lessons.insert_many([{"id": f"basic_other{n}", "barn_id": BARN, "start_time": start}
                                for n, start in enumerate(others)])
    read, real = [], operations._on_local_day
    monkeypatch.setattr(operations, "_on_local_day", lambda value, *rest: read.append(value) or real(value, *rest))
    _ids(client, _person(seeded), day=DAY)
    assert read and not set(others) & set(read), read


def test_an_aware_start_written_with_a_space_reaches_the_screen_in_the_form_it_reads(client, seeded):
    """The review at fbfa76ea: LessonIn takes a space for the T; Safari's Date.parse does not, so start_at is written
    out by isoformat()."""
    from routes.operations import _lesson_start
    assert _lesson_start("2026-11-23 17:00:00+00:00") == "2026-11-23 17:00:00+00:00"   # the API takes it as sent
    seeded.lessons.insert_one({"id": "spaced", "barn_id": BARN, "start_time": "2026-11-23 17:00:00+00:00"})
    response = client.get("/api/lessons", headers=_person(seeded), params={"day": DAY})
    assert {row["id"]: row for row in response.json()}["spaced"]["start_at"] == "2026-11-23T17:00:00+00:00"


@pytest.mark.parametrize("bad", ["23-11-2026", "2026-13-01", "today", "", "0001-01-01", "9999-12-31",
                                 "20261123", "2026-W47-1", "2026-11-23T00:00"])
def test_a_day_that_is_not_a_date_is_refused(client, seeded, bad):
    try:
        response = client.get("/api/lessons", headers=_person(seeded), params={"day": bad})
    except Exception as error:   # the test client raises a server error; it is this test's failure, said as one
        raise AssertionError(f"{bad!r} raised {error!r} instead of a 422") from error
    assert response.status_code == 422, (bad, response.status_code)


def _family(db):
    """A horse owner whose account holds one adult rider's record, with that rider on every lesson seeded."""
    headers = _person(db, "family", "horse_owner")
    db.riders.insert_one({"id": "r_own", "barn_id": BARN, "full_name": "Own Rider", "account_user_id": "family",
                          "minor_status": "adult", "birthdate": "1990-04-01"})
    db.lessons.update_many({"barn_id": BARN}, {"$set": {"rider_id": "r_own"}})
    return headers


def test_a_family_reads_its_riders_lessons_of_the_day(client, seeded):
    """A family's day is the barn's local day too, each start judged by _on_local_day as the staff list's are; another
    rider's lesson that day is still never listed, and each row is the family's own projection."""
    headers = _family(seeded)
    seeded.lessons.insert_one({"id": "not_ours", "barn_id": BARN, "rider_id": "r_else", "start_time": "2026-11-23T10:00:00"})
    assert _ids(client, headers, day=DAY) == [
        "date_only", "fenced_on_day", "late_on_day", "naive_early", "naive_local", "trainer_on_day", "utc_next_date"]
    whole = {row["id"]: row for row in client.get("/api/lessons", headers=headers).json()}
    day = client.get("/api/lessons", headers=headers, params={"day": DAY})
    assert day.json() == [row for row in whole.values() if row["id"] in {r["id"] for r in day.json()}]
    assert day.headers["Cache-Control"] == "no-store"


def test_a_familys_day_reads_basic_form_and_padded_starts_too(client, seeded):
    seeded.lessons.insert_many([
        {"id": "basic_naive", "barn_id": BARN, "start_time": "20261123T10:00:00"},
        {"id": "basic_utc", "barn_id": BARN, "start_time": "20261124T06:30:00Z"},        # 23:30 on the 23rd in Denver
        {"id": "basic_next", "barn_id": BARN, "start_time": "20261124T10:00:00"},        # the 24th at the barn
        {"id": "padded", "barn_id": BARN, "start_time": "2026-11-23T10:00:00 "},
        {"id": "null_start", "barn_id": BARN, "start_time": None}])
    listed = _ids(client, _family(seeded), day=DAY)
    assert {"basic_naive", "basic_utc", "padded"} <= set(listed) and not {"basic_next", "null_start", "no_start"} & set(listed)
    assert listed == _ids(client, _person(seeded), day=DAY)   # the staff list's day, for the same lessons


def test_without_a_day_a_family_reads_every_lesson_as_before(client, seeded):
    assert len(_ids(client, _family(seeded))) == 14


@pytest.mark.parametrize("bad", ["today", "", "2026-13-01", "20261123"])
def test_a_family_is_refused_a_day_that_is_not_a_date(client, seeded, bad):
    assert client.get("/api/lessons", headers=_family(seeded), params={"day": bad}).status_code == 422

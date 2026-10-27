"""FF-22-R003 (FACILITY_FEATURES=payroll_rules), founder decision 27 Oct: each
barn sets paid or unpaid breaks, rounding (none, 5 or 15 minutes) and a weekly
overtime threshold; EquineSync computes regular and overtime hours. Real app
and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_pay"
ROOT = "/api/payroll-rules"
USERS = {"mgr_p": "barn_manager", "owner_p": "barn_owner", "groom_p": "groom", "trainer_p": "trainer"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Pay Barn", "status": "active", "timezone": "UTC"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "payroll_rules")


def shift(db, n, clock_in, clock_out, break_minutes=0, staff="groom_p"):
    db.time_clock_entries.insert_one({"id": f"pt{n}", "barn_id": BARN, "data": {
        "clock_in": clock_in, "clock_out": clock_out, "break_minutes": break_minutes,
        "staff_user_id": staff, "staff_name": staff}})


def set_rules(client, user="mgr_p", version=0, **body):
    return client.put(ROOT, headers=h(user), json={"version": version, **body})


def total(client, start="2026-10-05", end="2026-10-11", user="mgr_p", **extra):
    return client.post(f"{ROOT}/summary", headers=h(user), json={"start_date": start, "end_date": end, **extra})


def test_switch_off_hides_pay_rules(client, db):
    assert client.get(f"{ROOT}/capabilities", headers=h("mgr_p")).json()["enabled"] is False
    assert client.get(ROOT, headers=h("mgr_p")).status_code == 404
    assert total(client).status_code == 404


def test_only_management_sets_the_rules(client, db, on):
    assert client.get(f"{ROOT}/capabilities", headers=h("mgr_p")).json()["can_set"] is True
    assert set_rules(client, user="groom_p", breaks="paid").status_code == 403
    assert set_rules(client, rounding_minutes=10).status_code == 422
    assert set_rules(client, overtime_weekly_hours=0).status_code == 422
    made = set_rules(client, breaks="paid", rounding_minutes=15, overtime_weekly_hours=40, workweek_starts="sunday")
    assert made.status_code == 200, made.text
    assert made.json()["version"] == 1
    assert set_rules(client, version=0, breaks="unpaid").status_code == 409  # stale
    assert set_rules(client, user="owner_p", version=1, overtime_weekly_hours=None).json()["overtime_weekly_hours"] is None
    assert total(client, user="groom_p").status_code == 403  # the payroll export's audience only


def test_defaults_subtract_unpaid_breaks_with_no_rounding_or_overtime(client, db, on):
    shift(db, 1, "2026-10-06T08:07:00+00:00", "2026-10-06T16:08:00+00:00", break_minutes=30)
    shift(db, 2, "2026-10-07T08:00:00+00:00", "")  # open: counted, never zero hours
    shift(db, 3, "2026-10-08T09:00:00+00:00", "2026-10-08T08:00:00+00:00")  # unreadable: counted
    week = total(client).json()["weeks"]
    assert week == [{"staff_user_id": "groom_p", "staff_name": "groom_p", "week_start": "2026-10-05", "entries": 1,
                     "entries_open": 1, "entries_needing_review": 1, "total_hours": 7.52, "regular_hours": 7.52,
                     "overtime_hours": 0.0}]


def test_rounding_paid_breaks_and_weekly_overtime(client, db, on):
    set_rules(client, breaks="paid", rounding_minutes=15, overtime_weekly_hours=40)
    # 08:07 rounds to 08:00 and 16:08 to 16:15: 8.25 h each, break paid; five days = 41.25 h.
    for n, day in enumerate(("05", "06", "07", "08", "09")):
        shift(db, n, f"2026-10-{day}T08:07:00+00:00", f"2026-10-{day}T16:08:00+00:00", break_minutes=30)
    shift(db, 9, "2026-10-12T08:00:00+00:00", "2026-10-12T10:00:00+00:00")  # next week
    body = total(client, start="2026-10-07", end="2026-10-07").json()  # mid-week asks widen to whole weeks
    assert body["weeks_cover"] == {"start_date": "2026-10-05", "end_date": "2026-10-11"}
    assert [(w["total_hours"], w["regular_hours"], w["overtime_hours"]) for w in body["weeks"]] == [(41.25, 40.0, 1.25)]
    assert body["basis"] == "computed_under_barn_rules"
    # The time entries themselves are untouched.
    assert db.time_clock_entries.find_one({"id": "pt0"})["data"]["clock_in"] == "2026-10-05T08:07:00+00:00"


def test_weeks_follow_the_barn_clock_and_start_day(client, db, on):
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": "America/Los_Angeles"}})
    set_rules(client, workweek_starts="sunday", overtime_weekly_hours=8)
    # Sunday 11 Oct 03:00 UTC is still Saturday 10 Oct in Los Angeles: the week starting Sunday 4 Oct.
    shift(db, 1, "2026-10-11T03:00:00+00:00", "2026-10-11T13:00:00+00:00")
    weeks = total(client, start="2026-10-04", end="2026-10-17").json()["weeks"]
    assert [(w["week_start"], w["regular_hours"], w["overtime_hours"]) for w in weeks] == [("2026-10-04", 8.0, 2.0)]


@pytest.mark.parametrize("clock_in, clock_out, rounding, minutes", [
    ("2026-11-01T00:00:00-04:00", "2026-11-01T08:00:00-05:00", 0, 540),   # autumn: 9 h worked across the change
    ("2026-03-08T00:00:00-05:00", "2026-03-08T08:00:00-04:00", 0, 420),   # spring: 7 h worked
    ("2026-11-01T05:58:00+00:00", "2026-11-01T07:30:00+00:00", 15, 90),   # the repeated hour, rounded
    ("2026-10-06T08:07:00+05:45", "2026-10-06T16:08:00+05:45", 15, 495),  # a 45-minute time zone
])
def test_hours_are_elapsed_time_across_clock_changes(clock_in, clock_out, rounding, minutes):
    from core import payroll_rules as pr
    assert pr.entry_minutes({"clock_in": clock_in, "clock_out": clock_out},
                            {"breaks": "unpaid", "rounding_minutes": rounding}) == ("complete", minutes)


def test_an_unreadable_clock_in_is_counted_not_dropped(client, db, on):
    shift(db, 1, "not a time", "2026-10-06T16:00:00+00:00")
    shift(db, 2, "2026-10-06T08:00:00+00:00", "2026-10-06T16:00:00+00:00")
    body = total(client).json()
    assert body["entries_unreadable_clock_in"] == 1 and body["weeks"][0]["total_hours"] == 8.0


def test_a_new_york_barn_counts_hours_worked_across_daylight_saving(client, db, on):
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": "America/New_York"}})
    set_rules(client, rounding_minutes=15)
    shift(db, 1, "2026-11-01T00:00:00-04:00", "2026-11-01T08:00:00-05:00")  # clocks fall back: 9 h worked
    shift(db, 2, "2026-03-08T00:00:00-05:00", "2026-03-08T08:00:00-04:00")  # clocks spring forward: 7 h worked
    autumn = total(client, start="2026-11-01", end="2026-11-01").json()["weeks"]
    spring = total(client, start="2026-03-08", end="2026-03-08").json()["weeks"]
    assert [w["total_hours"] for w in autumn] == [9.0] and [w["total_hours"] for w in spring] == [7.0]

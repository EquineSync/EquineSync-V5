"""FF-22-R003 (FACILITY_FEATURES=payroll_rules). Founder, 27 Oct, final: per-barn
breaks, rounding and a weekly overtime threshold; the regular/overtime split is
an "estimate for your payroll provider", exports carry the raw exact minutes;
a shift is split at the week boundary and every week is computed under the
rules in force that week. Real app and MongoDB."""
from __future__ import annotations

from datetime import date, timedelta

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


def rules_in_force(db, *changes):
    """Rules as they stood in the past: [(effective_from, {rules})], the first from the beginning."""
    base = {"breaks": "unpaid", "rounding_minutes": 0, "overtime_weekly_hours": None, "workweek_starts": "monday"}
    timeline, current = [], dict(base)
    for effective, rules in changes:
        current = {**current, **rules}
        timeline.append({"effective_from": effective, **current})
    db.payroll_rules.insert_one({"barn_id": BARN, "timeline": timeline, "version": 1, "history": []})


def shift(db, n, clock_in, clock_out, break_minutes=0, staff="groom_p"):
    db.time_clock_entries.insert_one({"id": f"pt{n}", "barn_id": BARN, "data": {
        "clock_in": clock_in, "clock_out": clock_out, "break_minutes": break_minutes,
        "staff_user_id": staff, "staff_name": staff}})


def set_rules(client, user="mgr_p", version=0, **body):
    return client.put(ROOT, headers=h(user), json={"version": version, **body})


def total(client, start="2026-10-05", end="2026-10-11", user="mgr_p", **extra):
    return client.post(f"{ROOT}/summary", headers=h(user), json={"start_date": start, "end_date": end, **extra})


def next_weekday(name):
    days = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
    today = date.today()
    return today + timedelta(days=(days.index(name) - today.weekday()) % 7 or 7)


def test_switch_off_hides_pay_rules(client, db):
    assert client.get(f"{ROOT}/capabilities", headers=h("mgr_p")).json()["enabled"] is False
    assert client.get(ROOT, headers=h("mgr_p")).status_code == 404
    assert total(client).status_code == 404


def test_only_management_sets_rules_from_a_coming_workweek(client, db, on):
    assert client.get(f"{ROOT}/capabilities", headers=h("mgr_p")).json()["can_set"] is True
    assert set_rules(client, user="groom_p", breaks="paid").status_code == 403
    assert set_rules(client, rounding_minutes=10).status_code == 422
    assert set_rules(client, overtime_weekly_hours=0).status_code == 422
    assert set_rules(client, effective_from="2020-01-06").status_code == 422  # a past week keeps its rules
    tuesday = next_weekday("tuesday").isoformat()
    assert set_rules(client, effective_from=tuesday).status_code == 422       # not the start of a workweek
    made = set_rules(client, breaks="paid", rounding_minutes=15, overtime_weekly_hours=40, workweek_starts="sunday")
    assert made.status_code == 200, made.text
    body = made.json()
    assert body["version"] == 1 and len(body["scheduled"]) <= 1
    effective = (body["scheduled"][0]["effective_from"] if body["scheduled"] else body["effective_from"])
    assert date.fromisoformat(effective).weekday() == 6  # a Sunday, the new workweek start
    assert set_rules(client, version=0, breaks="unpaid").status_code == 409  # stale
    assert total(client, user="groom_p").status_code == 403  # the payroll export's audience only


def test_defaults_subtract_unpaid_breaks_and_label_the_estimate(client, db, on):
    shift(db, 1, "2026-10-06T08:07:00+00:00", "2026-10-06T16:08:00+00:00", break_minutes=30)
    shift(db, 2, "2026-10-07T08:00:00+00:00", "")  # open: counted, never zero hours
    shift(db, 3, "2026-10-08T09:00:00+00:00", "2026-10-08T08:00:00+00:00")  # unreadable: counted
    body = total(client).json()
    assert body["basis"] == "estimate_for_payroll_provider" and body["estimate_label"] == "Estimate for your payroll provider"
    week = body["weeks"][0]
    assert (week["entries"], week["entries_open"], week["entries_needing_review"]) == (1, 1, 1)
    assert (week["total_hours"], week["regular_hours"], week["overtime_hours"], week["recorded_minutes"]) == (7.52, 7.52, 0.0, 451.0)


def test_rounding_paid_breaks_and_weekly_overtime(client, db, on):
    rules_in_force(db, ("0001-01-01", {"breaks": "paid", "rounding_minutes": 15, "overtime_weekly_hours": 40}))
    # 08:07 rounds to 08:00 and 16:08 to 16:15: 8.25 h each, break paid; five days = 41.25 h.
    for n, day in enumerate(("05", "06", "07", "08", "09")):
        shift(db, n, f"2026-10-{day}T08:07:00+00:00", f"2026-10-{day}T16:08:00+00:00", break_minutes=30)
    shift(db, 9, "2026-10-12T08:00:00+00:00", "2026-10-12T10:00:00+00:00")  # next week
    body = total(client, start="2026-10-07", end="2026-10-07").json()  # mid-week asks widen to whole weeks
    assert body["weeks_cover"] == {"start_date": "2026-10-05", "end_date": "2026-10-11"}
    week = body["weeks"][0]
    assert (week["total_hours"], week["regular_hours"], week["overtime_hours"]) == (41.25, 40.0, 1.25)
    assert week["recorded_minutes"] == 5 * (481 - 30)  # raw: exact clock time less the recorded break
    assert db.time_clock_entries.find_one({"id": "pt0"})["data"]["clock_in"] == "2026-10-05T08:07:00+00:00"


def test_a_shift_across_the_week_boundary_counts_in_both_weeks(client, db, on):
    rules_in_force(db, ("0001-01-01", {"overtime_weekly_hours": 40}))
    for n, day in enumerate(("05", "06", "07", "08", "09")):  # 40 h in the week of 5 Oct
        shift(db, n, f"2026-10-{day}T08:00:00+00:00", f"2026-10-{day}T16:00:00+00:00")
    # Sunday 22:00 to Monday 06:00 with a 30-minute unpaid break: 2 h and 6 h, the break shared by time.
    shift(db, 7, "2026-10-11T22:00:00+00:00", "2026-10-12T06:00:00+00:00", break_minutes=30)
    weeks = {w["week_start"]: w for w in total(client, start="2026-10-05", end="2026-10-18").json()["weeks"]}
    assert (weeks["2026-10-05"]["total_hours"], weeks["2026-10-05"]["overtime_hours"]) == (41.88, 1.88)
    assert (weeks["2026-10-12"]["total_hours"], weeks["2026-10-12"]["overtime_hours"]) == (5.62, 0.0)


def test_each_week_uses_the_rules_in_force_that_week(client, db, on):
    rules_in_force(db, ("0001-01-01", {"overtime_weekly_hours": 40}), ("2026-10-12", {"overtime_weekly_hours": 8}))
    shift(db, 1, "2026-10-06T08:00:00+00:00", "2026-10-06T18:00:00+00:00")  # 10 h under the 40 h rule
    shift(db, 2, "2026-10-13T08:00:00+00:00", "2026-10-13T18:00:00+00:00")  # 10 h under the 8 h rule
    weeks = {w["week_start"]: w for w in total(client, start="2026-10-05", end="2026-10-18").json()["weeks"]}
    assert weeks["2026-10-05"]["overtime_hours"] == 0.0 and weeks["2026-10-05"]["rules"]["overtime_weekly_hours"] == 40
    assert weeks["2026-10-12"]["overtime_hours"] == 2.0 and weeks["2026-10-12"]["rules"]["effective_from"] == "2026-10-12"


def test_weeks_follow_the_barn_clock_and_start_day(client, db, on):
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": "America/Los_Angeles"}})
    rules_in_force(db, ("0001-01-01", {"workweek_starts": "sunday", "overtime_weekly_hours": 8}))
    # Sunday 11 Oct 03:00 UTC is still Saturday 10 Oct in Los Angeles: the week starting Sunday 4 Oct.
    # Ten hours to 13:00 UTC: local midnight (07:00 UTC) splits it, 4 h Saturday night, 6 h Sunday.
    shift(db, 1, "2026-10-11T03:00:00+00:00", "2026-10-11T13:00:00+00:00")
    shift(db, 2, "2026-10-05T08:00:00-07:00", "2026-10-05T14:00:00-07:00")  # 6 h earlier that week: 10 h, 2 over
    weeks = total(client, start="2026-10-04", end="2026-10-17").json()["weeks"]
    assert [(w["week_start"], w["regular_hours"], w["overtime_hours"]) for w in weeks] == [
        ("2026-10-04", 8.0, 2.0), ("2026-10-11", 6.0, 0.0)]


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


def test_a_new_york_barn_counts_hours_worked_across_daylight_saving(client, db, on):
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": "America/New_York"}})
    rules_in_force(db, ("0001-01-01", {"rounding_minutes": 15}))
    shift(db, 1, "2026-11-01T00:00:00-04:00", "2026-11-01T08:00:00-05:00")  # clocks fall back: 9 h worked
    shift(db, 2, "2026-03-08T00:00:00-05:00", "2026-03-08T08:00:00-04:00")  # clocks spring forward: 7 h worked
    autumn = total(client, start="2026-11-01", end="2026-11-01").json()["weeks"]
    spring = total(client, start="2026-03-08", end="2026-03-08").json()["weeks"]
    assert [w["total_hours"] for w in autumn] == [9.0] and [w["total_hours"] for w in spring] == [7.0]


def test_an_unreadable_clock_in_is_counted_not_dropped(client, db, on):
    shift(db, 1, "not a time", "2026-10-06T16:00:00+00:00")
    shift(db, 2, "2026-10-06T08:00:00+00:00", "2026-10-06T16:00:00+00:00")
    body = total(client).json()
    assert body["entries_unreadable_clock_in"] == 1 and body["weeks"][0]["total_hours"] == 8.0


def test_the_payroll_export_carries_recorded_minutes_while_on(client, db, on):
    shift(db, 1, "2026-10-06T08:00:30+00:00", "2026-10-06T16:00:00+00:00", break_minutes=30)
    out = client.post("/api/staff-portal/payroll-export", headers=h("mgr_p"), json={}).json()
    assert out["columns"][-1] == "recorded_minutes" and out["rows"][0]["recorded_minutes"] == "449.50"


def test_a_later_change_keeps_what_is_scheduled_before_it(client, db, on):
    first = next_weekday("monday")
    made = set_rules(client, effective_from=first.isoformat(), overtime_weekly_hours=40).json()
    assert made["saved"] == {"effective_from": first.isoformat(), "breaks": "unpaid", "rounding_minutes": 0,
                             "overtime_weekly_hours": 40, "workweek_starts": "monday"}
    later = set_rules(client, version=1, effective_from=(first + timedelta(days=7)).isoformat(), breaks="paid").json()
    assert later["saved"]["overtime_weekly_hours"] == 40 and later["saved"]["breaks"] == "paid"  # not today's none
    # Editing one field of a scheduled change keeps its others.
    again = set_rules(client, version=2, effective_from=first.isoformat(), rounding_minutes=15).json()
    assert again["saved"]["overtime_weekly_hours"] == 40 and again["saved"]["rounding_minutes"] == 15


def test_recorded_minutes_are_exact_per_week_even_with_rounding(client, db, on):
    rules_in_force(db, ("0001-01-01", {"rounding_minutes": 15}))
    shift(db, 1, "2026-10-11T23:53:00+00:00", "2026-10-12T08:00:00+00:00")  # rounds to Monday 00:00
    shift(db, 2, "2026-10-13T08:07:29+00:00", "2026-10-13T08:22:30+00:00", break_minutes=20)  # break > time
    weeks = {w["week_start"]: w for w in total(client, start="2026-10-05", end="2026-10-18").json()["weeks"]}
    assert weeks["2026-10-05"]["recorded_minutes"] == 7.0 and weeks["2026-10-05"]["total_hours"] == 0.0
    assert weeks["2026-10-12"]["recorded_minutes"] == 480.0 and weeks["2026-10-12"]["total_hours"] == 8.0
    assert weeks["2026-10-12"]["entries_needing_review"] == 1  # as the export marks it


def test_with_a_change_scheduled_an_undated_change_is_refused(client, db, on):
    first = next_weekday("monday")
    assert set_rules(client, effective_from=first.isoformat(), overtime_weekly_hours=40).status_code == 200
    undated = set_rules(client, version=1, rounding_minutes=15)
    assert undated.status_code == 422 and first.isoformat() in undated.json()["detail"]

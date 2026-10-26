"""FF-22-R002/R008/R009: actual time is never zero by default, a clock-out is
never overwritten, payroll exports read the whole period, and ended or
suspended accounts are not offered new work.

Real app and MongoDB.
"""
from __future__ import annotations

import pytest

from core.auth import create_token
from routes.backlog import _entry_hours

BARN = "barn_wf"
USERS = {"manager_wf": "barn_manager", "groom_wf": "groom", "groom2_wf": "groom"}


def h(user="manager_wf"):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Workforce Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    return db


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def entry(db, n, clock_in, clock_out="", break_minutes=0, staff="groom_wf", **extra):
    db.time_clock_entries.insert_one({"id": f"t{n}", "barn_id": BARN, "created_at": clock_in, **extra,
                                      "data": {"staff_user_id": staff, "staff_name": staff.title(), "clock_in": clock_in,
                                               "clock_out": clock_out, "break_minutes": break_minutes, "notes": "Private note"}})


@pytest.mark.parametrize("data,expected", [
    ({"clock_in": "2026-10-01T08:00:00+00:00", "clock_out": "2026-10-01T16:30:00+00:00", "break_minutes": 30}, {"hours": 8.0, "state": "complete"}),
    ({"clock_in": "2026-10-01T08:00:00+00:00", "clock_out": ""}, {"hours": None, "state": "open"}),
    ({"clock_in": "2026-10-01T08:00:00+00:00", "clock_out": "2026-10-01T07:00:00+00:00"}, {"hours": None, "state": "invalid"}),
    ({"clock_in": "not a time", "clock_out": "2026-10-01T07:00:00+00:00"}, {"hours": None, "state": "invalid"}),
    ({"clock_in": "2026-10-01T08:00:00+00:00", "clock_out": "2026-10-01T09:00:00+00:00", "break_minutes": "lunch"}, {"hours": None, "state": "invalid"}),
    ({"clock_in": "2026-10-01T08:00:00+00:00", "clock_out": "2026-10-01T09:00:00+00:00", "break_minutes": 90}, {"hours": None, "state": "invalid"}),
])
def test_entry_hours_say_why_there_are_none(data, expected):
    assert _entry_hours(data) == expected


def test_a_second_clock_out_never_replaces_the_first(client, db):
    opened = ok(client.post("/api/staff-portal/time-clock/clock-in", headers=h("groom_wf")))
    again = ok(client.post("/api/staff-portal/time-clock/clock-in", headers=h("groom_wf")))
    assert again["id"] == opened["id"] and db.time_clock_entries.count_documents({}) == 1
    closed = ok(client.post(f"/api/staff-portal/time-clock/{opened['id']}/clock-out", headers=h("groom_wf")))
    first = closed["data"]["clock_out"]
    assert client.post(f"/api/staff-portal/time-clock/{opened['id']}/clock-out", headers=h("groom_wf")).status_code == 409
    assert db.time_clock_entries.find_one({"id": opened["id"]})["data"]["clock_out"] == first


def test_payroll_export_keeps_open_and_unreadable_entries_out_of_the_total(client, db):
    entry(db, 1, "2026-10-01T08:00:00+00:00", "2026-10-01T16:30:00+00:00", 30)
    entry(db, 2, "2026-10-02T08:00:00+00:00")
    entry(db, 3, "2026-10-03T08:00:00+00:00", "2026-10-03T07:00:00+00:00")
    entry(db, 4, "2026-10-04T08:00:00+00:00", "2026-10-04T12:00:00+00:00", archived_at="2026-10-05T00:00:00+00:00")
    out = ok(client.post("/api/staff-portal/payroll-export", headers=h(), json={}))
    by_id = {row["entry_id"]: row for row in out["rows"]}
    assert by_id["t1"]["hours"] == "8.00" and by_id["t1"]["hours_state"] == "complete"
    assert by_id["t2"]["hours"] == "" and by_id["t2"]["hours_state"] == "open"
    assert by_id["t3"]["hours"] == "" and by_id["t3"]["hours_state"] == "invalid"
    assert out["total_hours"] == 8.0 and out["entries_open"] == 1 and out["entries_needing_review"] == 1
    assert out["entries_excluded_archived"] == 1 and out["hours_basis"] == "derived_not_approved"
    assert "notes" not in out["columns"] and all("notes" not in row for row in out["rows"])
    assert by_id["t1"]["staff_user_id"] == "groom_wf" and out["columns"][0] == "staff_user_id"
    assert client.post("/api/staff-portal/payroll-export", headers=h("groom_wf"), json={}).status_code == 403


def test_payroll_export_reads_the_whole_period_and_the_whole_end_day(client, db):
    db.time_clock_entries.insert_many([
        {"id": f"bulk{n}", "barn_id": BARN, "data": {"staff_user_id": "groom_wf", "clock_in": f"2026-09-{(n % 28) + 1:02d}T08:00:00+00:00",
                                                    "clock_out": f"2026-09-{(n % 28) + 1:02d}T09:00:00+00:00", "break_minutes": 0}}
        for n in range(1100)])
    entry(db, 9, "2026-10-31T21:00:00+00:00", "2026-10-31T22:00:00+00:00")
    september = ok(client.post("/api/staff-portal/payroll-export", headers=h(), json={"start_date": "2026-09-01", "end_date": "2026-09-30"}))
    assert september["row_count"] == 1100 and september["total_hours"] == 1100.0
    last_day = ok(client.post("/api/staff-portal/payroll-export", headers=h(), json={"start_date": "2026-10-31", "end_date": "2026-10-31"}))
    assert [row["entry_id"] for row in last_day["rows"]] == ["t9"]


def test_suspended_staff_are_not_offered_or_given_new_work(client, db):
    db.users.update_one({"id": "groom2_wf"}, {"$set": {"account_status": "suspended"}})
    directory = {row["id"] for row in ok(client.get("/api/staff-portal/staff-directory", headers=h()))["items"]}
    assert "groom2_wf" not in directory and "groom_wf" in directory
    refused = client.post("/api/feature-modules/staff-scheduling/records", headers=h(),
                          json={"data": {"staff_user_id": "groom2_wf", "shift_start": "2026-11-01T08:00:00+00:00",
                                         "shift_end": "2026-11-01T16:00:00+00:00"}})
    assert refused.status_code in (400, 422), refused.text


def test_records_of_staff_who_left_stay_editable_but_cannot_be_given_to_them(client, db):
    entry(db, 20, "2026-10-01T08:00:00+00:00")
    db.users.update_one({"id": "groom_wf"}, {"$set": {"account_status": "suspended"}})
    closed = client.patch("/api/feature-modules/time-clock/records/t20", headers=h(),
                          json={"data": {"clock_out": "2026-10-01T12:00:00+00:00"}})
    assert closed.status_code == 200, closed.text
    assert db.time_clock_entries.find_one({"id": "t20"})["data"]["clock_out"] == "2026-10-01T12:00:00+00:00"
    entry(db, 21, "2026-10-02T08:00:00+00:00", staff="groom2_wf")
    moved = client.patch("/api/feature-modules/time-clock/records/t21", headers=h(), json={"data": {"staff_user_id": "groom_wf"}})
    assert moved.status_code == 422
    assert db.time_clock_entries.find_one({"id": "t21"})["data"]["staff_user_id"] == "groom2_wf"


def test_clock_in_lock_states(client, db):
    lock = "barn_wf:groom_wf"
    db.time_clock_locks.insert_one({"_id": lock, "open_entry_id": "being_written", "at": "2999-01-01T00:00:00+00:00"})
    assert client.post("/api/staff-portal/time-clock/clock-in", headers=h("groom_wf")).status_code == 409
    assert db.time_clock_entries.count_documents({}) == 0
    # A lock left behind by a failed clock-in is taken over.
    db.time_clock_locks.update_one({"_id": lock}, {"$set": {"at": "2026-01-01T00:00:00+00:00"}})
    first = ok(client.post("/api/staff-portal/time-clock/clock-in", headers=h("groom_wf")))
    assert db.time_clock_locks.find_one({"_id": lock})["open_entry_id"] == first["id"]
    assert ok(client.post("/api/staff-portal/time-clock/clock-in", headers=h("groom_wf")))["id"] == first["id"]
    # Clock-out releases it; a manager closing an entry another way leaves a lock that is taken over at once.
    ok(client.post(f"/api/staff-portal/time-clock/{first['id']}/clock-out", headers=h("groom_wf")))
    assert db.time_clock_locks.find_one({"_id": lock})["open_entry_id"] is None
    second = ok(client.post("/api/staff-portal/time-clock/clock-in", headers=h("groom_wf")))
    db.time_clock_entries.update_one({"id": second["id"]}, {"$set": {"data.clock_out": "2026-10-25T12:00:00+00:00"}})
    third = ok(client.post("/api/staff-portal/time-clock/clock-in", headers=h("groom_wf")))
    assert third["id"] not in (first["id"], second["id"])
    assert db.time_clock_entries.count_documents({"data.clock_out": {"$in": [None, ""]}}) == 1


def test_an_entry_reassigned_to_someone_else_releases_the_lock(client, db):
    first = ok(client.post("/api/staff-portal/time-clock/clock-in", headers=h("groom_wf")))
    db.time_clock_entries.update_one({"id": first["id"]}, {"$set": {"data.staff_user_id": "groom2_wf"}})
    mine = ok(client.post("/api/staff-portal/time-clock/clock-in", headers=h("groom_wf")))
    assert mine["id"] != first["id"] and mine["data"]["staff_user_id"] == "groom_wf"

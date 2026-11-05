"""FF-22-R008: a record that already names someone stays editable when that person isn't this barn's home staff. A guest's
clock-in stores their id with no staff check, and ending home staff moves their account to a private workspace, so the
home-barn read refused a manager closing either entry with "Unknown staff user", the step offboarding's result tells
management to take. Naming someone new is still checked. Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_tee"
USERS = {"mgr_m": "barn_manager", "owner_o": "barn_owner", "groom_g": "groom", "guest_v": "groom", "left_l": "groom"}
RECORDS = "/api/feature-modules/{}/records"
CLOCK_OUT = "2026-10-01T12:00:00+00:00"


def h(user="mgr_m", **headers):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json", **headers}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_many([{"id": BARN, "name": "Host Barn", "status": "active", "owner_id": "owner_o"},
                          {"id": "barn_home", "name": "Home Barn", "status": "active"}])
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                             "barn_id": "barn_home" if uid == "guest_v" else BARN, "email_verified": True,
                             "account_status": "active", "role_status": "active"})
    db.account_memberships.insert_one({"id": "am_guest", "user_id": "guest_v", "barn_id": BARN, "account_id": BARN, "role": "groom",
                                       "account_type": "facility", "membership_status": "active", "role_status": "active", "source": "invite"})
    return db


def clock_in(client, user, **headers):
    opened = client.post("/api/staff-portal/time-clock/clock-in", headers=h(user, **headers))
    assert opened.status_code == 200, opened.text
    return opened.json()["id"]


def close(client, record_id):
    return client.patch(f"{RECORDS.format('time-clock')}/{record_id}", headers=h(), json={"data": {"clock_out": CLOCK_OUT}})


def offboard(client, db, monkeypatch, user):
    monkeypatch.setenv("FACILITY_FEATURES", "offboarding")
    monkeypatch.setenv("IDENTITY_FEATURES", "barn_staff_end")
    seen = client.post("/api/staff-offboarding/preview", headers=h(), json={"staff_user_id": user})
    assert seen.status_code == 200, seen.text
    done = client.post("/api/staff-offboarding/apply", headers=h(), json={
        "staff_user_id": user, "reason": "Moved away", "request_id": "tee-offboard", "preview_version": seen.json()["preview_version"]})
    assert done.status_code == 200 and done.json()["outcome"] == "ended", done.text
    assert db.users.find_one({"id": user})["barn_id"] != BARN


def test_a_manager_closes_a_guests_clock_in(client, db):
    record_id = clock_in(client, "guest_v", **{"X-Active-Barn": BARN})
    done = close(client, record_id)
    assert done.status_code == 200, done.text
    data = db.time_clock_entries.find_one({"id": record_id})["data"]
    assert (data["clock_out"], data["staff_user_id"]) == (CLOCK_OUT, "guest_v")


def test_after_offboarding_a_manager_closes_their_open_entry_as_the_result_says(client, db, monkeypatch):
    record_id = clock_in(client, "left_l")
    offboard(client, db, monkeypatch, "left_l")
    done = close(client, record_id)
    assert done.status_code == 200, done.text
    assert db.time_clock_entries.find_one({"id": record_id})["data"]["staff_user_id"] == "left_l"


def test_after_offboarding_a_manager_edits_their_shift(client, db, monkeypatch):
    path = RECORDS.format("staff-scheduling")
    shift = client.post(path, headers=h(), json={"data": {"staff_user_id": "left_l", "shift_start": "2026-11-01T08:00:00+00:00",
                                                          "shift_end": "2026-11-01T16:00:00+00:00"}})
    assert shift.status_code == 200, shift.text
    offboard(client, db, monkeypatch, "left_l")
    moved = client.patch(f"{path}/{shift.json()['id']}", headers=h(), json={"data": {"shift_end": "2026-11-01T15:00:00+00:00"}})
    assert moved.status_code == 200, moved.text


def test_a_forged_name_on_an_unchanged_id_is_still_replaced(client, db, monkeypatch):
    record_id = clock_in(client, "left_l")
    offboard(client, db, monkeypatch, "left_l")
    done = client.patch(f"{RECORDS.format('time-clock')}/{record_id}", headers=h(),
                        json={"data": {"staff_user_id": "left_l", "staff_name": "Someone Else"}})
    assert done.status_code == 200 and done.json()["data"]["staff_name"] == "Left_L", done.text


def test_an_anonymized_person_is_named_as_their_row_says(client, db):
    record_id = clock_in(client, "left_l")
    db.users.update_one({"id": "left_l"}, {"$set": {"full_name": "Deleted User", "email": "deleted@example.test", "barn_id": None,
                                                    "account_status": "deleted"}})
    done = close(client, record_id)
    assert done.status_code == 200 and done.json()["data"]["staff_name"] == "Deleted User", done.text


def test_naming_someone_who_isnt_home_staff_is_still_refused(client, db, monkeypatch):
    mine = clock_in(client, "groom_g")
    offboard(client, db, monkeypatch, "left_l")
    for other in ("guest_v", "left_l", "someone_at_another_barn"):
        moved = client.patch(f"{RECORDS.format('time-clock')}/{mine}", headers=h(), json={"data": {"staff_user_id": other}})
        assert moved.status_code == 422, moved.text
    assert db.time_clock_entries.find_one({"id": mine})["data"]["staff_user_id"] == "groom_g"


def test_an_id_only_this_request_supplies_is_not_treated_as_unchanged(client, db):
    created = client.post(RECORDS.format("staff-scheduling"), headers=h(), json={
        "data": {"staff_user_id": "guest_v", "shift_start": "2026-11-01T08:00:00+00:00", "shift_end": "2026-11-01T16:00:00+00:00"}})
    assert created.status_code == 422, created.text

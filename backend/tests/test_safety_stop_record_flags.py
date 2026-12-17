"""A horse's or rider's own stop marks are listed with the barn's safety stops (lead, 19 Nov 2026, after #1575).

A booking refuses a horse or rider whose own record is marked as stopped (safety_stop_active, or a suitability of
blocked / not_suitable / safety_stop), or whose marks can't be read (_enforce_safety_stop). Those marks come from imports
and older rows; no screen showed them, so a staff move's "Check the stop" warning had nothing to point at.
GET /safety-stops/record-flags lists them for the same people as GET /safety-stops, as reason codes only. Real app and
MongoDB.
"""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_rf"


def h(user="trainer_rf", role="trainer", barn=BARN):
    return {"Authorization": f"Bearer {create_token(user, role, barn)}"}


@pytest.fixture
def db(isolated_app_database):
    d = isolated_app_database
    d.barns.insert_many([{"id": BARN, "name": "RF", "status": "active", "timezone": "UTC"},
                         {"id": "barn_other", "name": "Other", "status": "active", "timezone": "UTC"}])
    for uid, role in (("trainer_rf", "trainer"), ("manager_rf", "barn_manager"), ("groom_rf", "groom")):
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                            "email_verified": True, "account_status": "active", "role_status": "active",
                            "minor_status": "adult"})
    d.horses.insert_many([
        {"id": "h_flag", "barn_id": BARN, "name": "Arrow", "safety_stop_active": True},
        {"id": "h_suit", "barn_id": BARN, "name": "Bramble", "suitability_status": " Not_Suitable "},
        {"id": "h_bad", "barn_id": BARN, "name": "Cinder", "safety_stop_active": "yes"},
        {"id": "h_both", "barn_id": BARN, "name": "Dune", "safety_stop_active": True, "suitability_status": "blocked"},
        {"id": "h_fine", "barn_id": BARN, "name": "Ember", "safety_stop_active": False, "suitability_status": "suitable"},
        # Arrays, whose elements a query's $type would otherwise match (CodeRabbit on #1576): unreadable to a booking.
        {"id": "h_list_flag", "barn_id": BARN, "name": "Echo", "safety_stop_active": [False]},
        {"id": "h_list_suit", "barn_id": BARN, "name": "Elm", "suitability_status": ["suitable"]},
        {"id": "h_row_only", "barn_id": BARN, "name": "Flint"},
        {"id": "h_elsewhere", "barn_id": "barn_other", "name": "Gale", "safety_stop_active": True}])
    d.riders.insert_many([
        {"id": "r_stop", "barn_id": BARN, "full_name": "Ada", "suitability_status": "safety_stop", "status": "active"},
        {"id": "r_bad", "barn_id": BARN, "full_name": "Bea", "suitability_status": 3, "status": "active"},
        {"id": "r_badboth", "barn_id": BARN, "full_name": "Bo", "safety_stop_active": "no", "suitability_status": 7,
         "status": "active"},
        {"id": "r_fine", "barn_id": BARN, "full_name": "Cal", "status": "active", "minor_status": "adult", "age": 30},
        {"id": "r_elsewhere", "barn_id": "barn_other", "full_name": "Cy", "suitability_status": "blocked", "status": "active"},
        {"id": "r_gone", "barn_id": BARN, "full_name": "Dot", "safety_stop_active": True, "status": "active",
         "deleted_at": "2026-11-01T00:00:00Z"}])
    d.safety_stops.insert_one({"id": "ss_row", "barn_id": BARN, "subject_id": "h_row_only", "subject_type": "horse",
                               "status": "active", "reason": "Synthetic stop row"})
    return d


EXPECTED = [
    {"subject_type": "horse", "subject_id": "h_flag", "subject_name": "Arrow", "reasons": ["marked_stopped"]},
    {"subject_type": "horse", "subject_id": "h_suit", "subject_name": "Bramble", "reasons": ["suitability_not_suitable"]},
    {"subject_type": "horse", "subject_id": "h_bad", "subject_name": "Cinder", "reasons": ["status_unreadable"]},
    {"subject_type": "horse", "subject_id": "h_both", "subject_name": "Dune",
     "reasons": ["marked_stopped", "suitability_blocked"]},
    {"subject_type": "horse", "subject_id": "h_list_flag", "subject_name": "Echo", "reasons": ["status_unreadable"]},
    {"subject_type": "horse", "subject_id": "h_list_suit", "subject_name": "Elm", "reasons": ["status_unreadable"]},
    {"subject_type": "rider", "subject_id": "r_stop", "subject_name": "Ada", "reasons": ["suitability_safety_stop"]},
    {"subject_type": "rider", "subject_id": "r_bad", "subject_name": "Bea", "reasons": ["status_unreadable"]},
    {"subject_type": "rider", "subject_id": "r_badboth", "subject_name": "Bo", "reasons": ["status_unreadable"]},  # once
]


def test_a_trainer_sees_every_horse_and_rider_whose_own_record_would_stop_a_booking(client, db):
    response = client.get("/api/safety-stops/record-flags", headers=h())
    assert response.status_code == 200, response.text
    assert response.json() == {"flags": EXPECTED, "truncated": False}


def test_barn_management_sees_the_same_and_staff_outside_the_lead_do_not(client, db):
    assert client.get("/api/safety-stops/record-flags", headers=h("manager_rf", "barn_manager")).json()["flags"] == EXPECTED
    assert client.get("/api/safety-stops/record-flags", headers=h("groom_rf", "groom")).status_code == 403


def test_clean_records_stop_rows_another_barn_and_removed_riders_are_not_listed(client, db):
    listed = {row["subject_id"] for row in client.get("/api/safety-stops/record-flags", headers=h()).json()["flags"]}
    assert not listed & {"h_fine", "h_row_only", "h_elsewhere", "r_fine", "r_gone", "r_elsewhere"}


def test_each_listed_mark_is_one_a_booking_refuses(client, db):
    # The rule is the booking's own (_enforce_safety_stop): a lesson for a listed horse or rider can't be booked.
    for horse in ("h_flag", "h_suit", "h_bad", "h_both", "h_list_flag", "h_list_suit"):
        booked = client.post("/api/lessons", headers={**h(), "Content-Type": "application/json"}, json={
            "rider_id": "r_fine", "horse_id": horse, "trainer_id": "trainer_rf",
            "start_time": "2099-01-05T10:00:00+00:00", "duration_min": 45})
        assert booked.status_code == 409 and "Safety" in booked.text, (horse, booked.text)
    clean = client.post("/api/lessons", headers={**h(), "Content-Type": "application/json"}, json={
        "rider_id": "r_fine", "horse_id": "h_fine", "trainer_id": "trainer_rf",
        "start_time": "2099-01-05T10:00:00+00:00", "duration_min": 45})
    assert clean.status_code == 200, clean.text  # and an unmarked horse books, so the refusals above are the marks'


def test_a_long_list_is_capped_and_says_so(client, db):
    db.horses.insert_many([{"id": f"h_many_{n:03d}", "barn_id": BARN, "name": f"Many {n:03d}", "safety_stop_active": True}
                           for n in range(200)])
    body = client.get("/api/safety-stops/record-flags", headers=h()).json()
    assert body["truncated"] is True
    assert len([row for row in body["flags"] if row["subject_type"] == "horse"]) == 200  # of 206 marked horses
    assert "Synthetic stop row" not in str(body)

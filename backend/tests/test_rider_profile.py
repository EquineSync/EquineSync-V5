"""FF-16-R001: a rider's profile and context for staff and the rider's own family.

Real app and MongoDB.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "barn_rp"
ROLES = {"trainer_rp": "trainer", "manager_rp": "barn_manager", "rider_rp": "rider", "minor_rp": "rider", "guardian_rp": "parent",
         "payer_rp": "horse_owner", "stranger_rp": "parent", "other_bm": "barn_manager"}
NOW = datetime.now(timezone.utc)


def at(days, hour=15):
    return (NOW + timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0).isoformat()


def h(user="trainer_rp"):
    barn = "barn_rp_other" if user == "other_bm" else BARN
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], barn)}"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def get(client, rider, user="trainer_rp"):
    return client.get(f"/api/riders/{rider}/profile", headers=h(user))


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "practice")
    d = isolated_app_database
    d.barns.insert_many([{"id": BARN, "name": "RP", "status": "active"}, {"id": "barn_rp_other", "name": "O", "status": "active"}])
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": f"Name {uid}", "role": role,
                            "barn_id": "barn_rp_other" if uid == "other_bm" else BARN, "email_verified": True,
                            "account_status": "active", "role_status": "active",
                            "minor_status": "minor_13_to_17" if uid == "minor_rp" else "adult"})
    d.student_profiles.insert_many([
        {"id": "s_rider", "barn_id": BARN, "minor_status": "adult", "linked_user_id": "rider_rp"},
        {"id": "s_minor", "barn_id": BARN, "minor_status": "minor_13_to_17", "linked_user_id": "minor_rp"}])
    d.riders.insert_many([
        {"id": "r_adult", "barn_id": BARN, "full_name": "Ada", "student_profile_id": "s_rider", "minor_status": "adult",
         "trainer_id": "trainer_rp", "birthdate": "1990-01-01", "emergency_contact": "PRIVATE-CONTACT", "notes": "PRIVATE-NOTES"},
        {"id": "r_minor", "barn_id": BARN, "full_name": "Tia", "student_profile_id": "s_minor", "minor_status": "minor_13_to_17",
         "trainer_id": "trainer_rp", "birthdate": "2011-05-05"},
        {"id": "r_paid", "barn_id": BARN, "full_name": "Pat", "minor_status": "adult", "account_user_id": "payer_rp", "birthdate": "1985-02-02"}])
    d.guardian_links.insert_one({"id": "gl", "barn_id": BARN, "guardian_user_id": "guardian_rp", "student_profile_id": "s_minor",
                                 "status": "active", "consent_status": "granted", "authority_scopes": ["LESSON_PARTICIPATION"]})
    lesson = lambda i, rider, start, **f: {"id": i, "barn_id": BARN, "rider_id": rider, "trainer_id": "trainer_rp", "start_time": start,
                                           "duration_min": 45, "horse_id": "h1", "horse_name": "Apple", "price_cents": 9900,
                                           "notes": "PRIVATE-LESSON-NOTE", **f}
    d.lessons.insert_many([
        lesson("l_next", "r_adult", at(2)),
        lesson("l_later", "r_adult", at(9), horse_id="h2", horse_name="Berry"),
        lesson("l_recent", "r_adult", at(-5), completed=True),
        lesson("l_sub_horse", "r_adult", at(-3), substitute_horse_id="h3", substitute_horse_name="Cedar"),
        lesson("l_cancelled", "r_adult", at(4), horse_id="h9", horse_name="Cancelled Horse", cancelled=True),
        lesson("l_old", "r_adult", at(-120), horse_id="h8", horse_name="Old Horse"),
        lesson("l_given_away", "r_adult", at(3), horse_id="h7", horse_name="Given Away", substitute_rider_id="r_minor"),
        lesson("l_minor", "r_minor", at(6)),
    ])
    return d


def test_staff_see_the_whole_profile_with_horses_from_recorded_lessons(client, db):
    view = ok(get(client, "r_adult"))
    assert view["rider"] == {"id": "r_adult", "full_name": "Ada", "age_band": "adult", "birthdate": "1990-01-01", "minor_status_recorded": "adult"}
    assert view["relationship"] == "staff" and view["trainer"] == {"name": "Name trainer_rp"}
    assert view["lessons"]["upcoming"] == 2 and view["lessons"]["recent"] == 2 and view["lessons"]["next_start_time"] == at(2)
    assert [(x["id"], x["name"], x["lessons"]) for x in view["horses"]] == [("h1", "Apple", 2), ("h2", "Berry", 1), ("h3", "Cedar", 1)]
    assert view["guardians"] == [] and view["practice"] == {"active_items": 0}


def test_no_private_trainer_financial_or_medical_detail_ever_crosses(client, db):
    for user, rider in (("trainer_rp", "r_adult"), ("rider_rp", "r_adult"), ("guardian_rp", "r_minor")):
        text = get(client, rider, user).text
        for secret in ("PRIVATE", "9900", "price_cents", "emergency_contact", "\"notes\""):
            assert secret not in text, (user, secret)


def test_an_adult_rider_reads_their_own_profile_without_their_birthdate(client, db):
    view = ok(get(client, "r_adult", "rider_rp"))
    assert view["relationship"] == "self" and "birthdate" not in view["rider"] and "guardians" not in view
    assert view["practice"] == {"active_items": 0} and [x["id"] for x in view["horses"]] == ["h1", "h2", "h3"]


def test_a_guardian_reads_their_wards_profile_without_owning_any_horse(client, db):
    view = ok(get(client, "r_minor", "guardian_rp"))
    assert view["relationship"] == "guardian" and view["rider"]["age_band"] == "minor_13_to_17"
    assert "guardians" not in view and "birthdate" not in view["rider"] and "practice" in view
    assert [x["id"] for x in view["horses"]] == ["h1", "h7"]  # their own lesson, and the one given to them as substitute


def test_staff_see_a_minors_guardians(client, db):
    assert ok(get(client, "r_minor"))["guardians"] == [{"name": "Name guardian_rp", "consent": "granted", "scopes": ["LESSON_PARTICIPATION"]}]


def test_a_minors_own_login_gets_their_profile_but_no_practice_detail(client, db):
    view = ok(get(client, "r_minor", "minor_rp"))
    assert view["relationship"] == "self" and "practice" not in view and "guardians" not in view


def test_an_account_holder_reads_the_adult_they_pay_for(client, db):
    assert ok(get(client, "r_paid", "payer_rp"))["relationship"] == "account_holder"


def test_a_minor_reached_by_an_account_link_on_a_record_that_wrongly_says_adult_is_treated_as_themself(client, db):
    db.student_profiles.insert_one({"id": "s_mis", "barn_id": BARN, "minor_status": "minor_13_to_17"})
    db.riders.insert_one({"id": "r_mis", "barn_id": BARN, "full_name": "Mo", "student_profile_id": "s_mis", "minor_status": "adult",
                          "account_user_id": "minor_rp"})
    view = ok(get(client, "r_mis", "minor_rp"))
    assert view["relationship"] == "self" and "practice" not in view


@pytest.mark.parametrize("user,rider", [("stranger_rp", "r_minor"), ("guardian_rp", "r_adult"), ("payer_rp", "r_adult"),
                                        ("other_bm", "r_adult"), ("rider_rp", "r_minor")])
def test_anyone_else_gets_404(client, db, user, rider):
    assert get(client, rider, user).status_code == 404


def test_a_guardian_without_granted_consent_gets_404(client, db):
    db.guardian_links.update_one({"id": "gl"}, {"$set": {"consent_status": "pending"}})
    assert get(client, "r_minor", "guardian_rp").status_code == 404


def test_a_naive_lesson_time_is_read_in_the_barns_zone(client, db):
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": "Pacific/Kiritimati"}})  # UTC+14
    # Two hours ago in the barn's wall time. Read as UTC it would be 12 hours ahead.
    local = (NOW + timedelta(hours=14) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")
    db.lessons.delete_many({})
    db.lessons.insert_one({"id": "l_local", "barn_id": BARN, "rider_id": "r_adult", "start_time": local, "horse_id": "h1", "horse_name": "Apple"})
    lessons = ok(get(client, "r_adult"))["lessons"]
    assert (lessons["upcoming"], lessons["recent"]) == (0, 1)


def test_an_aged_out_riders_old_guardian_link_is_not_shown(client, db):
    db.guardian_links.insert_one({"id": "gl_old", "barn_id": BARN, "guardian_user_id": "guardian_rp", "student_profile_id": "s_rider",
                                  "status": "active", "consent_status": "granted", "authority_scopes": ["LESSON_PARTICIPATION"]})
    assert ok(get(client, "r_adult"))["guardians"] == []


def test_reading_writes_nothing_and_the_switch_hides_it(client, db, monkeypatch):
    before = {c: list(db[c].find({}, {"_id": 0})) for c in ("riders", "lessons", "guardian_links")}
    ok(get(client, "r_adult"))
    assert {c: list(db[c].find({}, {"_id": 0})) for c in before} == before
    monkeypatch.delenv("TRAINING_FEATURES")
    assert get(client, "r_adult").status_code == 404

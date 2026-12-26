"""FF-16-R001: a rider's profile and context for staff and the rider's own family.

Real app and MongoDB.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "barn_rp"
ROLES = {"trainer_rp": "trainer", "manager_rp": "barn_manager", "rider_rp": "rider", "minor_rp": "rider", "guardian_rp": "parent",
         "payer_rp": "horse_owner", "stranger_rp": "parent", "other_bm": "barn_manager", "groom_rp": "groom",
         "ws_rp": "working_student", "farrier_rp": "farrier", "admin_rp": "admin", "owner_rp": "barn_owner"}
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


def test_a_payer_never_reaches_a_minor_through_an_account_link_even_on_a_record_that_wrongly_says_adult(client, db):
    db.student_profiles.insert_one({"id": "s_mis", "barn_id": BARN, "minor_status": "minor_13_to_17"})
    db.riders.insert_one({"id": "r_mis", "barn_id": BARN, "full_name": "Mo", "student_profile_id": "s_mis", "minor_status": "adult",
                          "account_user_id": "payer_rp"})
    refused = get(client, "r_mis", "payer_rp")
    assert refused.status_code == 404 and "Mo" not in refused.text


def test_a_guardian_who_is_also_the_account_holder_is_still_the_guardian(client, db):
    db.riders.update_one({"id": "r_minor"}, {"$set": {"account_user_id": "guardian_rp"}})
    view = ok(get(client, "r_minor", "guardian_rp"))
    assert view["relationship"] == "guardian" and "practice" in view


@pytest.mark.parametrize("user,rider", [("stranger_rp", "r_minor"), ("guardian_rp", "r_adult"), ("payer_rp", "r_adult"),
                                        ("other_bm", "r_adult"), ("rider_rp", "r_minor"), ("farrier_rp", "r_adult"),
                                        ("trainer_rp", "r_nobody")])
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


def _ada_pays(db, payer):
    db.billing_responsibilities.insert_one({
        "id": f"br_{payer}", "barn_id": BARN, "payer_user_id": payer, "rider_id": "r_adult", "student_profile_id": None,
        "horse_id": None, "status": "active", "version": 1, "accepted_version": 1, "effective_from": "2026-01-01",
        "effective_through": None})


def test_an_adult_riders_guardian_stays_until_the_rider_takes_over_the_billing(client, db):
    db.guardian_links.insert_one({"id": "gl_old", "barn_id": BARN, "guardian_user_id": "guardian_rp", "student_profile_id": "s_rider",
                                  "status": "active", "consent_status": "granted", "authority_scopes": ["LESSON_PARTICIPATION"]})
    listed = [{"name": "Name guardian_rp", "consent": "granted", "scopes": ["LESSON_PARTICIPATION"]}]
    assert ok(get(client, "r_adult"))["guardians"] == listed
    view = ok(get(client, "r_adult", "guardian_rp"))
    assert view["relationship"] == "guardian" and view["rider"]["age_band"] == "adult"
    _ada_pays(db, "guardian_rp")
    _ada_pays(db, "rider_rp")  # her own login accepts paying for herself; the guardian still pays part
    assert ok(get(client, "r_adult"))["guardians"] == listed
    assert ok(get(client, "r_adult", "guardian_rp"))["relationship"] == "guardian"
    db.billing_responsibilities.delete_one({"id": "br_guardian_rp"})
    assert ok(get(client, "r_adult"))["guardians"] == []
    assert get(client, "r_adult", "guardian_rp").status_code == 404
    assert ok(get(client, "r_adult", "rider_rp"))["relationship"] == "self"


def test_reading_writes_nothing_and_the_switch_hides_it(client, db, monkeypatch):
    before = {c: list(db[c].find({}, {"_id": 0})) for c in ("riders", "lessons", "guardian_links")}
    ok(get(client, "r_adult"))
    assert {c: list(db[c].find({}, {"_id": 0})) for c in before} == before
    monkeypatch.delenv("TRAINING_FEATURES")
    assert get(client, "r_adult").status_code == 404


def test_a_deleted_rider_is_gone_for_staff_too(client, db):
    db.riders.update_one({"id": "r_adult"}, {"$set": {"deleted_at": "2026-10-01T00:00:00+00:00"}})
    assert get(client, "r_adult").status_code == 404


@pytest.mark.parametrize("user", ["groom_rp", "ws_rp"])
def test_work_role_alone_gets_the_same_profile_refusal_for_local_absent_and_other_barn_riders(client, db, user):
    db.riders.insert_one({"id": "r_elsewhere", "barn_id": "barn_rp_other", "full_name": "Other barn rider"})
    replies = [get(client, rider, user) for rider in ("r_minor", "r_missing", "r_elsewhere")]
    assert [response.status_code for response in replies] == [404, 404, 404]
    assert all(response.json() == {"detail": "Rider not found"} for response in replies)


@pytest.mark.parametrize("user", ["admin_rp", "manager_rp", "trainer_rp", "owner_rp"])
def test_directory_staff_read_the_profile_with_only_their_permitted_fields(client, db, user):
    view = ok(get(client, "r_minor", user))
    assert view["relationship"] == "staff" and view["rider"]["id"] == "r_minor"
    if user == "owner_rp":
        assert {"birthdate", "minor_status_recorded"}.isdisjoint(view["rider"]) and "guardians" not in view
    else:
        assert view["rider"]["birthdate"] == "2011-05-05"
        assert view["guardians"] == [{"name": "Name guardian_rp", "consent": "granted", "scopes": ["LESSON_PARTICIPATION"]}]


def test_only_current_guardians_under_the_central_rule_are_listed(client, db):
    base = {"barn_id": BARN, "student_profile_id": "s_minor", "status": "active", "consent_status": "granted",
            "authority_scopes": ["EVENT_SIGNUP"]}
    for uid in ("g_exp", "g_sus", "g_dis", "g_rev", "g_other", "g_legacy", "g_gone"):
        db.users.insert_one({"id": uid, "full_name": f"Name {uid}", "role": "parent", "barn_id": BARN,
                             "account_status": "disabled" if uid == "g_gone" else "active"})
    db.guardian_links.insert_many([
        {**base, "id": "gl_exp", "guardian_user_id": "g_exp", "expires_at": "2020-01-01T00:00:00+00:00"},
        {**base, "id": "gl_sus", "guardian_user_id": "g_sus", "suspended": True},
        {**base, "id": "gl_dis", "guardian_user_id": "g_dis", "disputed": True},
        {**base, "id": "gl_rev", "guardian_user_id": "g_rev", "status": "revoked"},
        {**base, "id": "gl_other", "guardian_user_id": "g_other", "barn_id": "barn_rp_other"},
        {**{k: v for k, v in base.items() if k != "barn_id"}, "id": "gl_legacy", "guardian_user_id": "g_legacy",
         "migration_verified_barn_id": BARN},
        {**base, "id": "gl_gone", "guardian_user_id": "g_gone"}])
    names = [g["name"] for g in ok(get(client, "r_minor"))["guardians"]]
    assert names == ["Name guardian_rp", "Name g_legacy"]


def test_the_trainer_is_named_only_when_current_and_in_the_barn(client, db):
    db.users.update_one({"id": "trainer_rp"}, {"$set": {"account_status": "disabled"}})
    assert ok(get(client, "r_adult", "manager_rp"))["trainer"] is None
    db.users.insert_one({"id": "t_far", "full_name": "Far Trainer", "role": "trainer", "barn_id": "barn_rp_other", "account_status": "active"})
    db.riders.update_one({"id": "r_adult"}, {"$set": {"trainer_id": "t_far"}})
    assert ok(get(client, "r_adult", "manager_rp"))["trainer"] is None


def test_the_practice_count_is_this_riders_active_items_only(client, db):
    db.practice_items.insert_many([
        {"id": "p1", "create_request_id": "rq-p1", "barn_id": BARN, "rider_id": "r_adult", "status": "active"},
        {"id": "p2", "create_request_id": "rq-p2", "barn_id": BARN, "rider_id": "r_adult", "status": "archived"},
        {"id": "p3", "create_request_id": "rq-p3", "barn_id": BARN, "rider_id": "r_minor", "status": "active"},
        {"id": "p4", "create_request_id": "rq-p4", "barn_id": "barn_rp_other", "rider_id": "r_adult", "status": "active"}])
    assert ok(get(client, "r_adult", "rider_rp"))["practice"] == {"active_items": 1}


def test_what_was_ridden_counts_not_what_was_planned(client, db):
    db.lessons.update_one({"id": "l_recent"}, {"$set": {"actual_horse_id": "h5"}})
    db.lessons.insert_many([
        {"id": "l_noshow", "barn_id": BARN, "rider_id": "r_adult", "start_time": at(-2), "horse_id": "h6", "horse_name": "No Show",
         "attendance": "no_show"},
        {"id": "l_late", "barn_id": BARN, "rider_id": "r_adult", "start_time": at(-1), "horse_id": "h6", "horse_name": "No Show",
         "attendance": "late_cancel"},
        {"id": "l_future_done", "barn_id": BARN, "rider_id": "r_adult", "start_time": at(1), "horse_id": "h1", "completed": True}])
    view = ok(get(client, "r_adult"))
    ids = {x["id"]: x for x in view["horses"]}
    assert "h6" not in ids and ids["h5"]["name"] is None and ids["h1"]["lessons"] == 1
    assert view["lessons"]["recent"] == 2 and view["lessons"]["upcoming"] == 2


def test_the_next_start_time_carries_its_zone(client, db):
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": "America/Chicago"}})
    lessons_view = ok(get(client, "r_adult"))
    assert lessons_view["barn_timezone"] == "America/Chicago"
    assert datetime.fromisoformat(lessons_view["lessons"]["next_start_time"]).tzinfo is not None


def test_truncation_is_judged_on_what_was_fetched(client, db, monkeypatch):
    from core import rider_profile
    monkeypatch.setattr(rider_profile, "LESSON_LIMIT", 3)
    # The earliest fetched row is cancelled, so the rows kept number fewer than were fetched.
    db.lessons.insert_one({"id": "l_early_cancel", "barn_id": BARN, "rider_id": "r_adult", "start_time": at(-10), "cancelled": True})
    assert ok(get(client, "r_adult"))["lessons"]["truncated"] is True


@pytest.mark.parametrize("field,value", [("disabled", True), ("status", "suspended"), ("status", "deleted")])
def test_inactive_people_are_not_named(client, db, field, value):
    db.users.update_many({"id": {"$in": ["guardian_rp", "trainer_rp"]}}, {"$set": {field: value}})
    view = ok(get(client, "r_minor", "manager_rp"))
    assert view["guardians"] == [] and view["trainer"] is None


def test_an_archived_student_profile_is_not_a_ward(client, db):
    db.student_profiles.update_one({"id": "s_minor"}, {"$set": {"status": "archived"}})
    db.riders.update_one({"id": "r_minor"}, {"$set": {"minor_status": "adult", "account_user_id": "guardian_rp"}})
    assert get(client, "r_minor", "guardian_rp").status_code == 404



def test_a_trainer_record_without_name_or_status_fields_is_still_shown(client, db):
    db.users.update_one({"id": "trainer_rp"}, {"$unset": {"full_name": "", "account_status": "", "status": "", "disabled": ""}})
    assert ok(get(client, "r_adult", "manager_rp"))["trainer"] == {"name": None}

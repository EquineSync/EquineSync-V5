"""Recording a missing age (core/missing_ages): a manager withheld from a student isn't listed that student, and
recording that student's age answers as for a rider that isn't there. The guardian's list is unchanged, and the same
manager is still asked about every other rider. In-process, real app (the world of test_c47_switch_and_ages.py)."""
import pytest

from core import safeguarding
from test_c47_minor_sender_policy import BARN, _h, _seed
from test_c47_switch_and_ages import _unknown_riders

LIST = "/api/me/ages-to-record"
MISSING = (404, {"detail": "Rider not found"})


@pytest.fixture
def ages(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy_setup")
    db = isolated_app_database
    _seed(db, client)
    _unknown_riders(db)
    return client, db


def withhold(db, person, profile):
    """A row that withholds this person from the student."""
    db[safeguarding.REPORTS_COLLECTION].insert_one({
        "id": f"sg-{person}-{profile}", "barn_id": BARN, "student_profile_id": profile, "about_user_id": person,
        "guardian_notice_exception": True, "status": "open"})


def listed(client, who):
    shown = client.get(LIST, headers=_h(who))
    assert shown.status_code == 200, shown.text
    return {(i["kind"], i["target_id"], i["relation"]) for i in shown.json()["items"]}


def test_a_withheld_manager_isnt_listed_the_student_and_the_rest_stay(ages):
    client, db = ages
    before = listed(client, "c47_mgr")
    assert ("student_profile", "stu_unknown", "rider") in before
    withhold(db, "c47_mgr", "stu_unknown")
    assert listed(client, "c47_mgr") == before - {("student_profile", "stu_unknown", "rider")}
    assert listed(client, "c47_owner") == before                                     # everyone else as before
    assert ("student_profile", "stu_unknown", "guardian") in listed(client, "c47_parent")


def test_recording_the_withheld_students_age_answers_as_for_a_rider_that_isnt_there(ages):
    client, db = ages
    withhold(db, "c47_mgr", "stu_unknown")
    body = {"birthdate": "2012-06-01"}
    for target in ("stu_unknown", "stu_none"):
        refused = client.put(f"{LIST}/student_profile/{target}", headers=_h("c47_mgr"), json=body)
        assert (refused.status_code, refused.json()) == MISSING, refused.text
    assert not db.student_profiles.find_one({"id": "stu_unknown"}).get("birthdate")
    assert client.put(f"{LIST}/student_profile/stu_unknown", headers=_h("c47_owner"), json=body).status_code == 200


def test_a_withheld_login_whose_profile_is_kept_by_another_barn_is_refused_too(ages):
    client, db = ages
    # c47_far's rider row here names a profile another barn keeps, so its age is asked of the account itself.
    db.users.insert_one({"id": "c47_far", "email": "c47_far@example.test", "full_name": "Far", "role": "rider",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.student_profiles.insert_one({"id": "stu_far", "barn_id": "barn_elsewhere", "display_name": "Far"})
    db.riders.insert_one({"id": "row-far", "barn_id": BARN, "full_name": "Far", "user_id": "c47_far",
                          "student_profile_id": "stu_far"})
    assert ("account", "c47_far", "rider") in listed(client, "c47_mgr")
    withhold(db, "c47_mgr", "stu_far")
    assert ("account", "c47_far", "rider") not in listed(client, "c47_mgr")
    body = {"birthdate": "1999-02-03"}
    for target in ("c47_far", "c47_nobody"):
        refused = client.put(f"{LIST}/account/{target}", headers=_h("c47_mgr"), json=body)
        assert (refused.status_code, refused.json()) == MISSING, refused.text
    assert not db.users.find_one({"id": "c47_far"}).get("birthdate")
    assert client.put(f"{LIST}/account/c47_far", headers=_h("c47_owner"), json=body).status_code == 200


def test_a_withheld_manager_isnt_listed_the_students_login_less_profile(ages, monkeypatch):
    # With the under-13 switch on, a profile with no login is listed from the barn's profiles, not from a rider account.
    from test_under_13_guardian_profiles import _on, _profiles
    client, db = ages
    _on(monkeypatch)
    _profiles(db)
    profile = ("student_profile", "stu_nobody", "rider")
    assert profile in listed(client, "c47_mgr")
    withhold(db, "c47_mgr", "stu_nobody")
    assert profile not in listed(client, "c47_mgr")
    assert profile in listed(client, "c47_owner")                                    # everyone else as before

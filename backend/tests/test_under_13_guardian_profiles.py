"""An under-13 child inside their guardian's management (founder item 14, 9 Nov 2026).

Behind ``IDENTITY_FEATURES=under_13_guardian_profiles``, off. With it on:

- a linked guardian records any date under 18 on their child's profile;
- barn management and trainers record a date, or "under 13" with no date;
- an under-13 age may also go on a profile with a login (founder answer 13, 9 Nov 2026): that login stays
  guardian-only until a guardian is linked and is then locked (test_under_13_login_lock.py);
- a band may later be made exact by a date, and an under-13 written from a date ages with it to 13 to 17;
- a login is still never created for a rider under 13, and POST /student-profiles, which cannot link a
  guardian in the same step, still refuses a new under-13 profile.

Each write that changes has a switch-off case showing main's refusal and that nothing is written (the
"switch off" tests). The age prompt itself is behind ``COMMS_FEATURES=minor_sender_policy_setup`` as before.
In-process, real app."""
from __future__ import annotations

from _signup_fixtures import presented_versions

import pytest

from datetime import date

from core.minor_safety import (AGE_BASIS_BIRTHDATE, AGE_BASIS_FIELD, MINOR_STATUS_UNDER_13, UNDER_13_NO_ACCOUNT,
                               account_creation_decision, minor_status_for_student,
                               under_13_guardian_profiles_enabled)
from routes.student_guardians import UNDER_13_NEW_PROFILE
from test_c47_minor_sender_policy import BARN, _h, _seed

MAIN_PROFILE_REFUSAL = "EquineSync does not keep profiles for riders under 13. Ask the barn to review this rider's profile."
MAIN_CREATE_REFUSAL = "EquineSync does not create accounts or profiles for riders under 13."
KID_DATE = "2019-06-01"


@pytest.fixture(autouse=True)
def _prompt_open_switch_off(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy_setup")
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)


def _on(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "barn_staff_end, under_13_guardian_profiles")


def _profiles(db):
    """stu_child: no login, guardian c47_parent. stu_nobody: no login, no guardian. stu_login: a rider's login."""
    for sid, name in (("stu_child", "Child"), ("stu_nobody", "Nobody"), ("stu_login", "Loginkid")):
        db.student_profiles.insert_one({"id": sid, "barn_id": BARN, "display_name": name, "status": "draft",
                                        "created_at": "2026-09-01T00:00:00+00:00"})
    db.guardian_links.insert_one({"id": "gl-child", "guardian_user_id": "c47_parent", "student_profile_id": "stu_child",
                                  "barn_id": BARN, "status": "active"})
    db.guardian_links.insert_one({"id": "gl-login", "guardian_user_id": "c47_parent", "student_profile_id": "stu_login",
                                  "barn_id": BARN, "status": "active"})
    db.users.insert_one({"id": "c47_loginkid", "email": "c47_loginkid@example.test", "full_name": "Loginkid", "role": "rider",
                         "barn_id": BARN, "student_profile_id": "stu_login", "email_verified": True,
                         "account_status": "active", "role_status": "active"})


def _age(db, sid):
    row = db.student_profiles.find_one({"id": sid})
    return row.get("birthdate"), row.get("minor_status")


def _put_date(client, who, sid, birthdate=KID_DATE):
    return client.put(f"/api/me/ages-to-record/student_profile/{sid}", headers=_h(who), json={"birthdate": birthdate})


def _put_band(client, who, sid, kind="student_profile"):
    return client.put(f"/api/me/ages-to-record/{kind}/{sid}/under-13", headers=_h(who))


# ------------------------------------------------------------------ the switch

def test_the_switch_reads_identity_features_by_name():
    assert under_13_guardian_profiles_enabled({}) is False
    assert under_13_guardian_profiles_enabled({"IDENTITY_FEATURES": "adulthood_transition"}) is False
    assert under_13_guardian_profiles_enabled({"IDENTITY_FEATURES": "adulthood_transition, Under_13_Guardian_Profiles"})


def test_switch_off_a_login_is_refused_in_main_s_words(monkeypatch):
    gate = account_creation_decision(MINOR_STATUS_UNDER_13)
    assert gate["decision"] == "block" and gate["message"] == MAIN_CREATE_REFUSAL


def test_switch_on_a_login_is_still_refused_and_only_the_words_change(monkeypatch):
    _on(monkeypatch)
    gate = account_creation_decision(MINOR_STATUS_UNDER_13)
    assert gate["decision"] == "block" and gate["reason_code"] == "blocked_under_13"
    assert gate["message"] == UNDER_13_NO_ACCOUNT


# --------------------------------------------------- a guardian records a date

def test_switch_off_a_guardian_s_under_13_date_is_refused_as_on_main(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    _profiles(db)
    listed = client.get("/api/me/ages-to-record", headers=_h("c47_parent")).json()["items"]
    assert "can_record_under_13" not in str(listed)                   # the list reads as on main
    refused = _put_date(client, "c47_parent", "stu_child")
    assert refused.status_code == 422 and refused.json()["detail"] == MAIN_PROFILE_REFUSAL
    assert _age(db, "stu_child") == (None, None)


def test_switch_on_a_guardian_records_their_child_s_under_13_date(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _profiles(db)
    listed = {i["target_id"]: i for i in client.get("/api/me/ages-to-record", headers=_h("c47_parent")).json()["items"]}
    assert listed["stu_child"]["can_record_under_13"] is True
    assert listed["stu_login"]["can_record_under_13"] is True         # a login of its own no longer stops it (answer 13)
    saved = _put_date(client, "c47_parent", "stu_child")
    assert saved.status_code == 200, saved.text
    assert saved.json() == {"ok": True, "minor_status": MINOR_STATUS_UNDER_13}
    assert _age(db, "stu_child") == (KID_DATE, MINOR_STATUS_UNDER_13)
    row = db.audit_log.find_one({"action": "account.birthdate_recorded", "resource_id": "stu_child"}, {"_id": 0})
    assert row["metadata"] == {"minor_status": MINOR_STATUS_UNDER_13, "source": "guardian_entry"}
    assert KID_DATE not in str(row)
    assert "stu_child" not in {i["target_id"] for i in client.get("/api/me/ages-to-record", headers=_h("c47_parent")).json()["items"]}


def test_switch_on_a_13_to_17_date_is_recorded_as_before(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _profiles(db)
    assert _put_date(client, "c47_parent", "stu_child", "2011-01-01").json()["minor_status"] == "minor_13_to_17"


# ------------------------------------------- management and trainers, the band

def test_switch_off_the_band_route_is_not_there(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    _profiles(db)
    assert _put_band(client, "c47_trainer", "stu_nobody").status_code == 404
    assert _age(db, "stu_nobody") == (None, None)


@pytest.mark.parametrize("who", ["c47_trainer", "c47_mgr", "c47_owner"])
def test_switch_on_management_and_trainers_record_under_13_before_any_guardian(client, isolated_app_database, monkeypatch, who):
    """Lead, 9 Nov: allowed before a guardian is linked; the profile is guardian-only everywhere, so nothing goes out."""
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _profiles(db)
    saved = _put_band(client, who, "stu_nobody")
    assert saved.status_code == 200, saved.text
    assert _age(db, "stu_nobody") == (None, MINOR_STATUS_UNDER_13)
    row = db.audit_log.find_one({"action": "account.birthdate_recorded", "resource_id": "stu_nobody"}, {"_id": 0})
    assert row["metadata"] == {"minor_status": MINOR_STATUS_UNDER_13, "source": "barn_staff_entry"}
    assert _put_band(client, who, "stu_nobody").status_code == 409   # a recorded age is not replaced here


def test_switch_on_a_trainer_records_an_under_13_date_too(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _profiles(db)
    assert _put_date(client, "c47_trainer", "stu_nobody").status_code == 200
    assert _age(db, "stu_nobody") == (KID_DATE, MINOR_STATUS_UNDER_13)


def test_switch_on_a_guardian_may_use_the_band_and_a_groom_or_another_barn_may_not(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _profiles(db)
    assert _put_band(client, "c47_groom", "stu_nobody").status_code == 404
    assert _put_band(client, "c47_parent", "stu_nobody").status_code == 404   # not their child
    db.student_profiles.update_one({"id": "stu_nobody"}, {"$set": {"barn_id": "other_barn"}})
    assert _put_band(client, "c47_trainer", "stu_nobody").status_code == 404
    assert _age(db, "stu_nobody") == (None, None)
    assert _put_band(client, "c47_parent", "stu_child").status_code == 200
    assert _age(db, "stu_child") == (None, MINOR_STATUS_UNDER_13)


def test_switch_on_the_band_is_for_a_profile_only(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    db.users.insert_one({"id": "c47_new", "email": "c47_new@example.test", "full_name": "New", "role": "rider",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    refused = _put_band(client, "c47_mgr", "c47_new", kind="account")
    assert refused.status_code == 422
    assert db.users.find_one({"id": "c47_new"}).get("minor_status") is None


# ------------------------------------- a profile with a login (founder answer 13, 9 Nov 2026)

@pytest.mark.parametrize("by_band", [False, True])
def test_switch_on_a_profile_with_its_own_login_takes_an_under_13_age(client, isolated_app_database, monkeypatch, by_band):
    """Answer 13: an existing login whose age is under 13 stays a login, guardian-only and locked once a guardian is
    linked; its profile records the age like any other."""
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _profiles(db)
    saved = _put_band(client, "c47_trainer", "stu_login") if by_band else _put_date(client, "c47_trainer", "stu_login")
    assert saved.status_code == 200, saved.text
    assert _age(db, "stu_login") == ((None if by_band else KID_DATE), MINOR_STATUS_UNDER_13)


def test_switch_on_an_under_13_age_is_copied_to_a_linked_account_that_says_unknown(client, isolated_app_database, monkeypatch):
    """Only the age reaches the account (lead, 9 Nov 2026), with the basis that lets it age, and the audit row
    counts the accounts it reached."""
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _profiles(db)
    db.users.update_one({"id": "c47_loginkid"}, {"$set": {"minor_status": "unknown"}})
    before = db.users.find_one({"id": "c47_loginkid"}, {"_id": 0})
    assert _put_date(client, "c47_trainer", "stu_login").status_code == 200
    after = db.users.find_one({"id": "c47_loginkid"}, {"_id": 0})
    assert (after["birthdate"], after["minor_status"], after[AGE_BASIS_FIELD]) == (KID_DATE, MINOR_STATUS_UNDER_13, AGE_BASIS_BIRTHDATE)
    assert {k: v for k, v in after.items() if k not in ("birthdate", "minor_status", AGE_BASIS_FIELD)} == \
        {k: v for k, v in before.items() if k not in ("birthdate", "minor_status")}
    row = db.audit_log.find_one({"action": "account.birthdate_recorded", "resource_id": "stu_login"}, {"_id": 0})
    assert row["metadata"] == {"minor_status": MINOR_STATUS_UNDER_13, "source": "barn_staff_entry", "accounts_filled": 1}


def test_switch_on_a_login_through_a_linked_rider_row_does_not_stop_the_band(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _profiles(db)
    db.users.insert_one({"id": "c47_rowkid", "email": "c47_rowkid@example.test", "full_name": "Rowkid", "role": "rider",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.riders.insert_one({"id": "row-kid", "barn_id": BARN, "full_name": "Child", "user_id": "c47_rowkid",
                          "student_profile_id": "stu_child"})
    assert _put_band(client, "c47_parent", "stu_child").status_code == 200
    assert _age(db, "stu_child") == (None, MINOR_STATUS_UNDER_13)


# ------------------------------------------------- creating a profile or a login

def test_switch_off_a_new_under_13_profile_is_refused_as_on_main(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    refused = client.post("/api/student-profiles", headers=_h("c47_trainer"), json={"display_name": "Kid", "birthdate": KID_DATE})
    assert refused.status_code == 422 and refused.json()["detail"] == MAIN_CREATE_REFUSAL
    assert db.student_profiles.count_documents({"display_name": "Kid"}) == 0


@pytest.mark.parametrize("body", [{"birthdate": KID_DATE}, {"minor_status": "under_13"}])
def test_switch_off_a_new_under_13_profile_by_date_or_status_is_refused(client, isolated_app_database, body):
    db = isolated_app_database
    _seed(db, client)
    refused = client.post("/api/student-profiles", headers=_h("c47_trainer"), json={"display_name": "Kid", **body})
    assert refused.status_code == 422 and refused.json()["detail"] == MAIN_CREATE_REFUSAL
    assert db.student_profiles.count_documents({"display_name": "Kid"}) == 0


@pytest.mark.parametrize("body", [{"birthdate": KID_DATE}, {"minor_status": "under_13"}])
def test_switch_on_a_new_under_13_profile_still_needs_a_guardian_this_route_cannot_link(client, isolated_app_database, monkeypatch, body):
    """Lead, 9 Nov: a new under-13 profile needs a guardian link in the same step; this route cannot make one."""
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    refused = client.post("/api/student-profiles", headers=_h("c47_trainer"), json={"display_name": "Kid", **body})
    assert refused.status_code == 422 and refused.json()["detail"] == UNDER_13_NEW_PROFILE
    assert db.student_profiles.count_documents({"display_name": "Kid"}) == 0


def test_switch_on_an_under_13_profile_is_never_given_a_login(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _profiles(db)
    assert _put_band(client, "c47_trainer", "stu_child").status_code == 200
    refused = client.post("/api/student-profiles/stu_child/issue-login", headers=_h("c47_trainer"), json={
        "email": "child@example.com", "password": "longenough1", "scope_reference": "ref-1"})
    assert refused.status_code == 422 and refused.json()["detail"] == UNDER_13_NO_ACCOUNT
    assert db.users.find_one({"email": "child@example.com"}) is None
    assert db.student_profiles.find_one({"id": "stu_child"}).get("linked_user_id") is None


# ------------------------------------------------- switch off: every changed write

@pytest.mark.parametrize("who,sid", [("c47_parent", "stu_child"), ("c47_trainer", "stu_nobody"), ("c47_mgr", "stu_nobody"),
                                     ("c47_parent", "stu_login"), ("c47_trainer", "stu_login")])
def test_switch_off_an_under_13_date_is_refused_in_main_s_words_whoever_records_it(client, isolated_app_database, who, sid):
    db = isolated_app_database
    _seed(db, client)
    _profiles(db)
    refused = _put_date(client, who, sid)
    assert refused.status_code == 422 and refused.json()["detail"] == MAIN_PROFILE_REFUSAL
    assert _age(db, sid) == (None, None)
    assert db.student_profiles.find_one({"id": sid}).get(AGE_BASIS_FIELD) is None


def test_switch_off_the_list_has_no_new_items_or_keys(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    _profiles(db)
    listed = client.get("/api/me/ages-to-record", headers=_h("c47_trainer")).json()["items"]
    assert [(i["kind"], i["target_id"]) for i in listed] == [("student_profile", "stu_login")]   # via the rider account
    assert "can_record_under_13" not in str(listed) and "under_13_without_date" not in str(listed)


# ------------------------------------------- review: the barn sees a login-less profile

def test_switch_on_management_and_trainers_are_listed_the_barn_s_login_less_profiles(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _profiles(db)
    listed = {i["target_id"]: i for i in client.get("/api/me/ages-to-record", headers=_h("c47_trainer")).json()["items"]}
    assert listed["stu_child"]["has_guardian"] is True and listed["stu_child"]["can_record_under_13"] is True
    assert listed["stu_nobody"]["has_guardian"] is False and listed["stu_nobody"]["user_id"] is None
    assert "stu_child" not in {i["target_id"] for i in client.get("/api/me/ages-to-record", headers=_h("c47_groom")).json()["items"]}
    db.student_profiles.update_one({"id": "stu_child"}, {"$set": {"status": "archived"}})
    assert "stu_child" not in {i["target_id"] for i in client.get("/api/me/ages-to-record", headers=_h("c47_trainer")).json()["items"]}
    db.student_profiles.update_one({"id": "stu_nobody"}, {"$set": {"barn_id": "other_barn"}})
    assert "stu_nobody" not in {i["target_id"] for i in client.get("/api/me/ages-to-record", headers=_h("c47_trainer")).json()["items"]}


# ------------------------------------------- review: a band can be made exact by a date

def test_switch_on_a_guardian_adds_the_date_to_a_trainer_s_band(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _profiles(db)
    assert _put_band(client, "c47_trainer", "stu_child").status_code == 200
    asked = {i["target_id"]: i for i in client.get("/api/me/ages-to-record", headers=_h("c47_parent")).json()["items"]}
    assert asked["stu_child"]["under_13_without_date"] is True
    assert asked["stu_child"]["can_record_under_13"] is False                   # only a date can be added now
    assert _put_band(client, "c47_parent", "stu_child").status_code == 409          # a band never replaces a band
    saved = _put_date(client, "c47_parent", "stu_child", "2012-03-04")              # 14 today: the date decides
    assert saved.status_code == 200 and saved.json()["minor_status"] == "minor_13_to_17"
    assert _age(db, "stu_child") == ("2012-03-04", "minor_13_to_17")
    assert _put_date(client, "c47_parent", "stu_child", "2013-01-01").status_code == 409   # a date is never replaced here
    assert "stu_child" not in {i["target_id"] for i in client.get("/api/me/ages-to-record", headers=_h("c47_parent")).json()["items"]}


# ------------------------------------------- review: an under-13 from a date ages with it

def test_an_under_13_written_from_a_date_is_13_to_17_once_the_date_says_so_and_never_adult_here():
    row = {"birthdate": "2014-01-01", "minor_status": MINOR_STATUS_UNDER_13, AGE_BASIS_FIELD: AGE_BASIS_BIRTHDATE}
    assert minor_status_for_student(row, as_of=date(2026, 12, 31)) == MINOR_STATUS_UNDER_13
    assert minor_status_for_student(row, as_of=date(2027, 1, 1)) == "minor_13_to_17"
    assert minor_status_for_student(row, as_of=date(2033, 6, 1)) == "minor_13_to_17"   # the adulthood case decides 18
    typed = {"birthdate": "2014-01-01", "minor_status": MINOR_STATUS_UNDER_13}           # typed or imported: stricter stands
    assert minor_status_for_student(typed, as_of=date(2027, 6, 1)) == MINOR_STATUS_UNDER_13


def test_switch_on_a_recorded_under_13_date_is_marked_as_coming_from_the_date(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _profiles(db)
    assert _put_date(client, "c47_parent", "stu_child").status_code == 200
    assert _put_band(client, "c47_trainer", "stu_nobody").status_code == 200
    assert db.student_profiles.find_one({"id": "stu_child"})[AGE_BASIS_FIELD] == AGE_BASIS_BIRTHDATE
    assert AGE_BASIS_FIELD not in db.student_profiles.find_one({"id": "stu_nobody"})   # a band has no date to age with


@pytest.mark.parametrize("switch", [False, True])
def test_issue_login_reads_the_aged_status_only_with_the_switch_on(client, isolated_app_database, monkeypatch, switch):
    """A child recorded at 12 who is now 14: main reads the stored under 13 and refuses; with the switch on the
    gate sees 13 to 17 and goes on to the guardian-consent check (refused there: no consent was granted)."""
    if switch:
        _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _profiles(db)
    db.student_profiles.update_one({"id": "stu_child"}, {"$set": {
        "birthdate": "2012-03-04", "minor_status": MINOR_STATUS_UNDER_13, AGE_BASIS_FIELD: AGE_BASIS_BIRTHDATE}})
    resp = client.post("/api/student-profiles/stu_child/issue-login", headers=_h("c47_trainer"), json={
        "email": "child@example.com", "password": "longenough1", "scope_reference": "ref-1"})
    if switch:
        assert resp.status_code == 403 and resp.json()["detail"]["code"] == "STUDENT_WORKFLOW_BLOCKED", resp.text
    else:
        assert resp.status_code == 422 and resp.json()["detail"] == MAIN_CREATE_REFUSAL, resp.text
    assert db.users.find_one({"email": "child@example.com"}) is None


# ------------------------------------------- review: recording and issuing a login cannot both land

def test_switch_on_an_under_13_is_written_even_when_a_login_is_linked_meanwhile(client, isolated_app_database, monkeypatch):
    """Answer 13: a login on an under-13 profile is allowed (and locked once a guardian is linked), so the write no
    longer requires the profile's login fields to be empty."""
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _profiles(db)
    db.student_profiles.update_one({"id": "stu_nobody"}, {"$set": {"linked_user_id": "being-issued"}})  # no users row yet
    assert _put_band(client, "c47_trainer", "stu_nobody").status_code == 200
    assert _age(db, "stu_nobody") == (None, MINOR_STATUS_UNDER_13)


def test_switch_on_issue_login_claims_the_profile_on_the_age_it_read(client, isolated_app_database, monkeypatch):
    """An under-13 recorded between issue-login's read and its write: the claim fails and no account is made."""
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _profiles(db)
    db.student_profiles.update_one({"id": "stu_nobody"}, {"$set": {"birthdate": "2011-01-01", "minor_status": "minor_13_to_17"}})
    db.guardian_links.insert_one({"id": "claim-guardian", "barn_id": BARN, "student_profile_id": "stu_nobody",
                                  "guardian_user_id": "c47_parent", "status": "active", "authority_scopes": ["ACCOUNT_CREATION"]})
    db.guardian_workflow_consents.insert_one({"id": "claim-consent", "barn_id": BARN, "student_profile_id": "stu_nobody",
        "guardian_user_id": "c47_parent", "workflow": "account_creation", "scope_reference": "ref-1",
        "policy_version": "v1", "status": "granted"})
    signed = client.post("/api/student-profiles/stu_nobody/account-agreements/claim-consent", headers=_h("c47_parent"),
                         json={**presented_versions(), "accept_terms": True, "accept_privacy": True})
    assert signed.status_code == 200, signed.text
    from routes import student_guardians as sg
    real = sg.account_creation_decision

    def recorded_meanwhile(status):
        db.student_profiles.update_one({"id": "stu_nobody"}, {"$set": {"minor_status": MINOR_STATUS_UNDER_13}})
        return real(status)

    monkeypatch.setattr(sg, "account_creation_decision", recorded_meanwhile)
    resp = client.post("/api/student-profiles/stu_nobody/issue-login", headers=_h("c47_trainer"), json={
        "email": "teen@example.com", "password": "longenough1", "scope_reference": "ref-1"})
    assert resp.status_code == 409 and resp.json()["detail"] == "This rider's record changed. Review it and try again."
    assert db.users.find_one({"email": "teen@example.com"}) is None
    assert db.student_profiles.find_one({"id": "stu_nobody"}).get("linked_user_id") is None

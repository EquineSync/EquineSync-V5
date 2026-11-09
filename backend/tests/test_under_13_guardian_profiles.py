"""An under-13 child inside their guardian's management (founder item 14, 9 Nov 2026).

Behind ``IDENTITY_FEATURES=under_13_guardian_profiles``, off. With it on:

- a linked guardian records any date under 18 on their child's profile;
- barn management and trainers record a date, or "under 13" with no date;
- an under-13 age goes only on a profile with no login of its own (open founder item 14l keeps main's
  behaviour for a login whose age turns out under 13);
- a login is still never created for a rider under 13, and POST /student-profiles, which cannot link a
  guardian in the same step, still refuses a new under-13 profile.

Every switch-on case has a switch-off twin showing main's behaviour. The age prompt itself is behind
``COMMS_FEATURES=minor_sender_policy_setup`` as before. In-process, real app."""
from __future__ import annotations

import pytest

from core.minor_safety import (MINOR_STATUS_UNDER_13, UNDER_13_NO_ACCOUNT, account_creation_decision,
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
    assert listed["stu_login"]["can_record_under_13"] is False        # a login of its own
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


# --------------------------------------------------- a profile with a login (14l)

@pytest.mark.parametrize("by_band", [False, True])
def test_switch_on_a_profile_with_its_own_login_is_not_marked_under_13(client, isolated_app_database, monkeypatch, by_band):
    """Founder item 14l is open; main's behaviour stands: nothing is written, the login's age stays unknown."""
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _profiles(db)
    for who in ("c47_parent", "c47_trainer"):
        refused = _put_band(client, who, "stu_login") if by_band else _put_date(client, who, "stu_login")
        assert refused.status_code == 422 and "login of their own" in refused.json()["detail"]
    assert _age(db, "stu_login") == (None, None)
    assert db.users.find_one({"id": "c47_loginkid"}).get("minor_status") is None


def test_switch_on_a_login_through_a_linked_rider_row_counts_too(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _profiles(db)
    db.users.insert_one({"id": "c47_rowkid", "email": "c47_rowkid@example.test", "full_name": "Rowkid", "role": "rider",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.riders.insert_one({"id": "row-kid", "barn_id": BARN, "full_name": "Child", "user_id": "c47_rowkid",
                          "student_profile_id": "stu_child"})
    assert _put_band(client, "c47_parent", "stu_child").status_code == 422
    assert _age(db, "stu_child") == (None, None)


# ------------------------------------------------- creating a profile or a login

def test_switch_off_a_new_under_13_profile_is_refused_as_on_main(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    refused = client.post("/api/student-profiles", headers=_h("c47_trainer"), json={"display_name": "Kid", "birthdate": KID_DATE})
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

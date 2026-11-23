"""A date of birth on every sign-up path (founder, 9 Nov 2026 19:29:22Z): IDENTITY_FEATURES=birthdate_required.

Founder: "To deal with the recorded age issue- let's have birthdays be included and required during sign up path."

With the switch on:
- public sign-up (/auth/signup, any profile type), /auth/register and accepting an invitation as a new account refuse
  an account without a date of birth, and store it where every age reader looks (birthdate, minor_status);
- the founder's 6 Sep age rule applies to every role: under 13 and 13 to 17 cannot self-register;
- a child's own login (issue-login) needs the profile's date, not only a band;
- an existing account with no age is asked at sign-in (/auth/me needs_birthdate + birthdate_required) and records it
  once (POST /me/birthdate), for every role.
Each has a switch-off case showing main's behaviour. The clock is pinned (minor_safety._today_utc), never now().
In-process, real app."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import pytest

from _signup_fixtures import presented_versions, signup_fields
from core import signup_birthdate
from core.auth import create_token, hash_pwd
from routes.invites import hash_token
from test_c47_minor_sender_policy import BARN, _h, _seed

ADULT, TEEN, CHILD = "1985-03-04", "2011-06-01", "2018-05-01"   # on 9 Nov 2026: 41, 15, 8
PASSWORD = "longenough1"


@pytest.fixture(autouse=True)
def _switch_off_and_a_fixed_day(monkeypatch):
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    from core import minor_safety
    monkeypatch.setattr(minor_safety, "_today_utc", lambda: date(2026, 11, 9))


def _on(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "barn_staff_end, birthdate_required")


def _signup(client, email="owner@example.com", **extra):
    body = {"email": email, "password": PASSWORD, "full_name": "Owner", "role": "horse_owner",
            **signup_fields("horse_owner"), **extra}
    return client.post("/api/auth/signup", json=body)


# ------------------------------------------------------------------ the switch

def test_the_switch_reads_identity_features_by_name():
    from core import signup_birthdate
    assert signup_birthdate.enabled({}) is False
    assert signup_birthdate.enabled({"IDENTITY_FEATURES": "under_13_guardian_profiles"}) is False
    assert signup_birthdate.enabled({"IDENTITY_FEATURES": "x, Birthdate_Required"}) is True


@pytest.mark.parametrize("switch", [False, True])
def test_the_sign_up_page_learns_the_switch_from_the_catalog(client, monkeypatch, switch):
    if switch:
        _on(monkeypatch)
    assert client.get("/api/auth/signup/profile-types").json()["birthdate_required"] is switch


# ------------------------------------------------------------------ public sign-up

def test_switch_off_an_owner_signs_up_without_a_date_as_on_main(client, isolated_app_database):
    resp = _signup(client)
    assert resp.status_code in (200, 201), resp.text
    row = isolated_app_database.users.find_one({"email": "owner@example.com"})
    assert row.get("birthdate") is None and row.get("minor_status") is None


def test_switch_on_an_owner_without_a_date_is_refused_and_nothing_is_created(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    resp = _signup(client)
    assert resp.status_code == 422 and "birthdate" in resp.json()["detail"]["missing"], resp.text
    assert isolated_app_database.users.find_one({"email": "owner@example.com"}) is None


def test_switch_on_an_adult_owner_s_date_is_stored_where_every_age_reader_looks(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    resp = _signup(client, birthdate=ADULT)
    assert resp.status_code in (200, 201), resp.text
    row = isolated_app_database.users.find_one({"email": "owner@example.com"})
    assert (row["birthdate"], row["minor_status"]) == (ADULT, "adult")


@pytest.mark.parametrize("birthdate,code", [(TEEN, "GUARDIAN_MUST_INITIATE"), (CHILD, "BLOCKED_UNDER_13")], ids=["teen", "child"])
def test_switch_on_an_owner_under_18_cannot_self_register(client, isolated_app_database, monkeypatch, birthdate, code):
    _on(monkeypatch)
    resp = _signup(client, birthdate=birthdate)
    assert resp.status_code == 403, resp.text
    detail = resp.json()["detail"]
    assert detail["code"].upper() == code
    # Lead, 9 Nov 2026: the refusal names who can act, and where; never a dead end.
    assert detail["message"] in (signup_birthdate.TEEN_REFUSAL, signup_birthdate.CHILD_REFUSAL)
    assert "parent or guardian signs up" in detail["message"]
    assert detail["next"] == signup_birthdate.GUARDIAN_SIGNUP
    assert isolated_app_database.users.find_one({"email": "owner@example.com"}) is None


def test_switch_on_a_date_that_is_not_a_date_is_refused(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    assert _signup(client, birthdate="not-a-date").status_code == 422
    assert isolated_app_database.users.find_one({"email": "owner@example.com"}) is None


@pytest.mark.parametrize("switch", [False, True])
def test_register_asks_for_the_date_only_with_the_switch_on(client, isolated_app_database, monkeypatch, switch):
    if switch:
        _on(monkeypatch)
    body = {"email": "reg@example.com", "password": PASSWORD, "full_name": "Reg"}
    without = client.post("/api/auth/register", json={**presented_versions(), **body, "accept_terms": True, "accept_privacy": True})
    if switch:
        assert without.status_code == 422, without.text
        assert isolated_app_database.users.find_one({"email": "reg@example.com"}) is None
        assert client.post("/api/auth/register", json={**presented_versions(), "accept_terms": True, "accept_privacy": True, **body, "birthdate": TEEN}).status_code == 403
        made = client.post("/api/auth/register", json={**presented_versions(), "accept_terms": True, "accept_privacy": True, **body, "birthdate": ADULT})
        assert made.status_code in (200, 201), made.text
        row = isolated_app_database.users.find_one({"email": "reg@example.com"})
        assert (row["birthdate"], row["minor_status"]) == (ADULT, "adult")
    else:
        assert without.status_code in (200, 201), without.text
        assert isolated_app_database.users.find_one({"email": "reg@example.com"}).get("birthdate") is None


# ------------------------------------------------------------------ accepting an invitation

def _invite(db, email, role="horse_owner"):
    token = uuid4().hex
    db.invites.insert_one({"id": f"inv_{uuid4().hex[:8]}", "token_hash": hash_token(token), "email": email,
                           "full_name": "Invited", "role": role, "barn_id": BARN, "status": "pending",
                           "invited_by_id": "c47_admin", "invited_by": "Admin",
                           "expires_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()})
    return token


@pytest.mark.parametrize("switch", [False, True])
def test_the_invite_page_learns_the_switch(client, isolated_app_database, monkeypatch, switch):
    if switch:
        _on(monkeypatch)
    _seed(isolated_app_database, client)
    token = _invite(isolated_app_database, "new@example.com")
    assert client.get(f"/api/invites/verify?token={token}").json()["birthdate_required"] is switch


def test_switch_off_a_new_owner_accepts_without_a_date_as_on_main(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    token = _invite(db, "new@example.com")
    resp = client.post("/api/invites/accept", json={**presented_versions(), "accept_terms": True, "accept_privacy": True, "token": token, "password": PASSWORD})
    assert resp.status_code == 200, resp.text
    assert db.users.find_one({"email": "new@example.com"}).get("birthdate") is None


def test_switch_on_a_new_account_of_any_role_gives_its_date_when_accepting(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    token = _invite(db, "new@example.com")
    refused = client.post("/api/invites/accept", json={**presented_versions(), "accept_terms": True, "accept_privacy": True, "token": token, "password": PASSWORD})
    assert refused.status_code == 422, refused.text
    assert db.users.find_one({"email": "new@example.com"}) is None
    assert db.invites.find_one({"token_hash": hash_token(token)})["status"] == "pending"
    teen = client.post("/api/invites/accept", json={**presented_versions(), "accept_terms": True, "accept_privacy": True, "token": token, "password": PASSWORD, "birthdate": TEEN})
    assert teen.status_code == 403 and db.users.find_one({"email": "new@example.com"}) is None
    made = client.post("/api/invites/accept", json={**presented_versions(), "accept_terms": True, "accept_privacy": True, "token": token, "password": PASSWORD, "birthdate": ADULT})
    assert made.status_code == 200, made.text
    row = db.users.find_one({"email": "new@example.com"})
    assert (row["birthdate"], row["minor_status"]) == (ADULT, "adult")


def test_switch_on_an_existing_account_with_no_age_may_accept_and_is_asked_at_sign_in(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    db.users.insert_one({"id": "old_owner", "email": "old@example.com", "full_name": "Old", "role": "horse_owner",
                         "barn_id": BARN, "password_hash": hash_pwd(PASSWORD), "email_verified": True,
                         "account_status": "active", "role_status": "active"})
    token = _invite(db, "old@example.com")
    assert client.get(f"/api/invites/verify?token={token}").json()["birthdate_required"] is False   # no new account
    resp = client.post("/api/invites/accept", json={**presented_versions(), "accept_terms": True, "accept_privacy": True, "token": token, "password": PASSWORD, "birthdate": TEEN})
    assert resp.status_code == 200, resp.text                                 # a date sent anyway is not a sign-up
    assert db.users.find_one({"id": "old_owner"}).get("birthdate") is None   # asked at sign-in instead


# ------------------------------------------------------------------ a child's own login

@pytest.mark.parametrize("switch", [False, True])
def test_a_child_s_login_needs_the_profile_s_date_only_with_the_switch_on(client, isolated_app_database, monkeypatch, switch):
    """A profile holding only the 13 to 17 band: main goes on to the guardian-consent check (refused there, no consent
    granted); with the switch on the date is asked for first."""
    if switch:
        _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    db.student_profiles.insert_one({"id": "stu_band", "barn_id": BARN, "display_name": "Band", "status": "draft",
                                    "minor_status": "minor_13_to_17", "created_at": "2026-09-01T00:00:00+00:00"})
    resp = client.post("/api/student-profiles/stu_band/issue-login", headers=_h("c47_trainer"), json={
        "email": "band@example.com", "password": PASSWORD, "scope_reference": "ref-1"})
    if switch:
        assert (resp.status_code, resp.json()["detail"]) == (422, "Record this rider's date of birth before giving them a login.")
    else:
        assert resp.status_code == 403 and resp.json()["detail"]["code"] == "STUDENT_WORKFLOW_BLOCKED", resp.text
    assert db.users.find_one({"email": "band@example.com"}) is None


# ------------------------------------------------------------------ existing accounts at sign-in

def _trainer_with_no_age(db):
    db.users.insert_one({"id": "t_noage", "email": "t@example.com", "full_name": "T", "role": "trainer",
                         "barn_id": BARN, "password_hash": hash_pwd(PASSWORD), "email_verified": True,
                         "account_status": "active", "role_status": "active"})
    return {"Authorization": f"Bearer {create_token('t_noage', 'trainer', BARN)}"}


def test_switch_off_only_a_rider_is_asked_as_on_main(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    headers = _trainer_with_no_age(db)
    me = client.get("/api/auth/me", headers=headers).json()
    assert "needs_birthdate" not in me and "birthdate_required" not in me
    assert client.post("/api/me/birthdate", headers=headers, json={"birthdate": ADULT}).status_code == 409


def test_switch_on_any_account_with_no_age_must_give_it_once(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    headers = _trainer_with_no_age(db)
    me = client.get("/api/auth/me", headers=headers).json()
    assert me["needs_birthdate"] is True and me["birthdate_required"] is True
    saved = client.post("/api/me/birthdate", headers=headers, json={"birthdate": ADULT})
    assert saved.status_code == 200 and saved.json()["minor_status"] == "adult", saved.text
    assert "birthdate_required" not in client.get("/api/auth/me", headers=headers).json()
    again = client.post("/api/me/birthdate", headers=headers, json={"birthdate": "1990-01-01"})
    assert again.status_code == 409                                    # a recorded age is never replaced here
    assert again.json()["detail"].startswith("Your date of birth is already on record and can't be changed here.")
    assert "support@equine-sync.com" in again.json()["detail"]                 # names who can fix a wrong date
    assert db.users.find_one({"id": "t_noage"})["birthdate"] == ADULT


def test_switch_on_an_account_holding_an_age_or_a_barn_record_is_not_asked(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    # c47_mgr holds an adult age; c47_teen's age is held by its barn record (stu_teen).
    assert "birthdate_required" not in client.get("/api/auth/me", headers=_h("c47_mgr")).json()
    db.users.update_one({"id": "c47_teen"}, {"$unset": {"birthdate": "", "minor_status": ""}})
    assert "birthdate_required" not in client.get("/api/auth/me", headers=_h("c47_teen")).json()


def test_the_sign_up_page_shows_the_same_words_and_next_step_the_server_sends():
    import pathlib
    import re
    src = (pathlib.Path(__file__).resolve().parents[2] / "frontend" / "src" / "lib" / "signupBirthdate.js").read_text()
    def const(name):
        return re.search(rf'export const {name} = "([^"]*)";', src).group(1)
    assert const("TEEN_REFUSAL") == signup_birthdate.TEEN_REFUSAL
    assert const("CHILD_REFUSAL") == signup_birthdate.CHILD_REFUSAL
    assert f'label: "{signup_birthdate.GUARDIAN_SIGNUP["label"]}"' in src
    assert f'path: "{signup_birthdate.GUARDIAN_SIGNUP["path"]}"' in src
    # The guardian path it points to is a real public profile type for a parent.
    from core import signup_profile_types
    guardian = signup_profile_types.get("parent_guardian_of_rider")
    assert guardian is not None and guardian.role == "parent"


def test_switch_on_a_band_only_profile_takes_its_date_and_then_may_be_given_a_login(client, isolated_app_database, monkeypatch):
    """issue-login asks for the profile's date first; the barn can now record it on a band-only profile (the band
    made exact by the date), and issue-login then goes on to its own guardian-consent check."""
    _on(monkeypatch)
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy_setup")
    db = isolated_app_database
    _seed(db, client)
    db.student_profiles.insert_one({"id": "stu_band", "barn_id": BARN, "display_name": "Band", "status": "draft",
                                    "minor_status": "minor_13_to_17", "created_at": "2026-09-01T00:00:00+00:00"})
    body = {"email": "band@example.com", "password": PASSWORD, "scope_reference": "ref-1"}
    first = client.post("/api/student-profiles/stu_band/issue-login", headers=_h("c47_trainer"), json=body)
    assert first.status_code == 422
    recorded = client.put("/api/me/ages-to-record/student_profile/stu_band", headers=_h("c47_trainer"),
                          json={"birthdate": TEEN})
    assert recorded.status_code == 200, recorded.text
    row = db.student_profiles.find_one({"id": "stu_band"})
    assert (row["birthdate"], row["minor_status"]) == (TEEN, "minor_13_to_17")
    again = client.post("/api/student-profiles/stu_band/issue-login", headers=_h("c47_trainer"), json=body)
    assert again.status_code == 403 and again.json()["detail"]["code"] == "STUDENT_WORKFLOW_BLOCKED", again.text


def test_switch_off_a_band_only_profile_cannot_take_a_date_as_on_main(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy_setup")
    db = isolated_app_database
    _seed(db, client)
    db.student_profiles.insert_one({"id": "stu_band", "barn_id": BARN, "display_name": "Band", "status": "draft",
                                    "minor_status": "minor_13_to_17", "created_at": "2026-09-01T00:00:00+00:00"})
    recorded = client.put("/api/me/ages-to-record/student_profile/stu_band", headers=_h("c47_trainer"),
                          json={"birthdate": TEEN})
    assert recorded.status_code == 409
    assert db.student_profiles.find_one({"id": "stu_band"}).get("birthdate") is None


@pytest.mark.parametrize("band,date_given", [("minor_13_to_17", ADULT), ("minor_13_17", ADULT), ("adult", TEEN)],
                         ids=["teen-band-adult-date", "legacy-teen-band-adult-date", "adult-band-teen-date"])
def test_switch_on_a_date_outside_the_recorded_band_is_refused(client, isolated_app_database, monkeypatch, band, date_given):
    """A 13 to 17 or adult band is made exact only by a date in that band: a guardian's or trainer's date never turns
    a minor into an adult (the adulthood transition does, or a platform correction), and nothing linked changes."""
    _on(monkeypatch)
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy_setup")
    db = isolated_app_database
    _seed(db, client)
    db.student_profiles.insert_one({"id": "stu_band", "barn_id": BARN, "display_name": "Band", "status": "draft",
                                    "minor_status": band, "linked_user_id": "c47_teen",
                                    "created_at": "2026-09-01T00:00:00+00:00"})
    before = db.users.find_one({"id": "c47_teen"}, {"_id": 0, "birthdate": 1, "minor_status": 1})
    resp = client.put("/api/me/ages-to-record/student_profile/stu_band", headers=_h("c47_trainer"),
                      json={"birthdate": date_given})
    assert resp.status_code in (409, 422), resp.text   # a legacy band name is refused earlier, as already on file
    row = db.student_profiles.find_one({"id": "stu_band"})
    assert (row.get("birthdate"), row["minor_status"]) == (None, band)
    assert db.users.find_one({"id": "c47_teen"}, {"_id": 0, "birthdate": 1, "minor_status": 1}) == before


def test_switch_on_an_under_13_band_still_takes_any_date_as_before(client, isolated_app_database, monkeypatch):
    """The under-13 rule is unchanged: a band "under 13" made exact by a date the child has since grown past."""
    monkeypatch.setenv("IDENTITY_FEATURES", "birthdate_required, under_13_guardian_profiles")
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy_setup")
    db = isolated_app_database
    _seed(db, client)
    db.student_profiles.insert_one({"id": "stu_u13", "barn_id": BARN, "display_name": "Small", "status": "draft",
                                    "minor_status": "under_13", "created_at": "2026-09-01T00:00:00+00:00"})
    resp = client.put("/api/me/ages-to-record/student_profile/stu_u13", headers=_h("c47_trainer"), json={"birthdate": TEEN})
    assert resp.status_code == 200, resp.text
    assert db.student_profiles.find_one({"id": "stu_u13"})["minor_status"] == "minor_13_to_17"

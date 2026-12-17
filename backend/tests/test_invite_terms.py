"""#1587 PR 3: accepting an invitation records the Terms of Service and Privacy Policy versions shown.

The scope note: "Invitations for adults: a new account, and an existing account joining a barn, both agree on the
invitation form." An acceptance that sends the two yeses and the two versions the form showed keeps a receipt:
- a new account, like sign-up's (`signup_consent`), whose source is `invitation`, recorded whatever the switch, as
  sign-up's and registration's are;
- an existing account, like the agreement at sign-in's (`terms_acceptance`), with source `invitation`, recorded only
  when the versions shown are the current ones (that record names the current pair) and the account is one the Terms
  ask (a child's own login isn't: its guardian agrees for it, PR 4).
Neither leaves in any response.

Behind IDENTITY_FEATURES=account_terms (off is today's behaviour, tested here too): the form asks (GET /invites/verify
says `terms_required`), and an acceptance that didn't show the current versions answers 409 with sign-up's own detail,
one without both yeses 422 `agreements_required`. Neither creates an account, joins a barn or uses up the invitation.
A new account is checked before the age gate; an existing one after its password, so the link alone learns nothing.

Real app and Mongo; no mail is sent.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import pytest

from core import audit, signup_birthdate
from core import signup_requirements as rules
from core.auth import hash_pwd
from core.helpers import USER_SECRET_FIELDS
from routes.invites import hash_token

BARN = "barn_invite_terms"
PASSWORD = "longenough1"
ADULT, TEEN = "1985-03-04", "2011-06-01"
CURRENT = {"terms_version": rules.TERMS_VERSION, "privacy_version": rules.PRIVACY_VERSION}
YES = {"accept_terms": True, "accept_privacy": True}
AGREED = {**YES, **CURRENT}
STALE = {"terms_version": "2026-01-01", "privacy_version": "2026-02-02"}


@pytest.fixture(autouse=True)
def _quiet_and_a_fixed_day(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    from core import minor_safety
    monkeypatch.setattr(minor_safety, "_today_utc", lambda: date(2026, 12, 17))


@pytest.fixture
def earlier_versions(monkeypatch):
    """Terms 2026-01-01 and Privacy 2026-02-02 published before the current ones, so a pair naming them is stale."""
    monkeypatch.setattr(rules, "PUBLISHED_TERMS_VERSIONS", ("2026-01-01", *rules.PUBLISHED_TERMS_VERSIONS))
    monkeypatch.setattr(rules, "PUBLISHED_PRIVACY_VERSIONS", ("2026-02-02", *rules.PUBLISHED_PRIVACY_VERSIONS))


def _on(monkeypatch, *more):
    monkeypatch.setenv("IDENTITY_FEATURES", ",".join(["unrelated_switch", "account_terms", *more]))


def _barn(db):
    db.barns.insert_one({"id": BARN, "name": "Invite Terms Barn", "status": "active", "timezone": "America/Denver"})


def _invite(db, email, role="horse_owner"):
    token = uuid4().hex
    db.invites.insert_one({"id": f"inv_{uuid4().hex[:8]}", "token_hash": hash_token(token), "email": email,
                           "full_name": "Invited", "role": role, "barn_id": BARN, "status": "pending",
                           "invited_by_id": "inviter", "invited_by_name": "Inviter",
                           "expires_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()})
    return token


def _existing(db, uid="old_owner", **over):
    db.users.insert_one({"id": uid, "email": f"{uid}@example.com", "full_name": "Old", "role": "horse_owner",
                         "barn_id": "elsewhere", "workspace": "barn", "password_hash": hash_pwd(PASSWORD),
                         "email_verified": True, "account_status": "active", "role_status": "active",
                         "birthdate": ADULT, "minor_status": "adult", **over})
    return f"{uid}@example.com"


def _accept(client, token, **extra):
    return client.post("/api/invites/accept", json={"token": token, "password": PASSWORD, **extra})


def _untouched(db, token, email):
    """Nothing was written: the invitation can still be accepted and no account or membership was made."""
    row = db.invites.find_one({"token_hash": hash_token(token)})
    return row["status"] == "pending" and db.users.find_one({"email": email}) is None


@pytest.mark.parametrize("switch", [False, True])
def test_the_invite_page_learns_whether_it_asks(client, isolated_app_database, monkeypatch, switch):
    if switch:
        _on(monkeypatch)
    _barn(isolated_app_database)
    token = _invite(isolated_app_database, "new@example.com")
    assert client.get(f"/api/invites/verify?token={token}").json()["terms_required"] is switch


def test_switch_off_a_new_account_accepts_without_the_agreement_as_on_main(client, isolated_app_database):
    db = isolated_app_database
    _barn(db)
    token = _invite(db, "new@example.com")
    r = _accept(client, token)
    assert r.status_code == 200, r.text
    assert "signup_consent" not in db.users.find_one({"email": "new@example.com"})


def test_switch_off_a_new_account_that_agrees_keeps_the_receipt(client, isolated_app_database):
    db = isolated_app_database
    _barn(db)
    token = _invite(db, "new@example.com")
    r = _accept(client, token, **AGREED)
    assert r.status_code == 200, r.text
    consent = db.users.find_one({"email": "new@example.com"})["signup_consent"]
    assert {k: consent[k] for k in ("terms_version", "privacy_version", "versions_presented", "source")} == {
        **CURRENT, "versions_presented": True, "source": "invitation"}
    assert consent["terms_accepted_at"] and consent["privacy_accepted_at"] and "ip" in consent


@pytest.mark.parametrize("shown", [{}, STALE, {"terms_version": "not-a-date", "privacy_version": 7}])
def test_switch_on_a_new_account_that_did_not_show_the_current_versions_creates_nothing(
        client, isolated_app_database, monkeypatch, earlier_versions, shown):
    _on(monkeypatch)
    db = isolated_app_database
    _barn(db)
    token = _invite(db, "new@example.com")
    r = _accept(client, token, **YES, **shown)
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == "legal_versions_changed"
    assert (r.json()["detail"]["terms_version"], r.json()["detail"]["privacy_version"]) == (
        rules.TERMS_VERSION, rules.PRIVACY_VERSION)
    assert _untouched(db, token, "new@example.com")
    blocked = db.audit_log.find_one({"action": "invite.accept_blocked"})
    assert blocked["metadata"]["reason_code"] == "legal_versions_changed" and blocked["status_code"] == 409
    assert blocked["barn_id"] == audit.PLATFORM_AUDIT_BARN_ID          # never the inviting barn


@pytest.mark.parametrize(("choices", "missing"), [
    ({"accept_terms": True}, ["accept_privacy"]),
    ({"accept_privacy": True}, ["accept_terms"]),
    ({}, ["accept_terms", "accept_privacy"]),
    ({"accept_terms": "true", "accept_privacy": 1}, ["accept_terms", "accept_privacy"]),
])
def test_switch_on_each_document_needs_its_own_yes(client, isolated_app_database, monkeypatch, choices, missing):
    _on(monkeypatch)
    db = isolated_app_database
    _barn(db)
    token = _invite(db, "new@example.com")
    r = _accept(client, token, **CURRENT, **choices)
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == rules.agreements_refusal(missing)
    assert _untouched(db, token, "new@example.com")
    blocked = db.audit_log.find_one({"action": "invite.accept_blocked"})
    assert blocked["metadata"]["reason_code"] == "agreements_required" and blocked["status_code"] == 422
    assert blocked["barn_id"] == audit.PLATFORM_AUDIT_BARN_ID


def test_switch_on_the_versions_are_checked_before_the_yeses(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    _barn(isolated_app_database)
    token = _invite(isolated_app_database, "new@example.com")
    r = _accept(client, token)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "legal_versions_changed", r.text


def test_switch_on_the_agreement_comes_before_the_age_gate(client, isolated_app_database, monkeypatch):
    """With birthdate_required on as well, a new account with neither is told about the agreement first."""
    _on(monkeypatch, "birthdate_required")
    db = isolated_app_database
    _barn(db)
    token = _invite(db, "new@example.com")
    r = _accept(client, token, **CURRENT)
    assert (r.status_code, r.json()["detail"]) == (422, rules.agreements_refusal(["accept_terms", "accept_privacy"]))
    r = _accept(client, token, **AGREED)
    assert (r.status_code, r.json()["detail"]) == (422, signup_birthdate.MISSING_MESSAGE)    # then the age gate
    assert _untouched(db, token, "new@example.com")
    r = _accept(client, token, **AGREED, birthdate=ADULT)
    assert r.status_code == 200, r.text


def test_switch_on_a_new_account_that_agrees_joins_with_the_receipt_kept_private(
        client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    _barn(db)
    token = _invite(db, "new@example.com")
    r = _accept(client, token, **AGREED)
    assert r.status_code == 200, r.text
    row = db.users.find_one({"email": "new@example.com"})
    assert row["signup_consent"]["source"] == "invitation"
    assert (row["signup_consent"]["terms_version"], row["signup_consent"]["privacy_version"]) == (
        rules.TERMS_VERSION, rules.PRIVACY_VERSION)
    assert "signup_consent" in USER_SECRET_FIELDS and "signup_consent" not in r.json()["user"]
    assert db.invites.find_one({"token_hash": hash_token(token)})["status"] == "accepted"


def test_switch_on_an_existing_account_gives_its_password_first_then_agrees(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    _barn(db)
    email = _existing(db)
    token = _invite(db, email)
    wrong = client.post("/api/invites/accept", json={"token": token, "password": "not-the-password"})
    assert wrong.status_code == 401, wrong.text                       # the link alone learns nothing about the account
    r = _accept(client, token, **CURRENT)
    assert r.status_code == 422 and r.json()["detail"] == rules.agreements_refusal(["accept_terms", "accept_privacy"])
    assert db.invites.find_one({"token_hash": hash_token(token)})["status"] == "pending"
    assert db.account_memberships.find_one({"user_id": "old_owner", "barn_id": BARN}) is None
    assert "terms_acceptance" not in db.users.find_one({"id": "old_owner"})
    # The refusal after the password is the person's own (their export reads it), and is filed under neither their
    # home barn nor the inviting one (the review of PR 3).
    blocked = db.audit_log.find_one({"action": "invite.accept_blocked"})
    assert (blocked["actor_user_id"], blocked["barn_id"]) == ("old_owner", audit.PLATFORM_AUDIT_BARN_ID)
    r = _accept(client, token, **AGREED)
    assert r.status_code == 200, r.text
    record = db.users.find_one({"id": "old_owner"})["terms_acceptance"]
    assert {k: record[k] for k in ("terms_version", "privacy_version", "versions_presented", "source", "prior_state")} == {
        **CURRENT, "versions_presented": True, "source": "invitation", "prior_state": "none"}
    assert "terms_acceptance" in USER_SECRET_FIELDS and "terms_acceptance" not in r.json()["user"]
    audited = db.audit_log.find_one({"action": "auth.terms_accepted"})
    assert audited["resource_id"] == "old_owner" and audited["metadata"]["source"] == "invitation"
    # Never under the person's home barn, whose managers would learn they accepted an invitation elsewhere (the lead's
    # ruling A, 13 Nov 2026); the person's own export still reads it.
    assert audited["barn_id"] == audit.PLATFORM_AUDIT_BARN_ID


def test_an_existing_account_with_an_older_agreement_records_the_new_one(client, isolated_app_database, monkeypatch,
                                                                        earlier_versions):
    _on(monkeypatch)
    db = isolated_app_database
    _barn(db)
    email = _existing(db, signup_consent={**STALE, "terms_accepted_at": "2026-01-02T00:00:00+00:00",
                                          "privacy_accepted_at": "2026-01-02T00:00:00+00:00", "source": "signup"})
    token = _invite(db, email)
    assert _accept(client, token, **AGREED).status_code == 200
    row = db.users.find_one({"id": "old_owner"})
    assert row["terms_acceptance"]["prior_state"] == "older"
    assert row["signup_consent"]["terms_version"] == "2026-01-01"      # the sign-up receipt is kept as it was


def test_switch_on_a_child_s_own_login_is_not_asked_here(client, isolated_app_database, monkeypatch):
    """A guardian agrees for a child (PR 4); the child's own login joining a barn is neither asked nor recorded."""
    _on(monkeypatch)
    db = isolated_app_database
    _barn(db)
    email = _existing(db, uid="teen_rider", role="rider", birthdate=TEEN, minor_status="minor_13_to_17")
    token = _invite(db, email, role="rider")
    r = _accept(client, token)
    assert r.status_code == 200, r.text
    assert "terms_acceptance" not in db.users.find_one({"id": "teen_rider"})
    token = _invite(db, email, role="horse_owner")
    assert _accept(client, token, **AGREED).status_code == 200
    assert "terms_acceptance" not in db.users.find_one({"id": "teen_rider"})


def test_switch_off_an_existing_account_accepts_as_on_main_and_an_agreement_to_the_current_pair_is_kept(
        client, isolated_app_database, earlier_versions):
    db = isolated_app_database
    _barn(db)
    email = _existing(db)
    assert _accept(client, _invite(db, email)).status_code == 200
    assert "terms_acceptance" not in db.users.find_one({"id": "old_owner"})
    assert _accept(client, _invite(db, email), **YES, **STALE).status_code == 200      # not the current pair: not kept
    assert "terms_acceptance" not in db.users.find_one({"id": "old_owner"})
    assert _accept(client, _invite(db, email), **AGREED).status_code == 200
    assert db.users.find_one({"id": "old_owner"})["terms_acceptance"]["source"] == "invitation"


def test_switch_on_an_existing_account_that_did_not_show_the_current_versions_joins_nothing(
        client, isolated_app_database, monkeypatch, earlier_versions):
    _on(monkeypatch)
    db = isolated_app_database
    _barn(db)
    email = _existing(db)
    token = _invite(db, email)
    r = _accept(client, token, **YES, **STALE)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "legal_versions_changed", r.text
    assert db.invites.find_one({"token_hash": hash_token(token)})["status"] == "pending"
    assert db.account_memberships.find_one({"user_id": "old_owner", "barn_id": BARN}) is None
    assert "terms_acceptance" not in db.users.find_one({"id": "old_owner"})


def test_an_existing_account_that_agreed_already_records_it_again(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    _barn(db)
    email = _existing(db)
    assert _accept(client, _invite(db, email), **AGREED).status_code == 200
    assert _accept(client, _invite(db, email), **AGREED).status_code == 200
    assert db.users.find_one({"id": "old_owner"})["terms_acceptance"]["prior_state"] == "current"


def test_switch_on_an_existing_rider_with_no_age_records_nothing_until_they_agree(
        client, isolated_app_database, monkeypatch):
    """The agreement is asked before the age the form gives is written."""
    _on(monkeypatch)
    db = isolated_app_database
    _barn(db)
    email = _existing(db, uid="ageless_rider", role="rider", birthdate=None, minor_status=None)
    token = _invite(db, email, role="rider")
    r = _accept(client, token, **CURRENT, birthdate=ADULT)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "agreements_required", r.text
    assert db.users.find_one({"id": "ageless_rider"}).get("birthdate") is None
    r = _accept(client, token, **AGREED, birthdate=ADULT)
    assert r.status_code == 200, r.text
    assert db.users.find_one({"id": "ageless_rider"})["birthdate"] == ADULT

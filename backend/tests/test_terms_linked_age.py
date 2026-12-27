"""#1587 (the lead, comment 7797977793, point 9): a login whose own row records no age reads its linked profile's age.

`terms_prompt.asked` and `held` read only the user row, so a 13-to-17 login whose age is recorded only on its linked
student profile (or rider record) was asked as an adult, and with the hold on, held as one. Now, only when the
account's own age isn't known, the age on the profile behind the login (`account_lifecycle.find_linked_minor_profile`)
decides, read the same way: its date of birth first, then its band.
- No read is added to anyone else's request: an account whose own row records an age is never looked up, and with
  the prompt off nothing is read at all.
- If the read fails, nobody is held, it is logged once, and /auth/me leaves the status out, as for any status that
  can't be worked out. The agreement itself waits (503) rather than record an adult's agreement for a possible child.
- The payment gate reads it the same way, so it never mistakes such a teen for a held adult and stands aside.

Real app over a real MongoDB. The clock is pinned (minor_safety._today_utc).
"""
from __future__ import annotations

from datetime import date

import pytest

from core import account_lifecycle
from core import paywall_gate as gate
from core import signup_requirements as rules
from core import terms_prompt
from core.auth import create_token

BARN = "linked_age_barn"
CURRENT = {"terms_version": rules.TERMS_VERSION, "privacy_version": rules.PRIVACY_VERSION}
ACCEPT = {"accept_terms": True, "accept_privacy": True, **CURRENT}
HELD = (403, terms_prompt.HOLD_REFUSAL)
CONTEXT = "/api/account/context"        # 200 for any signed-in member who isn't held
TEEN, CHILD, ADULT = "2010-05-01", "2018-05-01", "1985-01-01"   # on 15 Dec 2026: 16, 8, 41


@pytest.fixture(autouse=True)
def _switches_off_and_a_fixed_day(monkeypatch):
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    monkeypatch.setattr(terms_prompt, "_LOGGED", set())
    from core import minor_safety
    monkeypatch.setattr(minor_safety, "_today_utc", lambda: date(2026, 12, 15))


@pytest.fixture
def reads(monkeypatch):
    """Every lookup of a login's linked profile, by account id; `reads.fail = True` makes the lookup raise."""
    real = account_lifecycle.find_linked_minor_profile
    seen = []

    async def _spy(db, user):
        seen.append(user.get("id"))
        if _spy.fail:
            raise RuntimeError("profiles unreachable")
        return await real(db, user)

    _spy.fail = False
    _spy.seen = seen
    monkeypatch.setattr(account_lifecycle, "find_linked_minor_profile", _spy)
    return _spy


def _hold_on(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "barn_staff_end, terms_prompt, terms_hold")


def _login(db, uid, *, own_age=None, profile=None, collection="student_profiles", role="rider"):
    """A rider login with ``own_age`` on its row (none by default) and, if given, a linked profile with ``profile``."""
    if not db.barns.find_one({"id": BARN}):
        db.barns.insert_one({"id": BARN, "name": "Linked Age Barn", "status": "active", "owner_user_id": "someone"})
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         **(own_age or {})})
    if profile is not None:
        link = {"linked_user_id": uid} if collection == "student_profiles" else {"user_id": uid}
        db[collection].insert_one({"id": f"p_{uid}", "barn_id": BARN, "display_name": uid.title(), **link, **profile})
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


def _answer(response):
    return response.status_code, response.json().get("detail")


def _me(client, headers):
    me = client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    return me.json()


@pytest.mark.parametrize(("profile", "collection"), [
    ({"birthdate": TEEN}, "student_profiles"),
    ({"minor_status": "minor_13_to_17"}, "student_profiles"),
    ({"birthdate": TEEN, "minor_status": "adult"}, "student_profiles"),       # the date decides before the band
    ({"birthdate": CHILD}, "student_profiles"),
    ({"birthdate": TEEN}, "riders"),
])
def test_a_child_whose_age_is_only_on_the_linked_profile_is_neither_asked_nor_held(
        client, isolated_app_database, monkeypatch, reads, profile, collection):
    _hold_on(monkeypatch)
    headers = _login(isolated_app_database, "linked_teen", profile=profile, collection=collection)
    assert client.get(CONTEXT, headers=headers).status_code == 200
    me = _me(client, headers)
    assert me["terms_status"] == {"state": "not_asked", **CURRENT, "held": False}
    assert not any(key.startswith("_terms") for key in me)                   # nothing private reaches the response
    refused = client.post("/api/auth/terms/accept", headers=headers, json=ACCEPT)
    assert refused.status_code == 403 and refused.json()["detail"]["code"] == "terms_not_asked", refused.text


def test_an_adult_by_the_linked_profile_is_asked_and_held_as_before(client, isolated_app_database, monkeypatch, reads):
    _hold_on(monkeypatch)
    headers = _login(isolated_app_database, "linked_adult", profile={"birthdate": ADULT})
    assert _answer(client.get(CONTEXT, headers=headers)) == HELD
    assert _me(client, headers)["terms_status"]["state"] == "none"


@pytest.mark.parametrize("own_age", [{"birthdate": ADULT, "minor_status": "adult"}, {"minor_status": "minor_13_to_17"},
                                     {"birthdate": TEEN}])
def test_an_account_whose_own_row_records_an_age_is_never_looked_up(client, isolated_app_database, monkeypatch, reads,
                                                                     own_age):
    """The profile says the opposite, and isn't read: the account's own age decides, as before."""
    _hold_on(monkeypatch)
    opposite = {"birthdate": TEEN} if own_age.get("minor_status") == "adult" else {"birthdate": ADULT}
    headers = _login(isolated_app_database, "own_age", own_age=own_age, profile=opposite)
    client.get(CONTEXT, headers=headers)
    _me(client, headers)
    assert reads.seen == []


def test_with_the_prompt_off_nothing_is_read(client, isolated_app_database, reads):
    headers = _login(isolated_app_database, "prompt_off", profile={"birthdate": TEEN})
    assert client.get(CONTEXT, headers=headers).status_code == 200
    assert "terms_status" not in _me(client, headers)
    assert reads.seen == []


def test_a_profile_read_that_fails_holds_nobody_is_logged_and_the_agreement_waits(
        client, isolated_app_database, monkeypatch, reads, caplog):
    _hold_on(monkeypatch)
    reads.fail = True
    headers = _login(isolated_app_database, "unreadable_age", profile={"birthdate": TEEN})
    with caplog.at_level("WARNING", logger="core.terms_prompt"):
        assert client.get(CONTEXT, headers=headers).status_code == 200      # not held
        assert "terms_status" not in _me(client, headers)                   # left out, as any unreadable status
    assert any("unreadable_age" in r.getMessage() for r in caplog.records), [r.getMessage() for r in caplog.records]
    try:
        waits = client.post("/api/auth/terms/accept", headers=headers, json=ACCEPT)
    except Exception as raised:              # the app raised rather than answer; the test client passes it on
        waits = raised
    assert getattr(waits, "status_code", None) == 503, getattr(waits, "text", waits)
    db = isolated_app_database
    assert "terms_acceptance" not in db.users.find_one({"id": "unreadable_age"})


@pytest.fixture
def gate_on(monkeypatch):
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)


def test_the_payment_gate_reads_the_linked_age_too(client, isolated_app_database, monkeypatch, reads, gate_on):
    """An unpaid owner whose age is only on a linked profile: the payment gate answers, as for any unheld person. If
    the gate took them for a held adult, it would stand aside for the hold, and the route would answer instead."""
    from test_paywall_read_gate import _call, _signup
    db = isolated_app_database
    user, headers = _signup(client)
    db.users.update_one({"id": user["id"]}, {"$unset": {"signup_consent": "", "birthdate": "", "minor_status": ""}})
    db.student_profiles.insert_one({"id": "p_unpaid_teen", "barn_id": user.get("barn_id"), "display_name": "Teen",
                                    "linked_user_id": user["id"], "birthdate": TEEN})
    _hold_on(monkeypatch)
    r = _call(client, "/api/horses", headers)
    assert r.status_code == 402, r.text


def test_with_the_prompt_alone_the_reminder_and_the_agreement_read_the_linked_age(
        client, isolated_app_database, monkeypatch, reads):
    """Without the hold, sign-in reads nothing more, so /auth/me and the agreement read the profile themselves."""
    monkeypatch.setenv("IDENTITY_FEATURES", "barn_staff_end, terms_prompt")
    headers = _login(isolated_app_database, "prompt_only_teen", profile={"birthdate": TEEN})
    assert client.get(CONTEXT, headers=headers).status_code == 200
    assert reads.seen == []                                                   # no read on an ordinary request
    assert _me(client, headers)["terms_status"] == {"state": "not_asked", **CURRENT}
    refused = client.post("/api/auth/terms/accept", headers=headers, json=ACCEPT)
    assert refused.status_code == 403 and refused.json()["detail"]["code"] == "terms_not_asked", refused.text


def test_the_linked_age_never_leaves_in_a_response():
    """Any route that returns the signed-in user through the one serializer leaves the per-request linked age out."""
    from core.helpers import USER_SECRET_FIELDS, _user_safe
    user = {"id": "u1", "full_name": "U", terms_prompt.LINKED_AGE: "minor_13_to_17"}
    assert terms_prompt.LINKED_AGE in USER_SECRET_FIELDS
    assert _user_safe(user) == {"id": "u1", "full_name": "U"}


# ------------------------------------------------------------------ accepting an invitation (#1587 PR 3, #2084)

def _invitation(db, email, barn="linked_age_invite_barn", role="rider"):
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4
    from routes.invites import hash_token
    if not db.barns.find_one({"id": barn}):
        db.barns.insert_one({"id": barn, "name": "Invite Barn", "status": "active", "timezone": "America/Denver"})
    token = uuid4().hex
    db.invites.insert_one({"id": f"inv_{uuid4().hex[:8]}", "token_hash": hash_token(token), "email": email,
                           "full_name": "Invited", "role": role, "barn_id": barn, "status": "pending",
                           "invited_by_id": "inviter", "invited_by_name": "Inviter",
                           "expires_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()})
    return token


@pytest.mark.parametrize("fails", [False, True])
def test_an_existing_login_whose_age_is_only_on_its_profile_is_not_asked_on_an_invitation(
        client, isolated_app_database, monkeypatch, reads, fails):
    """With account_terms on, an existing account agrees on the invitation's form unless it is a child's own login. A
    login whose own row records no age reads its profile's age here too; a read that fails asks nobody and records
    nothing, and the person is asked at sign-in later if they are an adult."""
    from core.auth import hash_pwd
    monkeypatch.setenv("IDENTITY_FEATURES", "unrelated_switch, account_terms")
    monkeypatch.setenv("RESEND_API_KEY", "")
    db = isolated_app_database
    _login(db, "invited_teen", profile={"birthdate": TEEN})
    db.users.update_one({"id": "invited_teen"}, {"$set": {"password_hash": hash_pwd("longenough1")}})
    reads.fail = fails
    token = _invitation(db, "invited_teen@example.test")
    r = client.post("/api/invites/accept", json={"token": token, "password": "longenough1"})
    assert r.status_code == 200, r.text                                      # not asked for an agreement
    assert "terms_acceptance" not in db.users.find_one({"id": "invited_teen"})
    assert "_terms_linked_age" not in r.json()["user"]
    assert reads.seen == ["invited_teen"]


STALE = {"accept_terms": True, "accept_privacy": True, "terms_version": "2020-01-01", "privacy_version": "2020-01-01"}


@pytest.mark.parametrize(("sent", "read"), [({}, False), (ACCEPT, True), (STALE, False)], ids=["plain", "agreement", "stale"])
def test_with_account_terms_off_an_invitation_reads_the_profile_only_for_an_agreement_it_would_keep(
        client, isolated_app_database, monkeypatch, reads, sent, read):
    """With the switch off the form asks nothing, but an existing account's agreement sent on it is still kept (#2084).
    The linked profile is read only then, so a child's own login doesn't keep an adult's agreement; a plain acceptance
    reads nothing, as before #2090. (A horse owner's invitation, so no date of birth is asked.)"""
    from core.auth import hash_pwd
    monkeypatch.setenv("RESEND_API_KEY", "")
    db = isolated_app_database
    _login(db, "invited_off_teen", profile={"birthdate": TEEN})
    db.users.update_one({"id": "invited_off_teen"}, {"$set": {"password_hash": hash_pwd("longenough1")}})
    token = _invitation(db, "invited_off_teen@example.test", role="horse_owner")
    body = {"token": token, "password": "longenough1", **sent}   # both yeses with versions never published: not kept
    r = client.post("/api/invites/accept", json=body)
    assert r.status_code == 200, r.text
    assert reads.seen == (["invited_off_teen"] if read else [])
    assert "terms_acceptance" not in db.users.find_one({"id": "invited_off_teen"})


def test_with_account_terms_off_an_agreement_sent_with_a_profile_that_cant_be_read_is_not_kept(
        client, isolated_app_database, monkeypatch, reads):
    """The lead (#1587, 7806935640): the read is needed, it fails, and the acceptance still goes through. Nothing is
    kept, since this may be a child's own login; an adult among them is asked at sign-in."""
    from core.auth import hash_pwd
    monkeypatch.setenv("RESEND_API_KEY", "")
    db = isolated_app_database
    _login(db, "invited_off_unread", profile={"birthdate": ADULT})
    db.users.update_one({"id": "invited_off_unread"}, {"$set": {"password_hash": hash_pwd("longenough1")}})
    reads.fail = True
    token = _invitation(db, "invited_off_unread@example.test", role="horse_owner")
    r = client.post("/api/invites/accept", json={"token": token, "password": "longenough1", **ACCEPT})
    assert r.status_code == 200, r.text
    assert reads.seen == ["invited_off_unread"]
    assert "terms_acceptance" not in db.users.find_one({"id": "invited_off_unread"})


def test_an_existing_adult_by_its_profile_is_still_asked_on_an_invitation(client, isolated_app_database, monkeypatch,
                                                                          reads):
    from core.auth import hash_pwd
    monkeypatch.setenv("IDENTITY_FEATURES", "unrelated_switch, account_terms")
    monkeypatch.setenv("RESEND_API_KEY", "")
    db = isolated_app_database
    _login(db, "invited_adult", profile={"birthdate": ADULT})
    db.users.update_one({"id": "invited_adult"}, {"$set": {"password_hash": hash_pwd("longenough1")}})
    token = _invitation(db, "invited_adult@example.test")
    r = client.post("/api/invites/accept", json={"token": token, "password": "longenough1", **CURRENT})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "agreements_required", r.text

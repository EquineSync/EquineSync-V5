"""G-151: a sign-in's own response carries the capabilities delegated to the person right now.

The app's ``can()`` reads ``user.delegated_capabilities``. ``/auth/me`` has carried them since G1 WS-E (its dependency
attaches them), but every sign-in response is built by ``routes.auth.user_safe_with_context`` from a user the
dependency never saw. So, right after signing in, a barn owner who holds training:write by delegation wasn't offered
scheduling until the app read ``/auth/me`` again. ``user_safe_with_context`` now attaches them when the user doesn't
already carry them, with the non-strict read: a store that can't answer grants nothing and doesn't stop the sign-in.

Each route that answers with a ``user``:
- password sign-in, a trusted device's sign-in, the second factor, and a Google sign-in (all through
  ``_issue_session``), and a refresh: the delegation is carried;
- registration and sign-up, with a session or waiting on email verification: a new account can't hold a delegation
  yet (a grant names an existing person), so the field is there and empty.

Also: none gives ``[]``; one at another barn, or from a delegator who is no longer current, is left out; a store that
raises still signs in; ``/auth/me`` reads delegations once, not twice.

Real app and MongoDB (a refresh needs a replica set), with synthetic people."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from _signup_fixtures import signup_fields

BARN = "barn_g151"
OTHER = "barn_g151_other"
PASSWORD = "example-password"
AUDIENCE = "synthetic-account.apps.googleusercontent.com"


def _user(db, uid, role, barn, **extra):
    from routes.auth import hash_pwd
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                         "barn_id": barn, "email_verified": True, "account_status": "active", "role_status": "active",
                         "password_hash": hash_pwd(PASSWORD), **extra})


def delegate(db, from_user, capability="training:write", barn=BARN, to_user="own"):
    """An active delegation as core.delegation.grant writes it."""
    now = datetime.now(timezone.utc)
    db.delegations.insert_one({
        "id": f"dlg_{from_user}_{capability}", "barn_id": barn, "from_user_id": from_user, "to_user_id": to_user,
        "capabilities": [capability], "status": "active", "reason": "Covering lessons",
        "starts_at": (now - timedelta(hours=1)).isoformat(), "ends_at": (now + timedelta(days=7)).isoformat()})


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_many([{"id": BARN, "name": "Willow Barn", "status": "active", "timezone": "UTC"},
                          {"id": OTHER, "name": "Other Barn", "status": "active", "timezone": "UTC"}])
    _user(db, "own", "barn_owner", BARN)
    _user(db, "mgr", "barn_manager", BARN)
    _user(db, "mgr_closed", "barn_manager", BARN, account_status="closed")
    return db


def login(client, uid="own", **body):
    return client.post("/api/auth/login", json={"email": f"{uid}@example.test", "password": PASSWORD, **body})


def carried(response):
    assert response.status_code == 200, response.text
    body = response.json()
    assert body.get("token"), body   # a session, not a step on the way to one
    return body["user"]["delegated_capabilities"]


def _mfa_on(db):
    from core import mfa
    secret = mfa.generate_secret()
    db.users.update_one({"id": "own"}, {"$set": {"mfa_enabled": True, "mfa_secret": secret}})
    return secret


def _verify(client, secret, **body):
    from core import mfa
    first = login(client).json()
    assert first.get("mfa_required") and "token" not in first, first
    return client.post("/api/auth/mfa/verify", json={"challenge": first["challenge"], "code": mfa.totp_now(secret), **body})


def _google(monkeypatch, client):
    """Links the synthetic Google account to ``own`` and returns its sign-in proof (test_google_account_signin's stub)."""
    from uuid import uuid4
    from time import time
    from google.oauth2 import id_token
    monkeypatch.setenv("GOOGLE_SIGN_IN_WEB_CLIENT_ID", AUDIENCE)
    claims = {}

    def verify(token, request, audience):
        assert audience == AUDIENCE
        if token not in claims:
            raise ValueError("Invalid synthetic token")
        return claims[token]
    monkeypatch.setattr(id_token, "verify_oauth2_token", verify)

    def proof(nonce):
        token = uuid4().hex
        claims[token] = {"nonce": nonce, "sub": "synthetic-google", "iss": "https://accounts.google.com",
                         "aud": AUDIENCE, "exp": int(time()) + 120, "email_verified": True, "email": "own@example.test"}
        return {"nonce": nonce, "credential": token}

    headers = {"Authorization": f"Bearer {login(client).json()['token']}"}
    nonce = client.post("/api/auth/google/link/challenge", headers=headers, json={"password": PASSWORD})
    assert nonce.status_code == 200, nonce.text
    assert client.post("/api/auth/google/link", headers=headers, json=proof(nonce.json()["nonce"])).status_code == 200

    def sign_in():
        start = client.post("/api/auth/google/challenge")
        assert start.status_code == 200, start.text
        return client.post("/api/auth/google/login", json=proof(start.json()["nonce"]))
    return sign_in


def password_signin(client, db, monkeypatch):
    return login(client)


def trusted_device_signin(client, db, monkeypatch):
    remembered = _verify(client, _mfa_on(db), remember_device=True)
    assert remembered.status_code == 200 and remembered.json().get("device_token"), remembered.text
    return login(client, device_token=remembered.json()["device_token"])


def second_factor(client, db, monkeypatch):
    return _verify(client, _mfa_on(db))


def google_signin(client, db, monkeypatch):
    return _google(monkeypatch, client)()


def refresh(client, db, monkeypatch):
    signed_in = login(client)
    assert signed_in.status_code == 200, signed_in.text
    return client.post("/api/auth/refresh", json={"refresh_token": signed_in.json()["refresh_token"]})


SESSION_ROUTES = [password_signin, trusted_device_signin, second_factor, google_signin, refresh]


@pytest.mark.parametrize("route", SESSION_ROUTES, ids=lambda f: f.__name__)
def test_each_signin_response_carries_an_active_delegation(client, db, monkeypatch, route):
    delegate(db, "mgr")
    assert carried(route(client, db, monkeypatch)) == ["training:write"]


@pytest.mark.parametrize("enforce", [False, True], ids=["session", "waiting_on_verification"])
@pytest.mark.parametrize("path", ["register", "signup"])
def test_a_new_account_carries_the_field_empty(client, db, monkeypatch, path, enforce):
    monkeypatch.setenv("ENFORCE_EMAIL_VERIFICATION", "true" if enforce else "false")
    # example.com: register and sign-up check the address (EmailStr), which refuses the reserved .test name.
    body = {"email": f"new_{path}@example.com", "password": "longenough1", "full_name": "New Person"}
    if path == "signup":
        body.update(role="horse_owner", tier="individual_owner", **signup_fields("horse_owner"))
    made = client.post(f"/api/auth/{path}", json=body)
    assert made.status_code == 200, made.text
    assert ("token" in made.json()) is not enforce and made.json().get("pending_verification", False) is enforce
    assert made.json()["user"]["delegated_capabilities"] == []


def test_no_delegation_gives_an_empty_list(client, db):
    assert carried(login(client)) == []


def test_a_delegation_at_another_barn_is_left_out(client, db):
    # From a delegator current at this barn too, so only the barn the read is made at leaves it out.
    delegate(db, "mgr", "stall_rest:manage", barn=OTHER)
    delegate(db, "mgr")
    assert carried(login(client)) == ["training:write"]


def test_a_delegation_from_someone_no_longer_current_is_left_out(client, db):
    delegate(db, "mgr_closed", "stall_rest:manage")   # still active on its own row; its delegator's account closed
    delegate(db, "mgr")
    assert carried(login(client)) == ["training:write"]


def test_a_delegation_store_that_cannot_answer_still_signs_in(client, db, monkeypatch):
    from core import barn_members
    original = barn_members.members

    async def unavailable(db_, barn_id, roles, only=None, **kwargs):
        if only is not None and "mgr" in set(only):   # the delegators' check in core.delegation._active_rows
            raise RuntimeError("store unavailable")
        return await original(db_, barn_id, roles, only, **kwargs)
    monkeypatch.setattr(barn_members, "members", unavailable)
    delegate(db, "mgr")
    assert carried(login(client)) == []


def test_auth_me_reads_delegations_once(client, db, monkeypatch):
    from core import delegation
    original = delegation.active_delegated_capabilities
    calls = []

    async def counted(db_, user, **kwargs):
        calls.append(user.get("id"))
        return await original(db_, user, **kwargs)
    monkeypatch.setattr(delegation, "active_delegated_capabilities", counted)
    delegate(db, "mgr")
    signed_in = login(client)
    assert carried(signed_in) == ["training:write"] and calls == ["own"]   # the sign-in reads them once
    calls.clear()
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {signed_in.json()['token']}"})
    assert me.status_code == 200 and me.json()["delegated_capabilities"] == ["training:write"], me.text
    assert calls == ["own"]   # the dependency's read; user_safe_with_context doesn't read them again

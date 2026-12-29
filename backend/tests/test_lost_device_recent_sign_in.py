"""FF-39-R009: reporting a device lost needs a recent sign-in, in-process against the real app.

A report signs the person out on every device and asks one device to clear what the app keeps on it, so it is allowed
only within 15 minutes of a sign-in and, where the account has a second factor, only after a sign-in that used it.
Every sign-in records when it happened and how (``auth_time``, ``amr``) in its access and refresh tokens; a refresh
carries both forward and never resets them. A token with no sign-in time counts as not recent."""
from __future__ import annotations

import hashlib
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt as pyjwt
import pytest

BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
from _signup_fixtures import signup_fields  # noqa: E402
from core import mfa  # noqa: E402
from core.auth import create_token  # noqa: E402
from core.session_epochs import user_epoch  # noqa: E402
from test_lost_device import LAPTOP_UA, PHONE_UA, _row  # noqa: E402

PASSWORD = "securepass1"
SIGN_IN_AGAIN = "Sign in again to report a device lost."
BARN = "barn_recent_sign_in"


@pytest.fixture(autouse=True)
def _no_mail(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")


def _sha(raw):
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _claims(token):
    return pyjwt.decode(token, options={"verify_signature": False})


def _just_now(claims):
    """The sign-in time is this sign-in's, not an older one carried in."""
    when = datetime.fromisoformat(claims["auth_time"])
    return timedelta(0) <= datetime.now(timezone.utc) - when < timedelta(minutes=1)


def _signup(client):
    email = f"recent_{uuid.uuid4().hex[:10]}@example.com"
    r = client.post("/api/auth/signup", json={"email": email, "password": PASSWORD, "full_name": "Recent Sign In",
                                              "role": "horse_owner", **signup_fields("horse_owner")})
    assert r.status_code == 200, r.text
    return email, r.json()


def _login(client, email, ua=LAPTOP_UA):
    r = client.post("/api/auth/login", json={"email": email, "password": PASSWORD}, headers={"User-Agent": ua})
    assert r.status_code == 200, r.text
    return r.json()


def _refresh(client, raw):
    r = client.post("/api/auth/refresh", json={"refresh_token": raw})
    assert r.status_code == 200, r.text
    return r.json()


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def _two_devices(client, db):
    """A person signed in on a laptop and a phone. Returns the laptop's session, the phone's and the phone's row."""
    email, _ = _signup(client)
    laptop, phone = _login(client, email, LAPTOP_UA), _login(client, email, PHONE_UA)
    listed = client.get("/api/auth/devices", headers=_bearer(laptop["token"]))
    assert listed.status_code == 200, listed.text
    user = db.users.find_one({"email": email}, {"_id": 0})
    return user, laptop, phone, _row(listed.json()["devices"], phone["refresh_token"])


def _token(user, **claims):
    return create_token(user["id"], user["role"], None, session_version=user_epoch(user), session_claims=claims or None)


def _ago(minutes):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


def _report(client, token, laptop, device):
    return client.post(f"/api/auth/devices/{device['id']}/lost", headers=_bearer(token),
                       json={"refresh_token": laptop["refresh_token"]})


def _refused(r):
    assert r.status_code == 403, r.text
    assert r.json()["detail"] == SIGN_IN_AGAIN
    assert r.headers["X-Refusal-Code"] == "recent_sign_in_required"


def _nothing_happened(client, db, phone):
    assert db.device_clear_requests.count_documents({}) == 0
    assert client.get("/api/auth/me", headers=_bearer(phone["token"])).status_code == 200


# --- each way of signing in records when and how -------------------------------------------------------------------

def test_a_password_sign_in_records_its_time_and_factor(client, isolated_app_database):
    email, _ = _signup(client)
    session = _login(client, email)
    claims = _claims(session["token"])
    assert claims["amr"] == ["pwd"] and _just_now(claims)


def test_sign_up_records_its_time_and_factor(client, isolated_app_database):
    _, made = _signup(client)
    claims = _claims(made["token"])
    assert claims["amr"] == ["pwd"] and _just_now(claims)


def test_a_second_factor_sign_in_records_both_factors(client, isolated_app_database):
    email, made = _signup(client)
    secret = client.post("/api/auth/mfa/enroll", headers=_bearer(made["token"])).json()["secret"]
    assert client.post("/api/auth/mfa/confirm", headers=_bearer(made["token"]),
                       json={"code": mfa.totp_now(secret)}).status_code == 200
    challenge = _login(client, email)["challenge"]
    done = client.post("/api/auth/mfa/verify", json={"challenge": challenge, "code": mfa.totp_now(secret)})
    assert done.status_code == 200, done.text
    claims = _claims(done.json()["token"])
    assert claims["amr"] == ["pwd", "otp"] and _just_now(claims)


def test_a_google_sign_in_records_its_time_and_factor(client, isolated_app_database, monkeypatch):
    from test_google_account_signin import BASE, _challenge, _provider, _seed
    provider = _provider(monkeypatch)
    headers = _seed(isolated_app_database, client, "recent_google")
    assert client.post(BASE + "/link", json=provider(_challenge(client, headers)), headers=headers).status_code == 200
    signed_in = client.post(BASE + "/login", json=provider(_challenge(client)))
    assert signed_in.status_code == 200, signed_in.text
    claims = _claims(signed_in.json()["token"])
    assert claims["amr"] == ["google"] and _just_now(claims)


def test_accepting_an_invitation_records_its_time_and_factor_and_a_refresh_keeps_them(client, isolated_app_database):
    from routes.invites import hash_token
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Recent Barn", "status": "active", "timezone": "America/Denver"})
    db.users.insert_one({"id": "recent_mgr", "email": "recent-mgr@example.test", "full_name": "Manager",
                         "role": "barn_manager", "barn_id": BARN, "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    raw = uuid.uuid4().hex
    db.invites.insert_one({"id": f"inv_{uuid.uuid4().hex[:8]}", "token_hash": hash_token(raw),
                           "email": "invited-recent@example.test", "full_name": "Invited", "role": "horse_owner",
                           "barn_id": BARN, "status": "pending", "invited_by_id": "recent_mgr",
                           "invited_by": "Manager",
                           "expires_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()})
    accepted = client.post("/api/invites/accept", json={"token": raw, "password": PASSWORD, "full_name": "Invited"})
    assert accepted.status_code == 200, accepted.text
    claims = _claims(accepted.json()["token"])
    assert claims["amr"] == ["pwd"] and _just_now(claims)
    renewed = _claims(_refresh(client, accepted.json()["refresh_token"])["token"])
    assert (renewed["amr"], renewed["auth_time"]) == (claims["amr"], claims["auth_time"])


# --- a refresh carries the sign-in forward ---------------------------------------------------------------------------

def test_a_refreshed_token_keeps_the_sign_in_time_and_after_15_minutes_cannot_report(client, isolated_app_database):
    db = isolated_app_database
    user, laptop, phone, device = _two_devices(client, db)
    # The laptop signed in 20 minutes ago: its refresh token holds that sign-in's time.
    signed_in = _ago(20)
    db.refresh_tokens.update_one({"token_hash": _sha(laptop["refresh_token"])},
                                 {"$set": {"session_claims.auth_time": signed_in}})
    renewed = _refresh(client, laptop["refresh_token"])
    assert _claims(renewed["token"])["auth_time"] == signed_in
    again = _refresh(client, renewed["refresh_token"])
    assert _claims(again["token"])["auth_time"] == signed_in
    _refused(_report(client, again["token"], {"refresh_token": again["refresh_token"]}, device))
    _nothing_happened(client, db, phone)


# --- the 15 minutes, the missing time, and the second factor ---------------------------------------------------------

def test_a_sign_in_within_15_minutes_can_report_and_an_older_one_cannot(client, isolated_app_database):
    db = isolated_app_database
    user, laptop, phone, device = _two_devices(client, db)
    _refused(_report(client, _token(user, amr=["pwd"], auth_time=_ago(16)), laptop, device))
    _nothing_happened(client, db, phone)
    reported = _report(client, _token(user, amr=["pwd"], auth_time=_ago(14)), laptop, device)
    assert reported.status_code == 200, reported.text
    assert db.device_clear_requests.count_documents({"state": "pending"}) == 1


def test_a_token_with_no_sign_in_time_counts_as_not_recent(client, isolated_app_database):
    db = isolated_app_database
    user, laptop, phone, device = _two_devices(client, db)
    _refused(_report(client, _token(user), laptop, device))
    _refused(_report(client, _token(user, amr=["pwd"]), laptop, device))
    # Refused before the device is looked up: the answer does not tell whether a device is on the list.
    _refused(_report(client, _token(user), laptop, {"id": "not-a-device"}))
    _nothing_happened(client, db, phone)


def test_with_a_second_factor_only_a_sign_in_that_used_it_can_report(client, isolated_app_database):
    db = isolated_app_database
    user, laptop, phone, device = _two_devices(client, db)
    db.users.update_one({"id": user["id"]}, {"$set": {"mfa_enabled": True}})
    now = _ago(0)
    _refused(_report(client, _token(user, amr=["pwd"], auth_time=now), laptop, device))
    # A remembered device skipped the code at this sign-in: it does not show the second factor.
    _refused(_report(client, _token(user, amr=["pwd", "device"], auth_time=now), laptop, device))
    _refused(_report(client, _token(user, amr=["google"], auth_time=now), laptop, device))
    _nothing_happened(client, db, phone)
    reported = _report(client, _token(user, amr=["pwd", "otp"], auth_time=now), laptop, device)
    assert reported.status_code == 200, reported.text


def test_a_recovery_code_shows_the_second_factor(client, isolated_app_database):
    db = isolated_app_database
    user, laptop, phone, device = _two_devices(client, db)
    db.users.update_one({"id": user["id"]}, {"$set": {"mfa_enabled": True}})
    reported = _report(client, _token(user, amr=["google", "recovery"], auth_time=_ago(0)), laptop, device)
    assert reported.status_code == 200, reported.text

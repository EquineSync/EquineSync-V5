"""FF-03-R003 (visible session lifecycle), clause 1: each signed-in device says when it signed in, how, and when it
signs out if it isn't used (IDENTITY_FEATURES=session_details).

``GET /api/auth/devices`` lists each device's current session (core/lost_device.live_sessions). With the switch on, a
row also carries:
- ``signed_in_at``: when that device signed in, kept through renewals (the session's ``auth_time``);
- ``signed_in_with``: the sign-in's factors, from a closed list: a password (``pwd``) or Google, then a code
  (``otp``), a recovery code or a remembered device. Anything else is left out;
- ``ends_at``: when the session ends if the device doesn't renew it (the refresh token's expiry). An account with a
  platform role gets none: its privileged session ends sooner, by its own rules, and the admin session bar says when.

With the switch off a row is exactly as before. No address is ever shown.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

import pytest

from core import lost_device
from core.auth import create_token
from privileged_session_support import establish_privileged_session

BARN = "barn-devices"
TODAY = {"id", "label", "active_at", "signed_in", "hint"}
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Version/17.0 Safari/605.1.15"


def _now():
    return datetime.now(timezone.utc)


def _person(db, uid, **extra):
    db.users.insert_one({"id": uid, "barn_id": BARN, "role": "horse_owner", "full_name": uid, "email_verified": True,
                         "email": f"{uid}@example.invalid", "account_status": "active", "role_status": "active",
                         "session_version": 0, **extra})


def _session(db, uid, *, rid, claims, created=None, expires=None):
    created = created or _now() - timedelta(hours=2)
    expires = expires or _now() + timedelta(days=29)
    db.refresh_tokens.insert_one({
        "id": rid, "user_id": uid, "session_version": 0, "token_hash": hashlib.sha256(rid.encode()).hexdigest(),
        "created_at": created.isoformat(), "expires_at": expires.isoformat(), "revoked": False, "rotated_to": None,
        "user_agent": UA, "ip": "203.0.113.9", "session_claims": claims})
    return created.isoformat(), expires.isoformat()


def _devices(client, uid, headers=None):
    got = client.get("/api/auth/devices", headers=headers or {
        "Authorization": "Bearer " + create_token(uid, "horse_owner", BARN)})
    assert got.status_code == 200, got.text
    return {row["id"]: row for row in got.json()["devices"]}


def _switch(monkeypatch, on):
    monkeypatch.setenv("IDENTITY_FEATURES", lost_device.DETAILS_FEATURE if on else "")


@pytest.fixture
def owner(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Synthetic Barn", "status": "active"})
    _person(db, "dev-owner")
    return db


def test_the_switch_is_its_own_token():
    assert lost_device.details_enabled({"IDENTITY_FEATURES": "audit_context, session_details"}) is True
    assert lost_device.details_enabled({"IDENTITY_FEATURES": "audit_context"}) is False
    assert lost_device.details_enabled({}) is False


def test_with_the_switch_off_a_device_row_is_as_before(client, owner, monkeypatch):
    _switch(monkeypatch, False)
    _session(owner, "dev-owner", rid="r-pwd-otp", claims={"sid": "s1", "amr": ["pwd", "otp"],
                                                         "auth_time": (_now() - timedelta(days=3)).isoformat()})
    assert set(_devices(client, "dev-owner")["r-pwd-otp"]) == TODAY


def test_a_device_says_when_and_how_it_signed_in_and_when_it_signs_out_unused(client, owner, monkeypatch):
    _switch(monkeypatch, True)
    first = (_now() - timedelta(days=3)).isoformat()
    _, ends = _session(owner, "dev-owner", rid="r-pwd-otp", claims={"sid": "s1", "amr": ["pwd", "otp"],
                                                                    "auth_time": first})
    row = _devices(client, "dev-owner")["r-pwd-otp"]
    assert set(row) == TODAY | {"signed_in_at", "signed_in_with", "ends_at"}
    assert (row["signed_in_at"], row["signed_in_with"], row["ends_at"]) == (first, ["pwd", "otp"], ends)


@pytest.mark.parametrize("amr, shown", [
    (["google"], ["google"]),
    (["pwd", "device"], ["pwd", "device"]),
    (["google", "recovery"], ["google", "recovery"]),
    (["otp", "pwd"], ["pwd", "otp"]),             # the first factor first, whatever the order kept
    (["pwd", "hwk", "otp"], ["pwd", "otp"]),      # a factor not on the list is left out
    ("pwd", []),                                  # not a list: nothing known
])
def test_the_sign_in_methods_come_from_a_closed_list(client, owner, monkeypatch, amr, shown):
    _switch(monkeypatch, True)
    _session(owner, "dev-owner", rid="r-1", claims={"sid": "s1", "amr": amr, "auth_time": _now().isoformat()})
    assert _devices(client, "dev-owner")["r-1"]["signed_in_with"] == shown


def test_a_session_with_no_claims_says_when_its_row_began_and_names_no_method(client, owner, monkeypatch):
    _switch(monkeypatch, True)
    began, _ = _session(owner, "dev-owner", rid="r-old", claims=None)
    row = _devices(client, "dev-owner")["r-old"]
    assert (row["signed_in_at"], row["signed_in_with"]) == (began, [])


def test_a_platform_role_holder_is_given_no_end_time(client, owner, monkeypatch):
    _switch(monkeypatch, True)
    _person(owner, "dev-staff", role="admin", platform_role="support_admin")
    _session(owner, "dev-staff", rid="r-staff", claims={"sid": "s9", "amr": ["pwd", "otp"],
                                                       "auth_time": _now().isoformat()})
    headers = {"Authorization": "Bearer " + establish_privileged_session(owner, "dev-staff", role="admin",
                                                                         barn_id=BARN)}
    row = _devices(client, "dev-staff", headers)["r-staff"]
    assert ("ends_at" in row, row.get("signed_in_with")) == (False, ["pwd", "otp"])


def test_no_address_is_ever_served(client, owner, monkeypatch):
    _switch(monkeypatch, True)
    _session(owner, "dev-owner", rid="r-ip", claims={"sid": "s1", "amr": ["pwd"], "auth_time": _now().isoformat()})
    got = client.get("/api/auth/devices", headers={"Authorization": "Bearer " + create_token("dev-owner",
                                                                                            "horse_owner", BARN)})
    assert "203.0.113.9" not in got.text

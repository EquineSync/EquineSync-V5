"""FF-39-R012: suspending an account turns off push on every device of that person, as sign out everywhere
does, in-process against the real app and a replica-set database.

Phone dispatch already skips an account that is not current (core/phone_notifications.py), so nothing is sent
while the account is suspended. Without this, the tokens stayed enabled, and a reactivated account's old
devices received again although nobody had signed in on them."""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
from _signup_fixtures import signup_fields  # noqa: E402
from core import admin_action_claims as claims  # noqa: E402
from privileged_session_support import establish_privileged_session  # noqa: E402


def _signup(client, prefix="susp"):
    email = f"{prefix}_{uuid.uuid4().hex[:10]}@example.com"
    r = client.post("/api/auth/signup", json={"email": email, "password": "securepass1", "full_name": "Suspension Test",
                                              "role": "horse_owner", **signup_fields("horse_owner")})
    assert r.status_code == 200, r.text
    return r.json()


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def _push(client, token, name, platform):
    raw = f"{name}-{'0' * 64}"   # a registration token is at least 64 characters (core/fcm_push.valid_fcm_token)
    r = client.post("/api/notifications/push-token", headers=_bearer(token), json={
        "provider": "fcm", "push_token": raw, "platform": platform, "device_id": raw, "enabled": True})
    assert r.status_code == 200, r.text


def _platform_admin(client, db):
    admin = _signup(client, "padm")["user"]
    db.users.update_one({"id": admin["id"]}, {"$set": {"platform_role": "platform_admin"}})
    return establish_privileged_session(db, admin["id"])


def _paywall_off(monkeypatch):
    from core import paywall_gate
    monkeypatch.setenv(paywall_gate.DISABLE_ENV, "1")


def _rows(db, user_id):
    return list(db.push_device_tokens.find({"user_id": user_id}, {"_id": 0}))


def test_suspending_an_account_turns_off_push_on_every_device_and_nobody_elses(client, isolated_app_database,
                                                                                monkeypatch):
    _paywall_off(monkeypatch)
    db = isolated_app_database
    person = _signup(client)
    _push(client, person["token"], "susp-phone", "ios")
    _push(client, person["token"], "susp-tablet", "android")
    other = _signup(client, "other")
    _push(client, other["token"], "other-phone", "ios")
    admin_token = _platform_admin(client, db)
    assert [r["enabled"] for r in _rows(db, person["user"]["id"])] == [True, True]

    r = client.post(f"/api/admin/portal/users/{person['user']['id']}/suspend",
                    headers={**_bearer(admin_token), claims.HEADER: f"susp-{uuid.uuid4().hex}"})
    assert r.status_code == 200, r.text
    assert db.users.find_one({"id": person["user"]["id"]})["account_status"] == "suspended"

    rows = _rows(db, person["user"]["id"])
    assert len(rows) == 2
    assert all(row["enabled"] is False for row in rows)
    assert {row["disabled_reason"] for row in rows} == {"account_suspended"}
    assert all(row.get("disabled_at") for row in rows)
    # Someone else's device is untouched.
    [theirs] = _rows(db, other["user"]["id"])
    assert theirs["enabled"] is True and "disabled_reason" not in theirs


def test_reactivation_leaves_the_devices_off_until_they_register_again(client, isolated_app_database, monkeypatch):
    _paywall_off(monkeypatch)
    db = isolated_app_database
    person = _signup(client)
    _push(client, person["token"], "react-phone", "ios")
    admin_token = _platform_admin(client, db)
    uid = person["user"]["id"]
    assert client.post(f"/api/admin/portal/users/{uid}/suspend",
                       headers={**_bearer(admin_token), claims.HEADER: f"susp-{uuid.uuid4().hex}"}).status_code == 200
    r = client.post(f"/api/admin/portal/users/{uid}/reactivate",
                    headers={**_bearer(admin_token), claims.HEADER: f"react-{uuid.uuid4().hex}"})
    assert r.status_code == 200, r.text
    assert db.users.find_one({"id": uid})["account_status"] == "active"
    [row] = _rows(db, uid)
    assert row["enabled"] is False and row["disabled_reason"] == "account_suspended"

    # Signing in again on the phone registers it again, and that alone turns it back on.
    login = client.post("/api/auth/login", json={"email": person["user"]["email"], "password": "securepass1"})
    assert login.status_code == 200, login.text
    _push(client, login.json()["token"], "react-phone", "ios")
    [row] = _rows(db, uid)
    assert row["enabled"] is True and "disabled_reason" not in row

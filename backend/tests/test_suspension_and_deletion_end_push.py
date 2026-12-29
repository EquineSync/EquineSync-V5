"""FF-39-R012: suspending or deleting an account turns off push on every device of that person, as sign out
everywhere does, in-process against the real app and a replica-set database.

Phone dispatch already skips an account that is not current (core/phone_notifications.py), so nothing is sent
while the account is suspended or deleted. Without this, the tokens stayed enabled: a reactivated account's old
devices received again although nobody had signed in on them, and a deleted account kept enabled tokens that no
sign-in would ever replace."""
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


# --- deletion --------------------------------------------------------------------------------------------------------

class _NoStripe:
    """An account with no Stripe customer and no plan makes no Stripe call (tests/test_account_deletion_billing.py);
    any call here fails the test."""

    def __getattr__(self, name):
        raise AssertionError(f"no Stripe call expected, got .{name}")


def _no_stripe(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_deletion_ends_push")
    monkeypatch.setattr("routes.account.stripe_client", lambda *a, **k: _NoStripe())


def test_deleting_your_own_account_turns_off_push_on_every_device_and_nobody_elses(client, isolated_app_database,
                                                                                   monkeypatch):
    _paywall_off(monkeypatch)
    _no_stripe(monkeypatch)
    db = isolated_app_database
    person = _signup(client, "leaver")
    _push(client, person["token"], "leaver-phone", "ios")
    _push(client, person["token"], "leaver-tablet", "android")
    other = _signup(client, "stayer")
    _push(client, other["token"], "stayer-phone", "ios")

    r = client.post("/api/account/delete", headers=_bearer(person["token"]), json={"confirm": True})
    assert r.status_code == 200, r.text
    assert db.users.find_one({"id": person["user"]["id"]})["account_status"] == "deleted"

    rows = _rows(db, person["user"]["id"])
    assert len(rows) == 2
    assert all(row["enabled"] is False for row in rows)
    assert {row["disabled_reason"] for row in rows} == {"account_deleted"}
    assert all(row.get("disabled_at") for row in rows)
    [theirs] = _rows(db, other["user"]["id"])
    assert theirs["enabled"] is True and "disabled_reason" not in theirs


def _barn_admin_and_member(db):
    """A barn admin and a member of the same barn, as tests/test_account_deletion_billing.py builds them."""
    from core.auth import create_token, hash_pwd
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"
    people = {}
    for key, role in (("admin", "admin"), ("member", "horse_owner")):
        uid = f"{key}_{uuid.uuid4().hex[:8]}"
        db.users.insert_one({"id": uid, "email": f"{uid}@example.com", "full_name": f"Synthetic {key}", "role": role,
                             "barn_id": barn_id, "password_hash": hash_pwd("securepass1"), "email_verified": True,
                             "account_status": "active"})
        people[key] = {"id": uid, "token": create_token(uid, role, barn_id)}
    return people


def test_a_barn_admin_deleting_a_member_turns_off_the_member_s_push_only(client, isolated_app_database, monkeypatch):
    _paywall_off(monkeypatch)
    _no_stripe(monkeypatch)
    db = isolated_app_database
    people = _barn_admin_and_member(db)
    _push(client, people["member"]["token"], "member-phone", "ios")
    _push(client, people["admin"]["token"], "admin-phone", "android")

    r = client.post(f"/api/account/{people['member']['id']}/delete", headers=_bearer(people["admin"]["token"]),
                    json={"confirm": True})
    assert r.status_code == 200, r.text
    assert db.users.find_one({"id": people["member"]["id"]})["account_status"] == "deleted"

    [row] = _rows(db, people["member"]["id"])
    assert row["enabled"] is False and row["disabled_reason"] == "account_deleted" and row.get("disabled_at")
    [admins] = _rows(db, people["admin"]["id"])
    assert admins["enabled"] is True and "disabled_reason" not in admins


def test_a_deletion_still_answers_as_done_when_its_devices_cannot_be_turned_off(client, isolated_app_database,
                                                                                monkeypatch, caplog):
    """The account is already deleted when its devices are turned off, so a failure there is logged, never a 500."""
    _paywall_off(monkeypatch)
    _no_stripe(monkeypatch)
    db = isolated_app_database
    person = _signup(client, "leaver")
    _push(client, person["token"], "leaver-phone", "ios")

    async def fails(*_a, **_k):
        raise RuntimeError("push tokens unreachable")
    monkeypatch.setattr("core.lost_device.end_push", fails)
    try:
        r = client.post("/api/account/delete", headers=_bearer(person["token"]), json={"confirm": True})
        status = r.status_code
    except Exception as exc:                                   # the error reached the caller: a 500, not a refusal
        status = repr(exc)
    assert status == 200
    assert db.users.find_one({"id": person["user"]["id"]})["account_status"] == "deleted"
    assert "device push tokens of deleted account" in caplog.text

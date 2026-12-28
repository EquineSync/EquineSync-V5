"""FF-03-R003 (2): the devices remembered for two-step sign-in are listed, with IDENTITY_FEATURES=session_details.

GET /auth/devices adds ``remembered``: each remembered device that hasn't expired, newest first, with an id derived
from its digest, its device label, when it was remembered and until when. It never serves the digest the sign-in
compares, nor the address the entry keeps. With the switch off the answer is as before.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

import pytest

from core import lost_device
from core.auth import create_token

BARN = "barn-remembered"
MAC = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Version/17.0 Safari/605.1.15"
PHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Version/17.0 Mobile Safari/604.1"
ADDRESS = "203.0.113.9"


def _at(days):
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


def _entry(jti, *, made, until, ua=MAC):
    return {"hash": hashlib.sha256(jti.encode()).hexdigest(), "created_at": _at(made), "expires_at": _at(until),
            "user_agent": ua, "ip": ADDRESS}


@pytest.fixture
def owner(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Synthetic Barn", "status": "active"})
    db.users.insert_one({"id": "rem-owner", "barn_id": BARN, "role": "horse_owner", "full_name": "Rem Owner",
                         "email": "rem-owner@example.invalid", "email_verified": True, "account_status": "active",
                         "role_status": "active", "session_version": 0, "mfa_enabled": True,
                         "mfa_trusted_devices": [_entry("old-mac", made=-20, until=10),
                                                 _entry("new-phone", made=-2, until=28, ua=PHONE),
                                                 _entry("gone", made=-40, until=-10)]})
    return db


def _get(client):
    got = client.get("/api/auth/devices", headers={"Authorization": "Bearer " + create_token("rem-owner", "horse_owner", BARN)})
    assert got.status_code == 200, got.text
    return got.json()


def _switch(monkeypatch, on):
    monkeypatch.setenv("IDENTITY_FEATURES", lost_device.DETAILS_FEATURE if on else "")


def test_the_remembered_devices_are_listed_newest_first_without_the_expired_one(client, owner, monkeypatch):
    _switch(monkeypatch, True)
    stored = owner.users.find_one({"id": "rem-owner"})["mfa_trusted_devices"]
    listed = _get(client)["remembered"]
    assert [(d["label"], d["remembered_at"], d["until"]) for d in listed] == [
        (lost_device.device_label(PHONE), stored[1]["created_at"], stored[1]["expires_at"]),
        (lost_device.device_label(MAC), stored[0]["created_at"], stored[0]["expires_at"])]
    assert [d["id"] for d in listed] == [lost_device.remembered_id(stored[1]["hash"]),
                                         lost_device.remembered_id(stored[0]["hash"])]
    assert all(set(d) == {"id", "label", "remembered_at", "until"} for d in listed)


def test_the_list_serves_neither_the_digest_nor_the_address(client, owner, monkeypatch):
    _switch(monkeypatch, True)
    body = str(_get(client))
    for entry in owner.users.find_one({"id": "rem-owner"})["mfa_trusted_devices"]:
        assert entry["hash"] not in body and entry["hash"][:16] not in body
    assert ADDRESS not in body


def test_with_the_switch_off_the_answer_is_as_before(client, owner, monkeypatch):
    _switch(monkeypatch, False)
    assert set(_get(client)) == {"devices", "clearing"}


def test_signing_out_everywhere_forgets_them_and_the_list_says_so(client, owner, monkeypatch):
    _switch(monkeypatch, True)
    assert len(_get(client)["remembered"]) == 2
    headers = {"Authorization": "Bearer " + create_token("rem-owner", "horse_owner", BARN)}
    assert client.post("/api/auth/logout-all", headers=headers).status_code == 200
    got = client.get("/api/auth/devices", headers={"Authorization": "Bearer " + create_token(   # after its bump
        "rem-owner", "horse_owner", BARN, session_version=1)})
    assert got.status_code == 200 and got.json()["remembered"] == [], got.text


def test_an_account_with_none_lists_none(client, owner, monkeypatch):
    _switch(monkeypatch, True)
    owner.users.update_one({"id": "rem-owner"}, {"$unset": {"mfa_trusted_devices": ""}})
    assert _get(client)["remembered"] == []


def test_a_malformed_entry_is_left_out():
    user = {"mfa_trusted_devices": [{"hash": "", "expires_at": _at(5)}, {"hash": "x"}, "junk",
                                    {"hash": "ok", "expires_at": _at(5), "created_at": _at(-1)}]}
    assert [d["id"] for d in lost_device.remembered_devices(user)] == [lost_device.remembered_id("ok")]


def test_a_platform_role_holder_lists_none_since_its_sign_in_always_asks_for_the_code(client, owner, monkeypatch):
    """P01-D (D-03 (2)): a remembered device never stands in for the second factor on a platform-role account."""
    _switch(monkeypatch, True)
    owner.users.update_one({"id": "rem-owner"}, {"$set": {"platform_role": "support_admin"}})
    from core import privileged_session
    monkeypatch.setattr(privileged_session, "enforce", lambda user: {"ok": True})
    monkeypatch.setattr(privileged_session, "touch_activity", lambda user, db=None: None)
    assert _get(client)["remembered"] == []

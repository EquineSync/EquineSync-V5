"""FF-39-R009 (lost device) and FF-39-R012 (sign-out ends a device's push), in-process against the real app.

Reporting a device lost signs the person out on every device, stops push to them, and asks that one device to
clear what the app keeps on it when it next connects. The clearing is tracked apart from the sign-out: it reads
pending until the device itself confirms it, because a device that never connects again may keep its copy."""
from __future__ import annotations

import hashlib
import sys
import uuid
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
from _signup_fixtures import signup_fields  # noqa: E402
from core.lost_device import device_label  # noqa: E402

PHONE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
            "Version/18.1 Mobile/15E148 Safari/604.1")
LAPTOP_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
             "Chrome/131.0.0.0 Safari/537.36")


def _sha(raw):
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _signup(client):
    email = f"lost_{uuid.uuid4().hex[:10]}@example.com"
    r = client.post("/api/auth/signup", json={"email": email, "password": "securepass1", "full_name": "Lost Device",
                                              "role": "horse_owner", **signup_fields("horse_owner")})
    assert r.status_code == 200, r.text
    return email


def _login(client, email, ua):
    r = client.post("/api/auth/login", json={"email": email, "password": "securepass1"}, headers={"User-Agent": ua})
    assert r.status_code == 200, r.text
    return r.json()


def _bearer(session):
    return {"Authorization": f"Bearer {session['token']}"}


def _paywall_off(monkeypatch):
    # A self-signed-up owner has no payment method, and the paywall refuses its push registration (402). That refusal
    # is not what these tests check, so they register push with the paywall off.
    from core import paywall_gate
    monkeypatch.setenv(paywall_gate.DISABLE_ENV, "1")


def _push(client, session, token, platform):
    token = f"{token}-{'0' * 64}"   # a registration token is at least 64 characters (core/fcm_push.valid_fcm_token)
    r = client.post("/api/notifications/push-token", headers=_bearer(session), json={
        "provider": "fcm", "push_token": token, "platform": platform, "device_id": token, "enabled": True})
    assert r.status_code == 200, r.text


def _check(client, raw):
    r = client.post("/api/auth/device-clear", json={"refresh_token": raw})
    assert r.status_code == 200, r.text
    return r.json()


def _row(devices, raw):
    return next(d for d in devices if _sha(raw).startswith(d["hint"]))


def test_devices_are_named_by_browser_and_system():
    assert device_label(PHONE_UA) == "Safari on iPhone"
    assert device_label(LAPTOP_UA) == "Chrome on Mac"
    assert device_label("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0") == "Edge on Windows"
    assert device_label("Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0") == "Firefox on Linux"
    # The phone app's web view names no browser.
    assert device_label("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
                        "Mobile/15E148") == "App on iPhone"
    assert device_label("Mozilla/5.0 (Linux; Android 15; Pixel 9; wv) AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Version/4.0 Chrome/131.0.0.0 Mobile Safari/537.36") == "App on Android"
    assert device_label("") == "Unknown device"
    assert device_label(None) == "Unknown device"
    assert device_label("testclient") == "Unknown device"


def test_sign_out_everywhere_stops_push_on_every_device(client, isolated_app_database, monkeypatch):
    _paywall_off(monkeypatch)
    db = isolated_app_database
    email = _signup(client)
    laptop = _login(client, email, LAPTOP_UA)
    phone = _login(client, email, PHONE_UA)
    _push(client, laptop, "push-laptop-1", "android")
    _push(client, phone, "push-phone-1", "ios")
    someone_else = _login(client, _signup(client), PHONE_UA)
    _push(client, someone_else, "push-other-1", "ios")

    assert client.post("/api/auth/logout-all", headers=_bearer(laptop)).status_code == 200

    mine = list(db.push_device_tokens.find({"user_id": laptop["user"]["id"]}))
    assert len(mine) == 2
    assert all(row["enabled"] is False and row["disabled_reason"] == "signed_out_everywhere" for row in mine)
    assert db.push_device_tokens.find_one({"user_id": someone_else["user"]["id"]})["enabled"] is True


def test_a_lost_phone_is_signed_out_asked_to_clear_and_counted_cleared_only_once_it_confirms(
        client, isolated_app_database, monkeypatch):
    _paywall_off(monkeypatch)
    db = isolated_app_database
    email = _signup(client)
    laptop = _login(client, email, LAPTOP_UA)
    phone = _login(client, email, PHONE_UA)
    _push(client, phone, "push-phone-2", "ios")

    r = client.get("/api/auth/devices", headers=_bearer(laptop))
    assert r.status_code == 200, r.text
    listing = r.json()
    assert listing["clearing"] == []
    row = _row(listing["devices"], phone["refresh_token"])
    assert row["label"] == "Safari on iPhone" and row["active_at"]
    # The list names the device and when it was last active: no address, no token.
    assert set(row) == {"id", "label", "active_at", "signed_in", "hint"} and row["signed_in"] is True
    assert phone["refresh_token"] not in r.text and laptop["refresh_token"] not in r.text
    assert _check(client, phone["refresh_token"]) == {"clear": False}   # nothing is cleared before it is asked

    r = client.post(f"/api/auth/devices/{row['id']}/lost", json={"refresh_token": laptop["refresh_token"]},
                    headers=_bearer(laptop))
    assert r.status_code == 200, r.text
    assert r.json()["clearing"]["label"] == "Safari on iPhone" and r.json()["clearing"]["state"] == "pending"

    # Every session ends, this one included, and the phone's notifications stop.
    for session in (laptop, phone):
        assert client.get("/api/auth/me", headers=_bearer(session)).status_code == 401
        assert client.post("/api/auth/refresh", json={"refresh_token": session["refresh_token"]}).status_code in (401, 403)
    assert db.push_device_tokens.find_one({"user_id": phone["user"]["id"]})["enabled"] is False

    # Only the phone is asked. The laptop, signed out with it, is told to ask again (it can still be reported); an
    # unknown token is answered as one that was not asked.
    assert _check(client, laptop["refresh_token"]) == {"clear": False, "ask_again": True}
    assert _check(client, "unknown-" + "x" * 56) == {"clear": False}
    assert _check(client, phone["refresh_token"]) == {"clear": True}

    # Signed in again, the person sees the clearing waiting, not done.
    again = _login(client, email, LAPTOP_UA)
    waiting = client.get("/api/auth/devices", headers=_bearer(again)).json()["clearing"]
    assert [(c["label"], c["state"], c["cleared_at"]) for c in waiting] == [("Safari on iPhone", "pending", None)]

    # A confirmation carrying another device's token changes nothing, and is answered the same way.
    assert client.post("/api/auth/device-clear/done", json={"refresh_token": laptop["refresh_token"]}).json() == {"ok": True}
    assert db.device_clear_requests.find_one({"user_id": again["user"]["id"]})["state"] == "pending"

    assert client.post("/api/auth/device-clear/done", json={"refresh_token": phone["refresh_token"]}).json() == {"ok": True}
    done = client.get("/api/auth/devices", headers=_bearer(again)).json()["clearing"]
    assert len(done) == 1 and done[0]["state"] == "cleared" and done[0]["cleared_at"]
    assert _check(client, phone["refresh_token"]) == {"clear": False}   # asked once, cleared once

    user_id = again["user"]["id"]
    assert db.audit_log.count_documents({"action": "auth.lost_device", "resource_id": user_id}) == 1
    assert db.audit_log.count_documents({"action": "auth.lost_device.cleared", "resource_id": user_id}) == 1
    # The confirmation is filed where the report was: under the person's own barn.
    reported = db.audit_log.find_one({"action": "auth.lost_device", "resource_id": user_id})
    confirmed = db.audit_log.find_one({"action": "auth.lost_device.cleared", "resource_id": user_id})
    assert confirmed.get("barn_id") == reported.get("barn_id")


def test_report_lost_refuses_this_device_an_expired_session_and_someone_elses(client, isolated_app_database):
    db = isolated_app_database
    email = _signup(client)
    laptop = _login(client, email, LAPTOP_UA)
    phone = _login(client, email, PHONE_UA)
    devices = client.get("/api/auth/devices", headers=_bearer(laptop)).json()["devices"]
    this_one = _row(devices, laptop["refresh_token"])

    lost = lambda row: client.post(f"/api/auth/devices/{row['id']}/lost",  # noqa: E731
                                   json={"refresh_token": laptop["refresh_token"]}, headers=_bearer(laptop))
    assert lost(this_one).status_code == 409

    someone_else = _login(client, _signup(client), PHONE_UA)
    theirs = client.get("/api/auth/devices", headers=_bearer(someone_else)).json()["devices"][0]
    assert lost(theirs).status_code == 404

    # A session past its 30 days is no device to clear: its token can no longer be presented.
    old = _row(devices, phone["refresh_token"])
    db.refresh_tokens.update_one({"id": old["id"]}, {"$set": {"expires_at": "2026-01-01T00:00:00+00:00"}})
    assert lost(old).status_code == 404

    # Nothing was asked and nobody was signed out.
    assert db.device_clear_requests.count_documents({}) == 0
    assert client.get("/api/auth/me", headers=_bearer(laptop)).status_code == 200
    assert client.get("/api/auth/me", headers=_bearer(someone_else)).status_code == 200


def test_a_row_renewed_after_the_list_was_read_reports_the_device_it_became(client, isolated_app_database):
    db = isolated_app_database
    email = _signup(client)
    laptop = _login(client, email, LAPTOP_UA)
    phone = _login(client, email, PHONE_UA)
    listed = _row(client.get("/api/auth/devices", headers=_bearer(laptop)).json()["devices"], phone["refresh_token"])
    renewed = client.post("/api/auth/refresh", json={"refresh_token": phone["refresh_token"]}).json()
    r = client.post(f"/api/auth/devices/{listed['id']}/lost", json={"refresh_token": laptop["refresh_token"]},
                    headers=_bearer(laptop))
    assert r.status_code == 200, r.text
    assert db.device_clear_requests.find_one({})["token_hash"] == _sha(renewed["refresh_token"])
    assert _check(client, renewed["refresh_token"]) == {"clear": True}


def test_a_device_signed_out_with_the_others_can_still_be_reported_and_so_can_a_second_one(client, isolated_app_database):
    db = isolated_app_database
    email = _signup(client)
    laptop = _login(client, email, LAPTOP_UA)
    phone = _login(client, email, PHONE_UA)
    tablet = _login(client, email, "Mozilla/5.0 (iPad; CPU OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
                                   "Version/18.1 Mobile/15E148 Safari/604.1")
    # The owner's first move is sign out everywhere; the phone's copy is still on it, locked.
    assert client.post("/api/auth/logout-all", headers=_bearer(laptop)).status_code == 200
    laptop = _login(client, email, LAPTOP_UA)
    devices = client.get("/api/auth/devices", headers=_bearer(laptop)).json()["devices"]
    phone_row, tablet_row = _row(devices, phone["refresh_token"]), _row(devices, tablet["refresh_token"])
    assert phone_row["signed_in"] is False and tablet_row["signed_in"] is False
    assert _row(devices, laptop["refresh_token"])["signed_in"] is True

    report = lambda row, me: client.post(f"/api/auth/devices/{row['id']}/lost",  # noqa: E731
                                         json={"refresh_token": me["refresh_token"]}, headers=_bearer(me))
    assert report(phone_row, laptop).status_code == 200
    laptop = _login(client, email, LAPTOP_UA)   # the report signed this device out too
    assert report(tablet_row, laptop).status_code == 200
    # Reporting the phone again keeps the one request it has.
    laptop = _login(client, email, LAPTOP_UA)
    assert report(phone_row, laptop).status_code == 200
    assert db.device_clear_requests.count_documents({"token_hash": _sha(phone["refresh_token"])}) == 1

    assert _check(client, phone["refresh_token"]) == {"clear": True}
    assert _check(client, tablet["refresh_token"]) == {"clear": True}
    client.post("/api/auth/device-clear/done", json={"refresh_token": phone["refresh_token"]})
    laptop = _login(client, email, LAPTOP_UA)
    states = {c["label"]: c["state"] for c in client.get("/api/auth/devices", headers=_bearer(laptop)).json()["clearing"]}
    assert states == {"Safari on iPhone": "cleared", "Safari on iPad": "pending"}


def test_a_device_signed_out_with_the_others_is_told_to_ask_again_while_it_can_still_be_reported(
        client, isolated_app_database):
    db = isolated_app_database
    email = _signup(client)
    laptop = _login(client, email, LAPTOP_UA)
    phone = _login(client, email, PHONE_UA)
    tablet = _login(client, email, PHONE_UA)
    assert _check(client, phone["refresh_token"]) == {"clear": False}   # still signed in: nothing to keep
    assert client.post("/api/auth/logout-all", headers=_bearer(laptop)).status_code == 200

    # The phone connects after sign out everywhere: it is refused, and told to keep asking.
    assert _check(client, phone["refresh_token"]) == {"clear": False, "ask_again": True}
    assert _check(client, "unknown-" + "x" * 56) == {"clear": False}
    # A row past its expiry can no longer be reported, so it is not told to ask again.
    db.refresh_tokens.update_one({"token_hash": _sha(tablet["refresh_token"])},
                                 {"$set": {"expires_at": "2000-01-01T00:00:00+00:00"}})
    assert _check(client, tablet["refresh_token"]) == {"clear": False}

    # Reported lost after it connected: its next question is answered yes.
    again = _login(client, email, LAPTOP_UA)
    devices = client.get("/api/auth/devices", headers=_bearer(again)).json()["devices"]
    r = client.post(f"/api/auth/devices/{_row(devices, phone['refresh_token'])['id']}/lost",
                    json={"refresh_token": again["refresh_token"]}, headers=_bearer(again))
    assert r.status_code == 200, r.text
    assert _check(client, phone["refresh_token"]) == {"clear": True}


def test_a_password_reset_leaves_every_device_on_the_list_so_a_lost_one_can_be_reported(client, isolated_app_database):
    from datetime import datetime, timedelta, timezone
    from core import auth_tokens
    db = isolated_app_database
    email = _signup(client)
    phone = _login(client, email, PHONE_UA)
    person = db.users.find_one({"email": email})
    raw = "reset-" + uuid.uuid4().hex
    now = datetime.now(timezone.utc)
    db.auth_tokens.insert_one({
        "id": uuid.uuid4().hex, "user_id": person["id"], "purpose": auth_tokens.PURPOSE_PASSWORD_RESET,
        "token_hash": auth_tokens._hash(raw), "created_at": now.isoformat(),
        "expires_at": (now + timedelta(hours=1)).isoformat(), "used": False,
        "session_version": auth_tokens.epoch(person.get("session_version", 0))})
    r = client.post("/api/auth/reset-password", json={"token": raw, "new_password": "securepass2"})
    assert r.status_code == 200, r.text
    assert client.post("/api/auth/refresh", json={"refresh_token": phone["refresh_token"]}).status_code in (401, 403)
    assert _check(client, phone["refresh_token"]) == {"clear": False, "ask_again": True}

    r = client.post("/api/auth/login", json={"email": email, "password": "securepass2"}, headers={"User-Agent": LAPTOP_UA})
    assert r.status_code == 200, r.text
    laptop = r.json()
    row = _row(client.get("/api/auth/devices", headers=_bearer(laptop)).json()["devices"], phone["refresh_token"])
    assert row["signed_in"] is False
    r = client.post(f"/api/auth/devices/{row['id']}/lost", json={"refresh_token": laptop["refresh_token"]},
                    headers=_bearer(laptop))
    assert r.status_code == 200, r.text
    assert _check(client, phone["refresh_token"]) == {"clear": True}


def test_a_report_made_while_working_in_another_barn_is_filed_beside_its_confirmation(client, isolated_app_database):
    db = isolated_app_database
    email = _signup(client)
    laptop = _login(client, email, LAPTOP_UA)
    phone = _login(client, email, PHONE_UA)
    user_id = laptop["user"]["id"]
    other = "barn_lost_device_other"
    db.account_memberships.insert_one({"id": uuid.uuid4().hex, "user_id": user_id, "barn_id": other, "role": "barn_staff",
                                       "membership_status": "active", "account_type": "facility", "role_status": "active"})
    there = {**_bearer(laptop), "X-Active-Barn": other}
    devices = client.get("/api/auth/devices", headers=there).json()["devices"]
    r = client.post(f"/api/auth/devices/{_row(devices, phone['refresh_token'])['id']}/lost",
                    json={"refresh_token": laptop["refresh_token"]}, headers=there)
    assert r.status_code == 200, r.text
    assert client.post("/api/auth/device-clear/done", json={"refresh_token": phone["refresh_token"]}).json() == {"ok": True}

    reported = db.audit_log.find_one({"action": "auth.lost_device", "resource_id": user_id})
    confirmed = db.audit_log.find_one({"action": "auth.lost_device.cleared", "resource_id": user_id})
    assert reported["barn_id"] != other   # the person's own barn, not the one they were working in
    assert confirmed["barn_id"] == reported["barn_id"]


def test_a_phone_that_renewed_as_it_was_reported_is_still_asked_to_clear(client, isolated_app_database):
    db = isolated_app_database
    email = _signup(client)
    phone = _login(client, email, PHONE_UA)
    # The report named the session the phone had; the phone renewed it in the same moment.
    first = db.refresh_tokens.find_one({"token_hash": _sha(phone["refresh_token"])})
    renewed = client.post("/api/auth/refresh", json={"refresh_token": phone["refresh_token"]}).json()
    db.device_clear_requests.insert_one({"id": uuid.uuid4().hex, "user_id": first["user_id"], "token_hash": first["token_hash"],
                                         "label": "Safari on iPhone", "state": "pending", "requested_at": first["created_at"],
                                         "cleared_at": None})
    assert _check(client, renewed["refresh_token"]) == {"clear": True}
    assert client.post("/api/auth/device-clear/done", json={"refresh_token": renewed["refresh_token"]}).json() == {"ok": True}
    assert db.device_clear_requests.find_one({"user_id": first["user_id"]})["state"] == "cleared"


def test_a_phone_whose_renewal_answer_was_lost_is_still_asked_to_clear(client, isolated_app_database):
    db = isolated_app_database
    email = _signup(client)
    phone = _login(client, email, PHONE_UA)
    # The phone renewed, but the answer never reached it: it still holds the token before the one reported.
    renewed = client.post("/api/auth/refresh", json={"refresh_token": phone["refresh_token"]}).json()
    second = db.refresh_tokens.find_one({"token_hash": _sha(renewed["refresh_token"])})
    db.device_clear_requests.insert_one({"id": uuid.uuid4().hex, "user_id": second["user_id"], "token_hash": second["token_hash"],
                                         "label": "Safari on iPhone", "state": "pending", "requested_at": second["created_at"],
                                         "cleared_at": None})
    assert _check(client, phone["refresh_token"]) == {"clear": True}

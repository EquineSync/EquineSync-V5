"""G1 WS-E identity (ES-FEAT-IDENTITY-004 second factor, -012 delegation). In-process."""
from __future__ import annotations

import sys
import pathlib
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
from _signup_fixtures import signup_fields  # noqa: E402

from core import mfa  # noqa: E402
from core.auth import create_token  # noqa: E402


def _signup(client):
    email = f"e5b_{uuid.uuid4().hex[:10]}@example.com"
    r = client.post("/api/auth/signup", json={"email": email, "password": "securepass1", "full_name": "E5b", "role": "horse_owner", **signup_fields("horse_owner")})
    assert r.status_code == 200, r.text
    return email, r.json()


def test_second_factor_enrolment_challenge_recovery_and_disable(client, isolated_app_database):
    db = isolated_app_database
    email, s = _signup(client)
    h = {"Authorization": f"Bearer {s['token']}"}
    assert client.get("/api/auth/mfa", headers=h).json() == {"enabled": False, "enrolled_at": None, "recovery_codes_left": 0}
    first = client.post("/api/auth/mfa/confirm", headers=h, json={"code": "123456"})
    assert first.status_code == 409, first.text
    enrol = client.post("/api/auth/mfa/enroll", headers=h)
    assert enrol.status_code == 200 and enrol.json()["otpauth_uri"].startswith("otpauth://totp/EquineSync:")
    secret = enrol.json()["secret"]
    assert client.post("/api/auth/mfa/confirm", headers=h, json={"code": "000000"}).status_code == 422
    confirmed = client.post("/api/auth/mfa/confirm", headers=h, json={"code": mfa.totp_now(secret)})
    assert confirmed.status_code == 200 and len(confirmed.json()["recovery_codes"]) == 8
    codes = confirmed.json()["recovery_codes"]
    assert client.get("/api/auth/mfa", headers=h).json()["recovery_codes_left"] == 8
    row = db.users.find_one({"email": email})
    assert row["mfa_enabled"] is True and "mfa_pending_secret" not in row and codes[0] not in str(row)

    # sign-in now returns a challenge, not a session
    login = client.post("/api/auth/login", json={"email": email, "password": "securepass1"})
    assert login.status_code == 200 and login.json()["mfa_required"] is True and "token" not in login.json()
    challenge = login.json()["challenge"]
    assert client.post("/api/auth/mfa/verify", json={"challenge": "junk", "code": "1"}).status_code == 401
    assert client.post("/api/auth/mfa/verify", json={"challenge": challenge, "code": "000000"}).status_code == 401
    ok = client.post("/api/auth/mfa/verify", json={"challenge": challenge, "code": mfa.totp_now(secret)})
    assert ok.status_code == 200 and ok.json()["token"] and ok.json()["recovery_code_used"] is False
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {ok.json()['token']}"}).status_code == 200

    # a recovery code works once
    challenge2 = client.post("/api/auth/login", json={"email": email, "password": "securepass1"}).json()["challenge"]
    rec = client.post("/api/auth/mfa/verify", json={"challenge": challenge2, "code": codes[0]})
    assert rec.status_code == 200 and rec.json()["recovery_code_used"] is True
    assert client.get("/api/auth/mfa", headers=h).json()["recovery_codes_left"] == 7
    challenge3 = client.post("/api/auth/login", json={"email": email, "password": "securepass1"}).json()["challenge"]
    assert client.post("/api/auth/mfa/verify", json={"challenge": challenge3, "code": codes[0]}).status_code == 401

    # five wrong codes end the challenge
    challenge4 = client.post("/api/auth/login", json={"email": email, "password": "securepass1"}).json()["challenge"]
    for _ in range(5):
        client.post("/api/auth/mfa/verify", json={"challenge": challenge4, "code": "111111"})
    assert client.post("/api/auth/mfa/verify", json={"challenge": challenge4, "code": mfa.totp_now(secret)}).status_code == 423

    # turning it off takes a code and ends other sessions
    other = client.post("/api/auth/mfa/verify", json={"challenge": client.post("/api/auth/login", json={"email": email, "password": "securepass1"}).json()["challenge"], "code": mfa.totp_now(secret)}).json()
    assert client.post("/api/auth/mfa/disable", headers=h, json={"code": "000000"}).status_code == 422
    assert client.post("/api/auth/mfa/disable", headers=h, json={"code": mfa.totp_now(secret)}).status_code == 200
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {other['token']}"}).status_code == 401
    plain = client.post("/api/auth/login", json={"email": email, "password": "securepass1"})
    assert plain.status_code == 200 and plain.json().get("token") and not plain.json().get("mfa_required")
    assert {a["action"] for a in db.audit_log.find({"action": {"$regex": "^auth.mfa"}})} >= {"auth.mfa.enabled", "auth.mfa.success", "auth.mfa.failure", "auth.mfa.disabled"}


BARN = "barn_e5b"


def _headers(user_id: str, role: str):
    return {"Authorization": f"Bearer {create_token(user_id, role, BARN)}"}


def test_delegation_grants_a_capability_for_a_window_and_the_session_honours_it(client, isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "E5b Barn", "status": "active"})
    for uid, role, name in (("d_admin", "admin", "Ada Admin"), ("d_trainer", "trainer", "Tess Trainer"), ("d_groom", "groom", "Gus Groom"), ("d_owner", "horse_owner", "Olive Owner")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": name, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    db.users.insert_one({"id": "d_elsewhere", "email": "x@example.test", "full_name": "Elsewhere", "role": "groom", "barn_id": "barn_other",
                         "email_verified": True, "account_status": "active", "role_status": "active"})
    admin, trainer, groom, owner = _headers("d_admin", "admin"), _headers("d_trainer", "trainer"), _headers("d_groom", "groom"), _headers("d_owner", "horse_owner")
    db.incidents.insert_one({"id": "inc1", "barn_id": BARN, "type": "injury", "title": "Cut", "description": "x", "severity": "mild", "occurred_at": "2026-09-23T06:00:00Z", "status": "open", "escalations": []})
    end = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()

    # a groom cannot resolve an incident; a groom cannot delegate; an admin cannot delegate what is not delegable, or to another barn
    assert client.post("/api/incidents/inc1/resolve", headers=groom, json={"resolution": "x"}).status_code == 403
    assert client.post("/api/delegations", headers=groom, json={"to_user_id": "d_owner", "capabilities": ["incident:resolve"], "ends_at": end, "reason": "x"}).status_code == 403
    assert client.post("/api/delegations", headers=admin, json={"to_user_id": "d_groom", "capabilities": ["billing:write"], "ends_at": end, "reason": "x"}).status_code == 422
    assert client.post("/api/delegations", headers=admin, json={"to_user_id": "d_elsewhere", "capabilities": ["incident:resolve"], "ends_at": end, "reason": "x"}).status_code == 404
    assert client.post("/api/delegations", headers=admin, json={"to_user_id": "d_groom", "capabilities": ["incident:resolve"], "ends_at": (datetime.now(timezone.utc) + timedelta(days=120)).isoformat(), "reason": "x"}).status_code == 422
    # a trainer cannot delegate staff:read, which they do not hold
    assert client.post("/api/delegations", headers=trainer, json={"to_user_id": "d_groom", "capabilities": ["staff:read"], "ends_at": end, "reason": "x"}).status_code == 403

    granted = client.post("/api/delegations", headers=admin, json={"to_user_id": "d_groom", "capabilities": ["incident:resolve"], "ends_at": end, "reason": "Ada away at the show; Gus closes incidents"})
    assert granted.status_code == 201, granted.text
    did = granted.json()["id"]
    mine = client.get("/api/delegations", headers=groom).json()
    assert mine["active_for_me"] == ["incident:resolve"] and mine["can_delegate"] is False and mine["delegations"][0]["live"] is True
    # the session carries it and the permission core honours it on the next request
    assert client.get("/api/auth/me", headers=groom).status_code == 200
    resolved = client.post("/api/incidents/inc1/resolve", headers=groom, json={"resolution": "Vet stitched it"})
    assert resolved.status_code == 200, resolved.text

    # a future window is not live yet; revoking needs a reason and takes effect at once
    later = client.post("/api/delegations", headers=admin, json={"to_user_id": "d_owner", "capabilities": ["incident:resolve"], "starts_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), "ends_at": (datetime.now(timezone.utc) + timedelta(days=3)).isoformat(), "reason": "next week"})
    assert later.status_code == 201 and client.get("/api/delegations", headers=owner).json()["active_for_me"] == []
    assert client.post(f"/api/delegations/{did}/revoke", headers=trainer, json={"reason": "x"}).status_code == 403
    assert client.post(f"/api/delegations/{did}/revoke", headers=admin, json={"reason": ""}).status_code == 422
    assert client.post(f"/api/delegations/{did}/revoke", headers=admin, json={"reason": "Back early"}).json()["status"] == "revoked"
    db.incidents.insert_one({"id": "inc2", "barn_id": BARN, "type": "injury", "title": "Kick", "description": "x", "severity": "mild", "occurred_at": "2026-09-23T07:00:00Z", "status": "open", "escalations": []})
    assert client.post("/api/incidents/inc2/resolve", headers=groom, json={"resolution": "x"}).status_code == 403
    assert {a["action"] for a in db.audit_log.find({"resource_type": "delegation"})} == {"delegation.granted", "delegation.revoked"}


def test_enrolment_returns_a_qr_and_a_remembered_device_skips_the_code(client, isolated_app_database):
    """Founder findings 24 Sep 2026: the enrol card had no QR code, and every
    sign-in asked for a code. The enrol response carries the otpauth URI as an
    SVG QR; a verify with remember_device returns a device token that lets the
    next sign-in skip the challenge; turning the factor off or signing out
    everywhere forgets the device."""
    db = isolated_app_database
    email, s = _signup(client)
    h = {"Authorization": f"Bearer {s['token']}"}
    enrol = client.post("/api/auth/mfa/enroll", headers=h).json()
    assert enrol["qr_svg"].startswith("<?xml") and "<svg" in enrol["qr_svg"]
    secret = enrol["secret"]
    assert client.post("/api/auth/mfa/confirm", headers=h, json={"code": mfa.totp_now(secret)}).status_code == 200

    challenge = client.post("/api/auth/login", json={"email": email, "password": "securepass1"}).json()["challenge"]
    plain = client.post("/api/auth/mfa/verify", json={"challenge": challenge, "code": mfa.totp_now(secret)}).json()
    assert "device_token" not in plain
    challenge = client.post("/api/auth/login", json={"email": email, "password": "securepass1"}).json()["challenge"]
    remembered = client.post("/api/auth/mfa/verify", json={"challenge": challenge, "code": mfa.totp_now(secret), "remember_device": True}).json()
    device = remembered["device_token"]
    assert device and remembered["device_token_days"] == 30
    assert len(db.users.find_one({"email": email})["mfa_trusted_devices"]) == 1
    assert device not in str(db.users.find_one({"email": email}))  # only a hash of its id is stored

    # the remembered device signs straight in; a forged or foreign token does not
    direct = client.post("/api/auth/login", json={"email": email, "password": "securepass1", "device_token": device})
    assert direct.status_code == 200 and direct.json().get("token") and not direct.json().get("mfa_required")
    assert client.post("/api/auth/login", json={"email": email, "password": "securepass1", "device_token": "junk"}).json()["mfa_required"] is True
    assert client.post("/api/auth/login", json={"email": email, "password": "securepass1", "device_token": remembered["token"]}).json()["mfa_required"] is True
    assert db.audit_log.count_documents({"action": "auth.login.mfa_trusted_device"}) == 1

    # sign out everywhere forgets the device
    hh = {"Authorization": f"Bearer {direct.json()['token']}"}
    assert client.post("/api/auth/logout-all", headers=hh).status_code == 200
    again = client.post("/api/auth/login", json={"email": email, "password": "securepass1", "device_token": device}).json()
    assert again["mfa_required"] is True
    # and so does turning the factor off, after a fresh remembered device
    ok = client.post("/api/auth/mfa/verify", json={"challenge": again["challenge"], "code": mfa.totp_now(secret), "remember_device": True}).json()
    h2 = {"Authorization": f"Bearer {ok['token']}"}
    assert client.post("/api/auth/mfa/disable", headers=h2, json={"code": mfa.totp_now(secret)}).status_code == 200
    assert "mfa_trusted_devices" not in db.users.find_one({"email": email})


def test_second_factor_secrets_never_reach_the_browser(client, isolated_app_database):
    """DEV-24-01 (Directive 24): the sign-in response and /auth/me carried the
    account's own TOTP secret, recovery-code hashes and trusted devices. One
    denylist strips every secret-bearing field from every user serializer."""
    from core.helpers import USER_SECRET_FIELDS
    email, s = _signup(client)
    h = {"Authorization": f"Bearer {s['token']}"}
    secret = client.post("/api/auth/mfa/enroll", headers=h).json()["secret"]
    assert client.post("/api/auth/mfa/confirm", headers=h, json={"code": mfa.totp_now(secret)}).status_code == 200
    challenge = client.post("/api/auth/login", json={"email": email, "password": "securepass1"}).json()["challenge"]
    session = client.post("/api/auth/mfa/verify", json={"challenge": challenge, "code": mfa.totp_now(secret), "remember_device": True}).json()
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {session['token']}"}).json()
    for body in (session["user"], me):
        for field in USER_SECRET_FIELDS:
            assert field not in body, field
        assert secret not in str(body)
    assert me["mfa_enabled"] is True  # the non-secret flag still ships
    # the serializer's denylist matches every secret field the auth module writes
    src = (pathlib.Path(__file__).resolve().parents[1] / "routes" / "auth.py").read_text()
    for field in ("mfa_secret", "mfa_pending_secret", "mfa_recovery_hashes", "mfa_trusted_devices", "session_version"):
        assert field in src and field in USER_SECRET_FIELDS

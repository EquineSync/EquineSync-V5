"""P01-D (ADM-003 part 2): the privileged session, under Founder decision D-03
(accepted with amendments 15 Oct 2026).

Through the real application (the shared TestClient over the real database):

PD-1   a platform-role account without MFA keeps its ordinary access and is
       refused by every privileged gate with "enrolment required"
PD-2   enrolling does not upgrade the sign-in; the next sign-in completes the
       second factor and holds a privileged session (the proof is per session)
PD-3   a remembered device never substitutes for the second factor on a
       platform-role account (server-side, whatever sign-in page); customers
       keep theirs
PD-4   a token without a session, or a session without factor proof, is refused
PD-5   30 minutes idle ends the privileged session (and only it)
PD-6   12 hours absolute ends it even when active
PD-7   a refresh re-issues the same session: no new absolute clock, no activity
PD-8   privileged requests record activity; the health poll does not
PD-9   step-up: sensitive actions need a second factor within ten minutes,
       bound to this user and session; a code refreshes it; wrong code refused;
       a recovery code counts and is consumed
PD-10  signing out ends the privileged session at once; sign-out-everywhere
       ends every token
PD-11  replacing or turning off the factor on a platform-role account is
       protected like portal access; a customer's self-service is unchanged
PD-12  recovery: a vault-held recovery code signs in with a privileged session
       and, within the step-up window, the factor can be replaced
PD-13  the operator reset script (sole-Founder recovery, no codes left)
PD-14  after the reset, the account re-enrols and regains a privileged session
PD-15  privileged endpoints outside /admin/portal are covered; the platform
       branches of product routes fall back to the member branch
PD-16  ordinary customer access is unchanged
PD-17  the verdict never reaches a client
PD-18  coverage guard: every platform gate enforces the session; every
       sensitive action enforces step-up
"""
from __future__ import annotations

import asyncio
import os
import re
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt as pyjwt
import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests", ROOT / "scripts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from core import mfa  # noqa: E402
from core import privileged_session as ps  # noqa: E402
from core import audit_policy  # noqa: E402
from core.auth import create_token  # noqa: E402
from core.config import JWT_ALG, JWT_SECRET  # noqa: E402
from test_owner_sees_everything import _RichDB  # noqa: E402
from _signup_fixtures import signup_fields  # noqa: E402

SECRET_PWD = "securepass1"


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _eventually(check, seconds: float = 2.0) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if check():
            return True
        time.sleep(0.05)
    return check()


def _signup(client, role: str = "horse_owner"):
    email = f"p01d_{uuid.uuid4().hex[:10]}@example.com"
    r = client.post("/api/auth/signup", json={"email": email, "password": SECRET_PWD, "full_name": "P01-D Person",
                                              "role": role, **signup_fields(role)})
    assert r.status_code == 200, r.text
    return email, r.json()


def _bearer(token: str):
    return {"Authorization": f"Bearer {token}"}


def _enrol(client, token: str):
    """Enrol the signed-in account; returns (secret, recovery_codes)."""
    h = _bearer(token)
    enrol = client.post("/api/auth/mfa/enroll", headers=h)
    assert enrol.status_code == 200, enrol.text
    secret = enrol.json()["secret"]
    confirmed = client.post("/api/auth/mfa/confirm", headers=h, json={"code": mfa.totp_now(secret)})
    assert confirmed.status_code == 200, confirmed.text
    return secret, confirmed.json()["recovery_codes"], confirmed.json()


def _login_with_code(client, email: str, code: str, remember_device: bool = False, device_token=None):
    body = {"email": email, "password": SECRET_PWD}
    if device_token:
        body["device_token"] = device_token
    login = client.post("/api/auth/login", json=body)
    assert login.status_code == 200, login.text
    if not login.json().get("mfa_required"):
        return login.json()
    ok = client.post("/api/auth/mfa/verify", json={"challenge": login.json()["challenge"], "code": code,
                                                   "remember_device": remember_device})
    assert ok.status_code == 200, ok.text
    return ok.json()


def _platform_account(client, db, role: str = "super_admin"):
    """A platform-role account, enrolled, signed in with the code: returns
    (email, secret, recovery_codes, session json)."""
    email, s = _signup(client)
    db.users.update_one({"id": s["user"]["id"]}, {"$set": {"platform_role": role}})
    secret, codes, _ = _enrol(client, s["token"])
    sess = _login_with_code(client, email, mfa.totp_now(secret))
    return email, secret, codes, sess


def _sid(token: str) -> str:
    return pyjwt.decode(token, JWT_SECRET, algorithms=[JWT_ALG])["sid"]


def _row(db, token: str):
    return db.privileged_sessions.find_one({"sid": _sid(token)}, {"_id": 0})


def _portal(client, token: str):
    return client.get("/api/admin/portal/me", headers=_bearer(token))


def _code(resp) -> str:
    return resp.headers.get(ps.HEADER, "")


# ---------------------------------------------------------------------------

def test_pd1_platform_role_without_mfa_keeps_ordinary_access_and_is_refused_everywhere(client, isolated_app_database):
    db = isolated_app_database
    email, s = _signup(client)
    db.users.update_one({"id": s["user"]["id"]}, {"$set": {"platform_role": "super_admin"}})
    login = client.post("/api/auth/login", json={"email": email, "password": SECRET_PWD}).json()
    assert login.get("token") and not login.get("mfa_required")
    h = _bearer(login["token"])
    me = client.get("/api/auth/me", headers=h)
    assert me.status_code == 200 and me.json()["privileged_session"] == {
        "ok": False, "code": "enrolment_required", "step_up_at": None, "auth_time": me.json()["privileged_session"]["auth_time"]}
    for path in ("/api/admin/portal/me", "/api/admin/portal/kpis", "/api/admin/billing/fee-tiers",
                 "/api/admin/review-queue", "/api/admin/retention/policy"):
        r = client.get(path, headers=h)
        assert r.status_code == 403 and _code(r) == "enrolment_required", (path, r.status_code, r.text)
    assert "MFA enrolment required" in client.get("/api/admin/portal/me", headers=h).json()["detail"]
    # The denial is audited by the gate.
    assert _eventually(lambda: db.audit_log.count_documents({"action": "permission.denied", "metadata.capability": ps.SESSION_CAPABILITY}) >= 1)


def test_pd2_enrolling_does_not_upgrade_the_sign_in_but_the_next_sign_in_does(client, isolated_app_database):
    db = isolated_app_database
    email, s = _signup(client)
    db.users.update_one({"id": s["user"]["id"]}, {"$set": {"platform_role": "platform_admin"}})
    # Enrolment is checked first: the sign-up session (which predates the role and has
    # no session row) is refused as enrolment_required.
    assert _code(_portal(client, s["token"])) == "enrolment_required"
    pwd_session = client.post("/api/auth/login", json={"email": email, "password": SECRET_PWD}).json()
    secret, codes, confirmed = _enrol(client, pwd_session["token"])
    assert confirmed["sign_in_again"] is True
    r = _portal(client, pwd_session["token"])
    assert r.status_code == 403 and _code(r) == "mfa_not_proven", "enrolling does not upgrade the password session"
    sess = _login_with_code(client, email, mfa.totp_now(secret))
    assert _portal(client, sess["token"]).status_code == 200
    me = client.get("/api/auth/me", headers=_bearer(sess["token"])).json()
    assert me["privileged_session"]["ok"] is True and me["privileged_session"]["code"] is None
    row = _row(db, sess["token"])
    assert row["amr"] == ["pwd", "otp"] and row["mfa_proven_at"] and row["step_up_at"] and row["revoked_at"] is None
    claims = pyjwt.decode(sess["token"], JWT_SECRET, algorithms=[JWT_ALG])
    assert claims["amr"] == ["pwd", "otp"] and claims["auth_time"] == row["auth_time"]


def test_pd3_remembered_device_never_substitutes_for_a_platform_role(client, isolated_app_database):
    db = isolated_app_database
    # A customer keeps the remembered device.
    c_email, c = _signup(client)
    c_secret, _, _ = _enrol(client, c["token"])
    first = _login_with_code(client, c_email, mfa.totp_now(c_secret), remember_device=True)
    assert first.get("device_token")
    skipped = client.post("/api/auth/login", json={"email": c_email, "password": SECRET_PWD, "device_token": first["device_token"]}).json()
    assert skipped.get("token") and not skipped.get("mfa_required")
    # A platform-role account: no device token issued, and a device token is ignored.
    p_email, p_secret, _, sess = _platform_account(client, db)
    remembered = _login_with_code(client, p_email, mfa.totp_now(p_secret), remember_device=True)
    assert "device_token" not in remembered
    # Even a device token this account somehow holds (listed on the row) is ignored.
    user = db.users.find_one({"email": p_email})
    jti = uuid.uuid4().hex
    db.users.update_one({"id": user["id"]}, {"$set": {"mfa_trusted_devices": [
        {"hash": mfa.hash_device(jti), "created_at": _iso(_now()), "expires_at": _iso(_now() + timedelta(days=30))}]}})
    device = pyjwt.encode({"sub": user["id"], "purpose": "mfa_device", "jti": jti, "iat": _now(),
                           "exp": _now() + timedelta(days=30)}, JWT_SECRET, algorithm=JWT_ALG)
    login = client.post("/api/auth/login", json={"email": p_email, "password": SECRET_PWD, "device_token": device}).json()
    assert login.get("mfa_required") is True and "token" not in login
    assert db.audit_log.count_documents({"action": "auth.login.mfa_device_ignored", "actor_user_id": user["id"]}) == 1 \
        or db.audit_log.count_documents({"action": "auth.login.mfa_device_ignored"}) >= 1


def test_pd4_a_token_without_a_session_or_without_proof_is_refused(client, isolated_app_database):
    db = isolated_app_database
    email, secret, _, sess = _platform_account(client, db)
    user = db.users.find_one({"email": email})
    bare = create_token(user["id"], user["role"], user.get("barn_id"), session_version=0)
    r = _portal(client, bare)
    assert r.status_code == 403 and _code(r) == "no_session"
    unknown_sid = create_token(user["id"], user["role"], user.get("barn_id"), session_version=0,
                               session_claims={"sid": "nope", "amr": ["pwd", "otp"], "auth_time": _iso(_now())})
    r = _portal(client, unknown_sid)
    assert r.status_code == 403 and _code(r) == "no_session"
    # A real row without factor proof (a password-only sign-in of an enrolled account cannot
    # happen through /auth/login; the row shape is what matters).
    db.privileged_sessions.update_one({"sid": _sid(sess["token"])}, {"$set": {"mfa_proven_at": None, "amr": ["pwd"]}})
    r = _portal(client, sess["token"])
    assert r.status_code == 403 and _code(r) == "mfa_not_proven"


def test_pd5_thirty_minutes_idle_ends_the_privileged_session_only(client, isolated_app_database):
    db = isolated_app_database
    email, secret, _, sess = _platform_account(client, db)
    assert _portal(client, sess["token"]).status_code == 200
    db.privileged_sessions.update_one({"sid": _sid(sess["token"])},
                                      {"$set": {"last_activity_at": _iso(_now() - timedelta(minutes=31))}})
    r = _portal(client, sess["token"])
    assert r.status_code == 403 and _code(r) == "expired_idle"
    row = _row(db, sess["token"])
    assert row["revoked_at"] and row["revoked_reason"] == "expired_idle"
    # Ordinary access on the same token is unchanged; a fresh sign-in restores privilege.
    assert client.get("/api/auth/me", headers=_bearer(sess["token"])).status_code == 200
    assert _code(_portal(client, sess["token"])) == "revoked"
    again = _login_with_code(client, email, mfa.totp_now(secret))
    assert _portal(client, again["token"]).status_code == 200


def test_pd6_twelve_hours_absolute_ends_it_even_when_active(client, isolated_app_database):
    db = isolated_app_database
    email, secret, _, sess = _platform_account(client, db)
    db.privileged_sessions.update_one({"sid": _sid(sess["token"])},
                                      {"$set": {"auth_time": _iso(_now() - timedelta(hours=12, seconds=1)),
                                                "last_activity_at": _iso(_now())}})
    r = _portal(client, sess["token"])
    assert r.status_code == 403 and _code(r) == "expired_absolute"
    assert _row(db, sess["token"])["revoked_reason"] == "expired_absolute"
    db.privileged_sessions.update_one({"sid": _sid(sess["token"])},
                                      {"$set": {"auth_time": _iso(_now() - timedelta(hours=11, minutes=59)),
                                                "last_activity_at": _iso(_now()), "revoked_at": None, "revoked_reason": None}})
    assert _portal(client, sess["token"]).status_code == 200


def test_pd7_a_refresh_reissues_the_same_session_without_restarting_the_clock_or_counting_as_activity(client, isolated_app_database):
    db = isolated_app_database
    email, secret, _, sess = _platform_account(client, db)
    old_sid = _sid(sess["token"])
    stale = _iso(_now() - timedelta(minutes=20))
    db.privileged_sessions.update_one({"sid": old_sid}, {"$set": {"last_activity_at": stale}})
    refreshed = client.post("/api/auth/refresh", json={"refresh_token": sess["refresh_token"]})
    assert refreshed.status_code == 200, refreshed.text
    new_claims = pyjwt.decode(refreshed.json()["token"], JWT_SECRET, algorithms=[JWT_ALG])
    old_claims = pyjwt.decode(sess["token"], JWT_SECRET, algorithms=[JWT_ALG])
    assert new_claims["sid"] == old_sid and new_claims["auth_time"] == old_claims["auth_time"] and new_claims["amr"] == old_claims["amr"]
    assert _row(db, refreshed.json()["token"])["last_activity_at"] == stale, "a refresh is not activity"
    assert db.privileged_sessions.count_documents({"user_id": db.users.find_one({"email": email})["id"]}) == 1
    # The rotated refresh token keeps the claims too.
    uid = db.users.find_one({"email": email})["id"]
    live = list(db.refresh_tokens.find({"user_id": uid, "revoked": False, "session_claims.sid": old_sid}))
    assert len(live) == 1 and live[0]["session_claims"]["auth_time"] == old_claims["auth_time"]
    # After the absolute clock runs out a refreshed token is refused like the original.
    db.privileged_sessions.update_one({"sid": old_sid}, {"$set": {"auth_time": _iso(_now() - timedelta(hours=13))}})
    r = _portal(client, refreshed.json()["token"])
    assert r.status_code == 403 and _code(r) == "expired_absolute"


def test_pd8_privileged_requests_record_activity_but_the_health_poll_does_not(client, isolated_app_database):
    db = isolated_app_database
    email, secret, _, sess = _platform_account(client, db)
    sid = _sid(sess["token"])
    stale = _iso(_now() - timedelta(minutes=5))
    db.privileged_sessions.update_one({"sid": sid}, {"$set": {"last_activity_at": stale}})
    assert client.get("/api/admin/portal/health", headers=_bearer(sess["token"])).status_code == 200
    time.sleep(0.3)
    assert db.privileged_sessions.find_one({"sid": sid})["last_activity_at"] == stale, "the poll is not activity"
    assert _portal(client, sess["token"]).status_code == 200
    for _ in range(20):
        time.sleep(0.05)
        if db.privileged_sessions.find_one({"sid": sid})["last_activity_at"] != stale:
            break
    assert db.privileged_sessions.find_one({"sid": sid})["last_activity_at"] > stale


def _suspend_target(client, db):
    email, s = _signup(client)
    return s["user"]["id"]


def test_pd9_step_up_is_required_within_ten_minutes_bound_to_user_and_session(client, isolated_app_database):
    db = isolated_app_database
    email, secret, codes, sess = _platform_account(client, db, role="super_admin")
    target = _suspend_target(client, db)
    h = _bearer(sess["token"])
    # Fresh from sign-in: the step-up is satisfied (the action proceeds past the gate).
    r = client.post(f"/api/admin/portal/users/{target}/suspend", headers=h, json={"reason": "p01d"})
    assert _code(r) != "step_up_required", r.text
    # Eleven minutes later: refused until a code is confirmed.
    sid = _sid(sess["token"])
    db.privileged_sessions.update_one({"sid": sid}, {"$set": {"step_up_at": _iso(_now() - timedelta(minutes=11))}})
    r = client.post(f"/api/admin/portal/users/{target}/suspend", headers=h, json={"reason": "p01d"})
    assert r.status_code == 403 and _code(r) == "step_up_required"
    assert _eventually(lambda: db.audit_log.count_documents({"action": "permission.denied", "metadata.capability": ps.STEP_UP_CAPABILITY}) >= 1)
    # Reads still work (only sensitive actions need the step-up).
    assert _portal(client, sess["token"]).status_code == 200
    # A wrong code is refused and changes nothing.
    assert client.post("/api/auth/mfa/step-up", headers=h, json={"code": "000000"}).status_code == 401
    assert _code(client.post(f"/api/admin/portal/users/{target}/suspend", headers=h, json={"reason": "p01d"})) == "step_up_required"
    # A second session of the same user does not satisfy the first (bound to the session).
    other = _login_with_code(client, email, mfa.totp_now(secret))
    assert _code(client.post(f"/api/admin/portal/users/{target}/suspend", headers=h, json={"reason": "p01d"})) == "step_up_required"
    assert _row(db, other["token"])["step_up_at"] and _row(db, sess["token"])["step_up_at"] < _iso(_now() - timedelta(minutes=10))
    # The code confirms it for this session.
    up = client.post("/api/auth/mfa/step-up", headers=h, json={"code": mfa.totp_now(secret)})
    assert up.status_code == 200 and up.json()["verified"] is True and up.json()["recovery_code_used"] is False
    r = client.post(f"/api/admin/portal/users/{target}/suspend", headers=h, json={"reason": "p01d"})
    assert _code(r) != "step_up_required"
    # A recovery code counts, and is consumed.
    db.privileged_sessions.update_one({"sid": sid}, {"$set": {"step_up_at": _iso(_now() - timedelta(minutes=11))}})
    up = client.post("/api/auth/mfa/step-up", headers=h, json={"code": codes[0]})
    assert up.status_code == 200 and up.json()["recovery_code_used"] is True
    assert client.get("/api/auth/mfa", headers=h).json()["recovery_codes_left"] == 7
    db.privileged_sessions.update_one({"sid": sid}, {"$set": {"step_up_at": _iso(_now() - timedelta(minutes=11))}})
    assert client.post("/api/auth/mfa/step-up", headers=h, json={"code": codes[0]}).status_code == 401
    # Without a privileged session there is nothing to step up.
    db.privileged_sessions.update_one({"sid": sid}, {"$set": {"revoked_at": _iso(_now()), "revoked_reason": "test"}})
    r = client.post("/api/auth/mfa/step-up", headers=h, json={"code": mfa.totp_now(secret)})
    assert r.status_code == 403 and _code(r) == "revoked"


def test_pd10_sign_out_ends_the_privileged_session_and_sign_out_everywhere_ends_every_token(client, isolated_app_database):
    db = isolated_app_database
    email, secret, _, sess = _platform_account(client, db)
    h = _bearer(sess["token"])
    assert client.post("/api/auth/logout", headers=h, json={"refresh_token": sess["refresh_token"]}).status_code == 200
    r = _portal(client, sess["token"])
    assert r.status_code == 403 and _code(r) == "revoked"
    assert _row(db, sess["token"])["revoked_reason"] == "logout"
    other = _login_with_code(client, email, mfa.totp_now(secret))
    assert _portal(client, other["token"]).status_code == 200
    assert client.post("/api/auth/logout-all", headers=_bearer(other["token"])).status_code == 200
    assert client.get("/api/auth/me", headers=_bearer(other["token"])).status_code == 401
    assert db.privileged_sessions.count_documents({"user_id": db.users.find_one({"email": email})["id"], "revoked_at": None}) == 0


def test_pd11_replacing_or_disabling_the_factor_is_protected_for_platform_roles_only(client, isolated_app_database):
    db = isolated_app_database
    email, secret, _, sess = _platform_account(client, db)
    h = _bearer(sess["token"])
    sid = _sid(sess["token"])
    db.privileged_sessions.update_one({"sid": sid}, {"$set": {"step_up_at": _iso(_now() - timedelta(minutes=11))}})
    r = client.post("/api/auth/mfa/enroll", headers=h)
    assert r.status_code == 403 and _code(r) == "step_up_required"
    r = client.post("/api/auth/mfa/disable", headers=h, json={"code": mfa.totp_now(secret)})
    assert r.status_code == 403 and _code(r) == "step_up_required"
    assert db.users.find_one({"email": email})["mfa_enabled"] is True
    assert client.post("/api/auth/mfa/step-up", headers=h, json={"code": mfa.totp_now(secret)}).status_code == 200
    enrol = client.post("/api/auth/mfa/enroll", headers=h)
    assert enrol.status_code == 200
    new_secret = enrol.json()["secret"]
    confirmed = client.post("/api/auth/mfa/confirm", headers=h, json={"code": mfa.totp_now(new_secret)})
    assert confirmed.status_code == 200 and len(confirmed.json()["recovery_codes"]) == 8 and confirmed.json()["sign_in_again"] is False
    assert _portal(client, sess["token"]).status_code == 200, "the replacing session keeps its privilege"
    # Turning it off (after the step-up) ends privileged sessions; the account is then enrolment-required.
    r = client.post("/api/auth/mfa/disable", headers=h, json={"code": mfa.totp_now(new_secret)})
    assert r.status_code == 200
    plain = client.post("/api/auth/login", json={"email": email, "password": SECRET_PWD}).json()
    assert plain.get("token") and _code(_portal(client, plain["token"])) == "enrolment_required"
    # A customer's self-service is unchanged: no step-up on the way.
    c_email, c = _signup(client)
    c_secret, _, _ = _enrol(client, c["token"])
    c_sess = _login_with_code(client, c_email, mfa.totp_now(c_secret))
    ch = _bearer(c_sess["token"])
    assert client.post("/api/auth/mfa/enroll", headers=ch).status_code == 200
    assert client.post("/api/auth/mfa/disable", headers=ch, json={"code": mfa.totp_now(c_secret)}).status_code == 200


def test_pd12_a_recovery_code_signs_in_with_a_privileged_session_and_allows_replacement(client, isolated_app_database):
    db = isolated_app_database
    email, secret, codes, _ = _platform_account(client, db)
    sess = _login_with_code(client, email, codes[0])
    assert sess["recovery_code_used"] is True
    assert _portal(client, sess["token"]).status_code == 200
    row = _row(db, sess["token"])
    assert row["amr"] == ["pwd", "recovery"] and row["step_up_at"]
    h = _bearer(sess["token"])
    enrol = client.post("/api/auth/mfa/enroll", headers=h)
    assert enrol.status_code == 200
    new_secret = enrol.json()["secret"]
    confirmed = client.post("/api/auth/mfa/confirm", headers=h, json={"code": mfa.totp_now(new_secret)})
    assert confirmed.status_code == 200
    new_codes = confirmed.json()["recovery_codes"]
    assert len(new_codes) == 8 and not set(new_codes) & set(codes)
    # The old authenticator and the old codes are gone; the new ones work.
    login = client.post("/api/auth/login", json={"email": email, "password": SECRET_PWD}).json()
    assert client.post("/api/auth/mfa/verify", json={"challenge": login["challenge"], "code": mfa.totp_now(secret)}).status_code == 401
    assert client.post("/api/auth/mfa/verify", json={"challenge": login["challenge"], "code": codes[1]}).status_code == 401
    again = _login_with_code(client, email, mfa.totp_now(new_secret))
    assert _portal(client, again["token"]).status_code == 200


def _give_unset(coll):
    """The shared fake's update_one applies $set and $inc only; the script also $unsets."""
    from test_owner_sees_everything import _matches
    inner = coll.update_one

    async def update_one(query, update, upsert=False):
        target = next((row for row in coll.rows if _matches(row, query or {})), None)
        res = await inner(query, update, upsert)
        if target is not None:
            for k in (update.get("$unset") or {}):
                target.pop(k, None)
        return res
    coll.update_one = update_one


def _give_update_many(coll):
    from test_owner_sees_everything import _matches

    async def update_many(query, update):
        n = 0
        for row in coll.rows:
            if _matches(row, query or {}):
                row.update(update.get("$set") or {})
                n += 1
        return type("R", (), {"matched_count": n, "modified_count": n})()
    coll.update_many = update_many


def test_pd13_the_operator_reset_script_refuses_the_wrong_account_dry_runs_then_resets_without_printing_a_secret():
    import reset_platform_mfa as script
    db = _RichDB()
    db.users.rows += [
        {"id": "founder", "email": "founder@example.com", "platform_role": "super_admin", "mfa_enabled": True,
         "mfa_secret": "SENTINEL-mfa_secret-DO-NOT-RETURN", "mfa_recovery_hashes": ["SENTINEL-hash"],
         "mfa_trusted_devices": [{"hash": "SENTINEL-device"}], "mfa_enrolled_at": "2026-10-01T00:00:00+00:00", "session_version": 3},
        {"id": "cust", "email": "cust@example.com", "mfa_enabled": True, "mfa_secret": "x"},
        {"id": "staff", "email": "staff@example.com", "platform_role": "support_admin", "mfa_enabled": False},
    ]
    db.refresh_tokens.rows += [{"id": "r1", "user_id": "founder", "revoked": False}, {"id": "r2", "user_id": "other", "revoked": False}]
    db.privileged_sessions.rows += [{"sid": "s1", "user_id": "founder", "revoked_at": None}, {"sid": "s2", "user_id": "other", "revoked_at": None}]
    for coll in (db.refresh_tokens, db.privileged_sessions):
        _give_update_many(coll)
    _give_unset(db.users)
    out = []
    base = ["--operator", "cowork", "--reason", "lost authenticator, no recovery codes", "--ticket", "SUP-1"]
    assert script.main(["--email", "cust@example.com", *base, "--apply"], db=db, out=out.append) == 3
    assert script.main(["--email", "staff@example.com", *base, "--apply"], db=db, out=out.append) == 4
    assert script.main(["--email", "nobody@example.com", *base, "--apply"], db=db, out=out.append) == 2
    assert script.main(["--email", "founder@example.com", *base], db=db, out=out.append) == 0
    founder = db.users.rows[0]
    assert founder["mfa_enabled"] is True and founder["session_version"] == 3, "a dry run writes nothing"
    assert script.main(["--email", "Founder@example.com", *base, "--apply"], db=db, out=out.append) == 0
    founder = db.users.rows[0]
    assert founder["mfa_enabled"] is False and founder["session_version"] == 4
    assert not any(k in founder for k in ("mfa_secret", "mfa_recovery_hashes", "mfa_trusted_devices", "mfa_pending_secret"))
    assert founder["mfa_reset_by_operator_at"]
    assert db.refresh_tokens.rows[0]["revoked"] is True and db.refresh_tokens.rows[1]["revoked"] is False
    assert db.privileged_sessions.rows[0]["revoked_reason"] == "operator_mfa_reset" and db.privileged_sessions.rows[1]["revoked_at"] is None
    audit = [a for a in db.audit_log.rows if a["action"] == script.AUDIT_ACTION]
    assert len(audit) == 1 and audit[0]["operator"] == "cowork" and audit[0]["metadata"]["ticket"] == "SUP-1"
    assert audit[0]["metadata"]["before"]["recovery_codes_left"] == 1 and audit[0]["metadata"]["after"]["mfa_enabled"] is False
    text = "\n".join(out) + repr(audit)
    assert "SENTINEL" not in text and "DRY RUN" in text and "DONE" in text


def test_pd14_after_the_operator_reset_the_account_re_enrols_and_regains_privilege(client, isolated_app_database):
    import reset_platform_mfa as script
    from motor.motor_asyncio import AsyncIOMotorClient
    db = isolated_app_database
    email, secret, codes, sess = _platform_account(client, db)
    assert _portal(client, sess["token"]).status_code == 200
    out = []

    async def _reset():
        mclient = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=5000)
        try:
            args = script.parse_args(["--email", email, "--operator", "cowork", "--reason", "runbook test", "--ticket", "SUP-2", "--apply"])
            return await script.run(mclient[os.environ["DB_NAME"]], args, out=out.append)
        finally:
            mclient.close()

    assert asyncio.run(_reset()) == 0
    assert client.get("/api/auth/me", headers=_bearer(sess["token"])).status_code == 401, "every session ended"
    assert client.post("/api/auth/refresh", json={"refresh_token": sess["refresh_token"]}).status_code == 401
    plain = client.post("/api/auth/login", json={"email": email, "password": SECRET_PWD}).json()
    assert plain.get("token") and not plain.get("mfa_required")
    assert _code(_portal(client, plain["token"])) == "enrolment_required"
    new_secret, new_codes, confirmed = _enrol(client, plain["token"])
    assert confirmed["sign_in_again"] is True
    again = _login_with_code(client, email, mfa.totp_now(new_secret))
    assert _portal(client, again["token"]).status_code == 200
    assert db.audit_log.count_documents({"action": script.AUDIT_ACTION}) == 1
    assert "SENTINEL" not in "\n".join(out) and secret not in "\n".join(out)


def test_pd15_privileged_endpoints_outside_the_portal_are_covered_and_product_branches_fall_back(client, isolated_app_database):
    db = isolated_app_database
    email, secret, _, sess = _platform_account(client, db, role="billing_admin")
    h = _bearer(sess["token"])
    user = db.users.find_one({"email": email})
    bare = _bearer(create_token(user["id"], user["role"], user.get("barn_id"), session_version=0))
    # require_platform_role gates outside /admin/portal.
    for path in ("/api/admin/retention/policy", "/api/admin/billing/fee-tiers", "/api/admin/billing/kyc/accounts"):
        assert client.get(path, headers=bare).status_code == 403 and _code(client.get(path, headers=bare)) == "no_session", path
        assert client.get(path, headers=h).status_code == 200, path
    # A custom gate (has_platform_role) with a step-up: care reminders.
    sid = _sid(sess["token"])
    db.privileged_sessions.update_one({"sid": sid}, {"$set": {"step_up_at": _iso(_now() - timedelta(minutes=11))}})
    r = client.post("/api/admin/care-reminders/run", headers=h)
    assert r.status_code == 403 and _code(r) == "step_up_required"
    r = client.post("/api/admin/care-reminders/run", headers=bare)
    assert r.status_code == 403 and _code(r) == "no_session"
    # The pulse platform branch falls back to the member branch without a privileged session.
    privileged = client.get("/api/pulse/today", headers=h).json()
    fallback = client.get("/api/pulse/today", headers=bare).json()
    assert privileged["scope"]["kind"] == "platform" and fallback["scope"]["kind"] != "platform"


def test_pd16_ordinary_customer_access_is_unchanged(client, isolated_app_database):
    email, s = _signup(client)
    h = _bearer(s["token"])
    me = client.get("/api/auth/me", headers=h).json()
    assert "privileged_session" not in me and "_privileged_session" not in me
    claims = pyjwt.decode(s["token"], JWT_SECRET, algorithms=[JWT_ALG])
    assert claims["amr"] == ["pwd"] and claims["sid"]
    assert isolated_app_database.privileged_sessions.count_documents({}) == 0, "no row for a customer"
    assert client.get("/api/pulse/today", headers=h).status_code == 200
    assert client.get("/api/admin/portal/me", headers=h).status_code == 403
    assert ps.HEADER.lower() not in {k.lower() for k in client.get("/api/admin/portal/me", headers=h).headers}


def test_pd17_the_verdict_never_reaches_a_client(client, isolated_app_database):
    db = isolated_app_database
    email, secret, _, sess = _platform_account(client, db, role="super_admin")
    h = _bearer(sess["token"])
    me = client.get("/api/auth/me", headers=h).text
    assert "_privileged_session" not in me and "sid" not in client.get("/api/auth/me", headers=h).json().get("privileged_session", {})
    users = client.get("/api/admin/portal/users?limit=5", headers=h)
    assert users.status_code == 200 and "_privileged_session" not in users.text
    from core.helpers import USER_SECRET_FIELDS
    assert "_privileged_session" in USER_SECRET_FIELDS


def test_pd18_every_platform_gate_enforces_the_session_and_every_sensitive_action_enforces_step_up():
    src = {p: p.read_text() for p in (BACKEND / "routes").rglob("*.py")}
    src.update({p: p.read_text() for p in (BACKEND / "core").glob("*.py")})
    perms = (BACKEND / "core" / "permissions.py").read_text()
    gate = perms[perms.index("def require_platform_role"):]
    assert "privileged_session.enforce(user)" in gate and "privileged_session.touch_activity(user)" in gate
    # Every other platform-role check in routes/ goes through enforce or ok.
    offenders = []
    for p, s in src.items():
        if p.name in ("permissions.py", "privileged_session.py", "audit_route.py"):
            continue
        for m in re.finditer(r"has_platform_role\(|platform_role\(user\) in PLATFORM_ROLES|_platform_role\(user\) in PLATFORM_ROLES|platform_role in PLATFORM_ROLES", s):
            window = s[m.start(): m.start() + 600]
            if not re.search(r"privileged_session\.(enforce|enforce_step_up|ok|evaluate)\(|_privileged\(user\)|_privileged_ok\(user\)|not in PLATFORM_ROLES", window):
                offenders.append(f"{p.name}:{s[:m.start()].count(chr(10)) + 1}")
    assert not offenders, offenders
    # Every fail-closed action handler enforces the step-up.
    missing = []
    for method, path in sorted(audit_policy.FAIL_CLOSED_ACTIONS):
        if path.startswith("/api/editor-commands/"):
            continue  # aliases of the wrapped portal handlers below
        route = path[len("/api"):]
        found = False
        for p, s in src.items():
            for m in re.finditer(r'@router\.post\("' + re.escape(route) + r'"', s):
                body = s[m.start(): m.start() + 2500]
                if "enforce_step_up(user)" in body:
                    found = True
            if not found and p.name == "retention.py" and route.startswith("/admin/retention/"):
                short = route[len("/admin/retention"):]
                for m in re.finditer(r'@router\.post\("' + re.escape(short) + r'"', s):
                    if "enforce_step_up(user)" in s[m.start(): m.start() + 2500]:
                        found = True
        if not found:
            missing.append(f"{method} {path}")
    assert not missing, missing

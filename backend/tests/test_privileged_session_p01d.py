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
PD-18  coverage guard: every platform gate in every mounted module enforces
       the session; every route of the step-up inventory enforces step-up
       before its first effect; every alias maps to a covered handler
PD-19  (R-465-01) the whole step-up inventory: a stale step-up is refused with
       zero effects on every route; a fresh one passes the gate; a bare token
       is refused; apply-only routes step up on apply and not on a dry run;
       an editor alias is refused like its handler
PD-20  (R-465-02) the top-level notifications platform branch needs the
       verdict (no provider call on refusal) and no step-up
PD-21  (R-465-03) recovery codes are claimed atomically: same code twice,
       distinct codes, sign-in against step-up, replacement, storage failure,
       sequential reuse
PD-22  (R-465-04) the operator reset is a durable, resumable operation with a
       session barrier: each write failure, a landed-but-lost acknowledgement,
       retry, old refresh after re-enrolment, concurrent sign-in
PD-23  (R-465-07) the documented launcher works from the backend directory
PD-24  (R-465-06) the verdict header is exposed cross-origin; sign-in
       responses carry the session state
PD-25  replacing the authenticator ends every other session and refresh
       token of the account (a session proven with the old factor never
       outlives it); the replacing session keeps its privilege
PD-26  the version guard needs no clock: after a reset, a session row and a
       refresh token stamped with a time AFTER the barrier but issued under
       the old session_version are refused; the reset's cleanup is scoped by
       version, not by time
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

import subprocess
from concurrent.futures import ThreadPoolExecutor

import jwt as pyjwt
import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from core import mfa  # noqa: E402
from core import privileged_session as ps  # noqa: E402
from core import audit_policy  # noqa: E402
from core.auth import create_token  # noqa: E402
from core.config import JWT_ALG, JWT_SECRET  # noqa: E402
from scripts import reset_platform_mfa as reset_script  # noqa: E402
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


@pytest.mark.parametrize("account_role,platform_role", [
    ("horse_owner", None), ("barn_manager", None),
    ("horse_owner", "super_admin"), ("horse_owner", "platform_admin"), ("horse_owner", "support_admin"),
    ("horse_owner", "billing_admin"), ("horse_owner", "read_only_auditor"),
])
def test_pd3b_the_challenge_says_whether_this_account_can_be_remembered(client, isolated_app_database,
                                                                       account_role, platform_role):
    """The sign-in screen offered "Remember this device" to every account, though a platform role is never
    remembered (pd3). The challenge now says which (can_remember_device), its other fields stay, and the answer
    matches what mfa/verify does with remember_device=True."""
    db = isolated_app_database
    email, s = _signup(client, account_role)
    if platform_role:
        db.users.update_one({"id": s["user"]["id"]}, {"$set": {"platform_role": platform_role}})
    secret, _, _ = _enrol(client, s["token"])
    login = client.post("/api/auth/login", json={"email": email, "password": SECRET_PWD})
    assert login.status_code == 200, login.text
    challenge = login.json()
    assert challenge["mfa_required"] is True and challenge["challenge"] and challenge["expires_in_seconds"] == 300
    assert challenge["can_remember_device"] is (platform_role is None)
    ok = client.post("/api/auth/mfa/verify", json={"challenge": challenge["challenge"], "code": mfa.totp_now(secret),
                                                   "remember_device": True})
    assert ok.status_code == 200, ok.text
    assert ("device_token" in ok.json()) is challenge["can_remember_device"]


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
    r = client.post("/api/auth/mfa/disable", headers=_bearer(plain["token"]), json={"code": "000000"})
    assert r.status_code == 409, "the factor-off answer comes before the session gate"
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


def _run_reset(argv, out, wrap=None):
    """Run the operator script against the real test database through its
    own Motor client (the way an operator runs it), optionally through a
    fault-injecting wrapper. Returns the exit code."""
    from motor.motor_asyncio import AsyncIOMotorClient

    async def _go():
        mclient = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=5000)
        try:
            db = mclient[os.environ["DB_NAME"]]
            args = reset_script.parse_args(argv)
            return await reset_script.run(wrap(db) if wrap else db, args, out=out)
        finally:
            mclient.close()

    return asyncio.run(_go())


class _Faulty:
    """A database view whose named collection methods raise (or write, then
    raise, when ``after`` is set: the landed-but-lost acknowledgement)."""

    def __init__(self, db, faults):
        self._db, self._faults = db, dict(faults)

    def __getitem__(self, name):
        coll = self._db[name]
        faults = {m: mode for (c, m), mode in self._faults.items() if c == name}
        if not faults:
            return coll
        inner = self

        class _Coll:
            def __getattr__(self, attr):
                real = getattr(coll, attr)
                mode = faults.get(attr)
                if mode is None:
                    return real

                async def failing(*a, **kw):
                    if mode == "after":
                        await real(*a, **kw)
                    inner._faults.pop((name, attr), None)  # one failure, then the real thing
                    raise RuntimeError("injected storage failure")
                return failing
        return _Coll()

    def __getattr__(self, name):
        return self[name]


_RESET_BASE = ["--operator", "cowork", "--reason", "lost authenticator, no recovery codes", "--ticket", "SUP-1"]


def test_pd13_the_operator_reset_script_refuses_the_wrong_account_dry_runs_then_resets_without_printing_a_secret(client, isolated_app_database):
    db = isolated_app_database
    # A platform account enrolled and signed in (real rows: user, refresh token, privileged session).
    email, secret, codes, sess = _platform_account(client, db)
    founder = db.users.find_one({"email": email})
    c_email, c = _signup(client)
    _enrol(client, c["token"])
    s_email, st = _signup(client)
    db.users.update_one({"id": st["user"]["id"]}, {"$set": {"platform_role": "support_admin"}})
    db.refresh_tokens.insert_one({"id": "r-other", "user_id": "other", "revoked": False, "token_hash": "x",
                                  "expires_at": _iso(_now() + timedelta(days=1)), "created_at": _iso(_now())})
    db.privileged_sessions.insert_one({"sid": "s-other", "user_id": "other", "revoked_at": None})
    out = []
    assert _run_reset(["--email", c_email, *_RESET_BASE, "--apply"], out.append) == 3
    assert _run_reset(["--email", s_email, *_RESET_BASE, "--apply"], out.append) == 4
    assert _run_reset(["--email", "nobody@example.com", *_RESET_BASE, "--apply"], out.append) == 2
    assert _run_reset(["--email", email, *_RESET_BASE], out.append) == 0
    row = db.users.find_one({"email": email})
    assert row["mfa_enabled"] is True and row.get("session_version", 0) == founder.get("session_version", 0), "a dry run writes nothing"
    assert db.platform_mfa_resets.count_documents({}) == 0
    before_version = int(row.get("session_version") or 0)
    assert _run_reset(["--email", email.upper(), *_RESET_BASE, "--apply"], out.append) == 0
    row = db.users.find_one({"email": email})
    assert row["mfa_enabled"] is False and row["session_version"] == before_version + 1
    assert not any(k in row for k in ("mfa_secret", "mfa_recovery_hashes", "mfa_trusted_devices", "mfa_pending_secret"))
    assert row["mfa_reset_by_operator_at"] and row[ps.BARRIER_FIELD] and row["mfa_reset_operation_id"].startswith("mfareset_")
    assert db.refresh_tokens.count_documents({"user_id": founder["id"], "revoked": False}) == 0
    assert db.refresh_tokens.find_one({"id": "r-other"})["revoked"] is False
    assert db.privileged_sessions.count_documents({"user_id": founder["id"], "revoked_at": None}) == 0
    assert db.privileged_sessions.find_one({"sid": "s-other"})["revoked_at"] is None
    audit = list(db.audit_log.find({"action": reset_script.AUDIT_ACTION}))
    assert len(audit) == 1 and audit[0]["operator"] == "cowork" and audit[0]["metadata"]["ticket"] == "SUP-1"
    assert audit[0]["metadata"]["before"]["recovery_codes_left"] == 8 and audit[0]["metadata"]["after"]["mfa_enabled"] is False
    op = db.platform_mfa_resets.find_one({"user_id": founder["id"]})
    assert op["state"] == "completed" and all(op["steps"].get(step) for step in reset_script.STEPS)
    assert op["clock_source"] == "server", "the time-based guard is stamped from the database server's clock, not the operator's"
    assert row[ps.BARRIER_FIELD] == op["created_at"]
    # The audit row has the shape core/audit.build_entry writes (the portal viewer sorts and filters on ts).
    assert audit[0]["ts"] and audit[0]["ts"] == audit[0]["timestamp"] and audit[0]["actor_email"] is None and audit[0]["barn_id"] is None
    assert audit[0]["metadata"]["clock_source"] == "server" and audit[0]["metadata"]["barrier"] == row[ps.BARRIER_FIELD]
    assert "DONE: " in "\n".join(out) and "0 open session(s), 0 live refresh token(s)" in "\n".join(out)
    assert audit[0]["id"] == reset_script.audit_id(op["id"])
    text = "\n".join(out) + repr(audit) + repr(op)
    assert secret not in text and not any(code in text for code in codes)
    assert "DRY RUN" in text and "INTENT" in text and "DONE" in text
    # Nothing left to resume: a further apply is refused as "not on".
    assert _run_reset(["--email", email, *_RESET_BASE, "--apply"], out.append) == 4


def test_pd14_after_the_operator_reset_the_account_re_enrols_and_regains_privilege(client, isolated_app_database):
    db = isolated_app_database
    email, secret, codes, sess = _platform_account(client, db)
    assert _portal(client, sess["token"]).status_code == 200
    out = []
    assert _run_reset(["--email", email, "--operator", "cowork", "--reason", "runbook test", "--ticket", "SUP-2", "--apply"], out.append) == 0
    assert client.get("/api/auth/me", headers=_bearer(sess["token"])).status_code == 401, "every session ended"
    assert client.post("/api/auth/refresh", json={"refresh_token": sess["refresh_token"]}).status_code == 401
    plain = client.post("/api/auth/login", json={"email": email, "password": SECRET_PWD}).json()
    assert plain.get("token") and not plain.get("mfa_required")
    assert plain["user"]["privileged_session"]["code"] == "enrolment_required", "the sign-in response reports the state"
    assert _code(_portal(client, plain["token"])) == "enrolment_required"
    new_secret, new_codes, confirmed = _enrol(client, plain["token"])
    assert confirmed["sign_in_again"] is True
    again = _login_with_code(client, email, mfa.totp_now(new_secret))
    assert again["user"]["privileged_session"] == {"ok": True, "code": None, "step_up_at": again["user"]["privileged_session"]["step_up_at"],
                                                   "auth_time": again["user"]["privileged_session"]["auth_time"]}
    assert _portal(client, again["token"]).status_code == 200
    assert db.audit_log.count_documents({"action": reset_script.AUDIT_ACTION}) == 1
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
    # A route payment never gates (the read gate refuses an unpaid self-serve owner's product reads, by design).
    assert client.get("/api/account/context", headers=h).status_code == 200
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


def _mounted_sources():
    """Every Python module under backend/ that the application can mount or
    import (R-465-02: root-level modules such as notifications.py included);
    tests and scripts excluded."""
    out = {}
    for path in BACKEND.rglob("*.py"):
        rel = path.relative_to(BACKEND).parts
        if rel[0] in ("tests", "scripts") or any(part in ("__pycache__", "node_modules") or part.startswith(".") for part in rel):
            continue
        out[path] = path.read_text()
    return out


def _strip_comments(body: str) -> str:
    """Code only: docstrings and full-line / trailing # comments removed, so a
    guard never matches a mention. Strings are left alone except docstrings."""
    import io
    import textwrap
    import tokenize
    out = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(textwrap.dedent(body)).readline):
            if tok.type == tokenize.COMMENT:
                continue
            if tok.type == tokenize.STRING and tok.string.startswith(('"""', "\'\'\'")):
                continue
            out.append(tok.string if tok.type not in (tokenize.NEWLINE, tokenize.NL, tokenize.INDENT, tokenize.DEDENT) else " ")
        return " ".join(out)
    except (tokenize.TokenError, IndentationError, SyntaxError):
        # A fragment the tokenizer cannot finish: strip docstrings and comment lines textually.
        body = re.sub(r'"""[\s\S]*?"""', '', body)
        return re.sub(r"(?m)(^\s*#.*$|\s+#.*$)", "", body)


def _statement_block(text: str, pos: int) -> str:
    """The smallest statement holding `pos`, as Python reads it: the whole statement, its else and elif branches
    included, and comments and layout left out (ast.unparse)."""
    import ast
    line_start = text.rfind("\n", 0, pos) + 1
    at = (text.count("\n", 0, pos) + 1, len(text[line_start:pos].encode()))  # ast columns count UTF-8 bytes
    holding = [node for node in ast.walk(ast.parse(text)) if isinstance(node, ast.stmt)
               and (node.lineno, node.col_offset) <= at < (node.end_lineno, node.end_col_offset)]
    return ast.unparse(max(holding, key=lambda node: (node.lineno, node.col_offset)))


def _handler_body(src: dict, method: str, route: str):
    """The source of the one handler whose decorator names `route` (full
    mounted path minus /api, or the suffix a prefixed router declares), cut
    at the next decorator or top-level statement."""
    parts = route.split("/")
    for cut in range(1, len(parts)):
        suffix = "/" + "/".join(parts[cut:])
        hits = []
        for path, text in src.items():
            for m in re.finditer(r'@router\.' + method.lower() + r'\("' + re.escape(suffix) + r'"', text):
                nxt = re.search(r"\n    @router\.|\n    router\.|\n    @|\n\S", text[m.end():])
                end = m.end() + (nxt.start() if nxt else 3000)
                hits.append((path.name, _strip_comments(text[m.start():end])))
        if hits:
            return suffix, hits
    return None, []


def test_pd18_every_platform_gate_enforces_the_session_and_every_sensitive_action_enforces_step_up():
    src = _mounted_sources()
    names = {p.name for p in src}
    assert {"notifications.py", "server.py", "auth_security.py"} <= names, "root-level modules are scanned"
    # Every module server.py imports from the backend tree is in the scan.
    server = (BACKEND / "server.py").read_text()
    for mod in re.findall(r"^from ([\w.]+) import", server, re.M):
        candidate = BACKEND.joinpath(*mod.split(".")).with_suffix(".py")
        if candidate.exists():
            assert candidate in src, f"{mod} mounted but not scanned"
    perms = (BACKEND / "core" / "permissions.py").read_text()
    gate = perms[perms.index("def require_platform_role"):]
    assert "privileged_session.enforce(user)" in gate and "privileged_session.touch_activity(user)" in gate
    # Every other platform-role check, in every mounted module, goes through enforce / ok / evaluate.
    from collections import Counter
    # A check that only refuses platform staff (it raises, and the route's own checks still follow it) opens nothing,
    # so it needs no session. Each one is named here by its path under backend/, with its reason, and pinned to the
    # code of the statement holding it (as ast.unparse gives it, else and elif branches included), so a second one, or
    # any change to that statement's code, is reviewed. Where the statement sits is the route's own tests' to hold.
    platform_refusals = {
        "routes/manager_pulse.py": (
            "if platform_role(user) in PLATFORM_ROLES and user.get('barn_id') == user.get('home_barn_id'):\n"
            "    row = await db.users.find_one({'id': user.get('id')}, {'_id': 0, 'barn_id': 1})\n"
            "    if not str((row or {}).get('barn_id') or '').strip():\n"
            "        raise HTTPException(404, 'Not found')",
            "a platform account with no barn of its own and none chosen gets 404, not the legacy primary barn's pulse "
            "(FF-29-R005); the route's barn-management check follows it"),
    }
    offenders, refusing = [], {}
    for p, text in src.items():
        if p.name in ("permissions.py", "privileged_session.py", "audit_route.py"):
            continue
        for m in re.finditer(r"has_platform_role\(|platform_role\(user\) in PLATFORM_ROLES|_platform_role\(user\) in PLATFORM_ROLES|platform_role in PLATFORM_ROLES", text):
            window = text[m.start(): m.start() + 700]
            if not re.search(r"privileged_session\.(enforce|enforce_step_up|ok|evaluate)\(|_privileged\(user\)|_privileged_ok\(user\)|not in PLATFORM_ROLES", window):
                where, line = p.relative_to(BACKEND).as_posix(), text[:m.start()].count(chr(10)) + 1
                if where in platform_refusals:
                    refusing.setdefault(where, []).append((line, _statement_block(text, m.start())))
                else:
                    offenders.append(f"{p.name}:{line}")
    assert not offenders, offenders
    assert {where: [block for _line, block in found] for where, found in refusing.items()} == {
        where: [block] for where, (block, _why) in platform_refusals.items()}, refusing
    # A check that an account is NOT platform staff is an exemption for staff, never a grant, and the spellings above
    # (which look for "in") do not see it. Each one is named here with its reason, so a new one is reviewed.
    # Counted per file, so a second exemption in a named file is reviewed too.
    staff_exemptions = {
        "paywall_gate.py": (1, "platform staff are never sent to billing (lead, 11 Nov 2026): a 402 would hide the "
                               "route's own no_session / step_up_required refusal; it opens nothing a route would refuse"),
    }
    exempting = Counter(
        p.name
        for p, text in src.items() if p.name not in ("permissions.py", "privileged_session.py", "audit_route.py")
        for m in re.finditer(r"platform_role\(\s*\w+\s*\) not in PLATFORM_ROLES", text)
    )
    assert exempting == Counter({name: n for name, (n, _why) in staff_exemptions.items()}), exempting
    # The central check: enforce refuses a stale step-up on an inventory route.
    enforce_src = (BACKEND / "core" / "privileged_session.py").read_text()
    body = enforce_src[enforce_src.index("def enforce("):enforce_src.index("def ok(")]
    assert 'step_up_needed' in body and '_refuse("step_up_required"' in body
    # Every inventory route (canonical and apply-only) has exactly one handler,
    # and that handler calls enforce_step_up in code (not in a comment) before
    # its first await, i.e. before any read or write it could perform.
    missing, late, ambiguous = [], [], []
    for method, path in sorted(ps.STEP_UP_ACTIONS | ps.STEP_UP_ON_APPLY_ACTIONS):
        if path in ps.STEP_UP_ALIASES:
            continue
        suffix, hits = _handler_body(src, method, path[len("/api"):])
        if len(hits) != 1:
            ambiguous.append(f"{method} {path} -> {[h[0] for h in hits]}")
            continue
        body = hits[0][1]  # token-joined: spacing inside calls is not significant
        gate = re.search(r"enforce_step_up\s*\(\s*user\s*\)", body)
        if gate is None:
            missing.append(f"{method} {path} ({hits[0][0]})")
            continue
        at = gate.start()
        awaited = re.search(r"\bawait\b", body)
        first_await = awaited.start() if awaited else -1
        if 0 <= first_await < at:
            late.append(f"{method} {path} ({hits[0][0]}): an await precedes the step-up")
    assert not ambiguous, ambiguous
    assert not missing, missing
    assert not late, late
    # Every alias maps to a covered handler and is matched by the central check;
    # the adapter installer binds exactly those actions.
    installers = {name: (BACKEND / "core" / name).read_text()
                  for name in ("admin_editor_commands.py", "notification_editor_commands.py")}
    for alias, canonical in ps.STEP_UP_ALIASES.items():
        assert ("POST", canonical) in ps.STEP_UP_ACTIONS, alias
        assert ps.requires_step_up("POST", alias) and ps.requires_step_up("POST", alias.replace("/api/", "/api/")), alias
        action = alias.rsplit("/", 1)[1]
        assert any(f"'{action}'" in text for text in installers.values()), alias
    # The inventory is a superset of the D-08 fail-closed actions (money,
    # messaging, critical) and of every D-08a fail-closed action whose Founder
    # note names the D-03 step-up.
    # D-03 (4) binds the step-up to money, messaging and critical actions, so the rule covers
    # P01-E's set and the D-08a subtypes that are sensitive in the permission matrix. An
    # administrative mutation (a billing note) does not take it.
    step_up_subtypes = {"access_change", "financial_configuration", "eligibility_override",
                        "financial_reconciliation", "cryptographic_custody", "destructive_maintenance"}
    for method, path in audit_policy._P01E_FAIL_CLOSED_ACTIONS:
        assert (method, path) in ps.STEP_UP_ACTIONS | ps.STEP_UP_ON_APPLY_ACTIONS, f"D-08 {method} {path}"
    for (method, path), subtype in audit_policy._D08A_ACTION_SUBTYPE.items():
        if subtype in step_up_subtypes:
            assert (method, path) in ps.STEP_UP_ACTIONS | ps.STEP_UP_ON_APPLY_ACTIONS, f"D-08a {subtype} {method} {path}"
        else:
            assert subtype == "administrative_mutation", (method, path, subtype)
    assert audit_policy.FAIL_CLOSED_ACTIONS == (
        audit_policy._P01E_FAIL_CLOSED_ACTIONS | set(audit_policy._D08A_ACTION_SUBTYPE))
    import csv
    approved = ROOT / "docs" / "admin_portal" / "decisions" / "founder_decisions_2026-10-18" / "audit_route_classifications_approved.csv"
    # Retired since the table was approved: no handler, so neither inventory lists it.
    retired = {("POST", "/api/seed")}
    assert not retired & (ps.STEP_UP_ACTIONS | ps.STEP_UP_ON_APPLY_ACTIONS | audit_policy.ALL_CLASSIFIED)
    with approved.open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            if (row["method"], row["path"]) in retired:
                continue
            if row["approved_audit_class"] == "FAIL_CLOSED_ACTION" and "D03" in row["permission_gate_notes_for_matrix_reconciliation"]:
                assert (row["method"], row["path"]) in ps.STEP_UP_ACTIONS | ps.STEP_UP_ON_APPLY_ACTIONS, f"D-08a {row['method']} {row['path']}"
    # The verdict-only platform branches are named, and their handlers enforce the verdict.
    for (method, path), reason in ps.VERDICT_ONLY_PLATFORM_BRANCHES.items():
        suffix, hits = _handler_body(src, method, path[len("/api"):])
        assert len(hits) == 1 and re.search(r"privileged_session\s*\.\s*enforce\s*\(\s*user\s*\)", hits[0][1]), (path, reason)


# ---------------------------------------------------------------------------
# R-465-01: the whole inventory, behaviourally.

_INVENTORY_REQUESTS = {
    "/api/admin/billing/subscriptions/{subscription_id}/refund": ("sub_p01d", {"reason": "p01d", "operation_id": "op_p01d_refund_01"}),
    "/api/admin/billing/subscriptions/{subscription_id}/void": ("sub_p01d", {"reason": "p01d", "operation_id": "op_p01d_void_01"}),
    "/api/admin/billing/subscriptions/{subscription_id}/credit": ("sub_p01d", {"amount_cents": 100, "reason": "p01d", "operation_id": "op_p01d_credit_01"}),
    "/api/admin/billing/provider-invoices/{invoice_id}/void": ("inv_p01d", {"reason": "p01d", "operation_id": "op_p01d_pvoid_01"}),
    "/api/admin/billing/provider-invoices/{invoice_id}/refund": ("inv_p01d", {"reason": "p01d", "operation_id": "op_p01d_prefund_01"}),
    "/api/admin/billing/dunning/tick": (None, {}),
    "/api/admin/billing/operations/{operation_id}/reconcile": ("op_p01d_reconcile", {}),
    "/api/admin/subscriptions/email-pass": (None, {}),
    "/api/admin/care-reminders/run": (None, {}),
    "/api/admin/digest/run-now": (None, {}),
    "/api/admin/weekly-recap/run-now": (None, {}),
    "/api/admin/billing/kyc/reminders/run": (None, {}),
    "/api/admin/provider-invoices/run": (None, {}),
    "/api/admin/retention/legal-holds": (None, {"reference": "p01d-hold", "reason": "p01d reason", "scope": {"user_id": "u-p01d"}}),
    "/api/admin/retention/legal-holds/{hold_id}/lift": ("hold_p01d", {"note": "p01d"}),
    "/api/admin/portal/users/{user_id}/suspend": ("TARGET", {}),
    "/api/admin/portal/users/{user_id}/approve": ("TARGET", {}),
    "/api/admin/portal/users/{user_id}/reject": ("TARGET", {"review_note": "p01d"}),
    "/api/admin/portal/users/{user_id}/reactivate": ("TARGET", {}),
    "/api/admin/portal/facilities/{barn_id}/disable": ("barn_p01d", {"reason_category": "other", "reason_details": "p01d"}),
    "/api/admin/portal/facilities/{barn_id}/reenable": ("barn_p01d", {}),
    "/api/admin/review-queue/{user_id}/approve": ("TARGET", {}),
    "/api/admin/review-queue/{user_id}/reject": ("TARGET", {"reason": "p01d"}),
    "/api/admin/provider-credentials/{credential_id}/decision": ("cred_p01d", {"action": "reject", "expected_revision": 0, "reason": "p01d"}),
    "/api/admin/provider-credentials/{credential_id}/reopen": ("cred_p01d", {"reason": "p01d reopen reason", "expected_revision": 0}),
    "/api/admin/billing/providers/{user_id}/fee-tier": ("TARGET", {"tier": "standard", "reason": "p01d"}),
    "/api/admin/billing/practices/{practice_id}/fee-tier": ("prac_p01d", {"tier": "standard", "reason": "p01d"}),
    "/api/admin/billing/barns/{barn_id}/platform-fee": ("barn_p01d", {"mode": "default", "reason": "p01d"}),
    "/api/admin/billing/comps": (None, {"plan_tier_code": "starter_barn", "barn_id": "barn_p01d", "reason": "p01d comp reason"}),
    "/api/admin/billing/comps/{subscription_id}/end": ("comp_p01d", {"reason": "p01d end reason"}),
    "/api/admin/billing/free-periods": (None, {"plan_tier_code": "starter_barn", "barn_id": "barn_p01d", "ends_at": "2027-03-01T17:00:00Z", "reason": "p01d free period reason"}),
    "/api/admin/billing/free-periods/{subscription_id}/end-date": ("comp_p01d", {"ends_at": "2027-03-01T17:00:00Z", "reason": "p01d end date reason"}),
    "/api/admin/billing/free-periods/{subscription_id}/end": ("comp_p01d", {"reason": "p01d end reason"}),
    "/api/admin/billing/free-periods/set-up": (None, {"full_name": "P01D Facility", "email": "p01d@example.com", "kind": "facility", "plan_tier_code": "starter_barn", "ends_at": "2027-03-01T17:00:00Z", "reason": "p01d set-up reason"}),
    "/api/admin/billing/free-periods/{subscription_id}/set-up-link": ("comp_p01d", {}),
    "/api/admin/billing/kyc/accounts/{kind}/{account_id}/override": ("provider/TARGET", {"action": "hold", "reason": "p01d hold"}),
    "/api/admin/billing/resync": (None, {"kind": "subscription", "stripe_id": "sub_p01d"}),
    "/api/admin/billing/subscriptions/{subscription_id}/resync": ("sub_p01d", {}),
    "/api/admin/billing/kyc/accounts/{kind}/{account_id}/resync": ("provider/TARGET", {"reason": "p01d resync"}),
    "/api/admin/billing/invoices/{invoice_id}/checkout-lookup": ("inv_p01d", {"reason": "p01d lookup"}),
    "/api/admin/billing/provider-invoices/{invoice_id}/checkout-lookup": ("pinv_p01d", {"reason": "p01d lookup"}),
    "/api/admin/billing/invoices/{invoice_id}/checkout-settle": ("inv_p01d", {"reason": "p01d settle"}),
    "/api/admin/billing/provider-invoices/{invoice_id}/checkout-settle": ("pinv_p01d", {"reason": "p01d settle"}),
    "/api/admin/billing/invoices/{invoice_id}/checkout-release": ("inv_p01d", {"reason": "p01d release"}),
    "/api/admin/billing/provider-invoices/{invoice_id}/checkout-release": ("pinv_p01d", {"reason": "p01d release"}),
    "/api/admin/billing/barn-credit/applications/{entry_id}/give-back": ("bce_p01d", {"reason": "p01d give back", "evidence_reference": "p01d-ref"}),
    "/api/admin/billing/trainer-package-purchases/{purchase_id}/resync": ("tpp_p01d", {}),
    "/api/admin/billing/payouts/backfill": (None, {"account_id": "acct_p01d_123456"}),
    # R-465-M01: the platform's messaging entry points outside /api/admin.
    "/api/notifications/sms/proof-send": (None, {"phone_number": "+18165550100"}),
    "/api/notifications/drain": (None, {}),
}


def _fill(path: str, value, target: str) -> str:
    if value is None:
        return path
    value = value.replace("TARGET", target)
    out = path
    for piece in value.split("/"):
        out = re.sub(r"\{[^}]+\}", piece, out, count=1)
    return out


def _counts(db) -> dict:
    """A content fingerprint per collection (every document, sorted by _id), so
    an in-place $set / $inc on an existing row counts as an effect too."""
    import hashlib
    import json
    out = {}
    for name in db.list_collection_names():
        docs = sorted((json.dumps(d, sort_keys=True, default=str) for d in db[name].find({})), key=lambda t: t)
        out[name] = (len(docs), hashlib.sha256("\n".join(docs).encode()).hexdigest())
    return out


def test_pd19_the_whole_step_up_inventory_refuses_a_stale_step_up_with_zero_effects(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")  # the credential routes are 404 while it is off
    monkeypatch.setenv("FINANCE_FEATURES", "free_period")  # so are the free-period routes: they check it first
    import notifications as notifications_module

    async def _no_drain(_db, _mailer=None):  # the fresh pass must not dispatch anything from this database
        return 0
    monkeypatch.setattr(notifications_module, "drain_once", _no_drain)
    email, secret, codes, sess = _platform_account(client, db, role="super_admin")
    me = db.users.find_one({"email": email})
    db.users.update_one({"id": me["id"]}, {"$set": {"role": "admin"}})  # the legacy routes also want the barn role admin
    target = _suspend_target(client, db)
    h = _bearer(sess["token"])
    bare = _bearer(create_token(me["id"], "admin", me.get("barn_id"), session_version=0))
    sid = _sid(sess["token"])
    stale = {"$set": {"step_up_at": _iso(_now() - timedelta(minutes=11))}}
    missing_requests = [p for m, p in ps.STEP_UP_ACTIONS if p not in ps.STEP_UP_ALIASES and p not in _INVENTORY_REQUESTS]
    assert not missing_requests, missing_requests
    for method, path in sorted(ps.STEP_UP_ACTIONS):
        if path in ps.STEP_UP_ALIASES:
            continue
        value, body = _INVENTORY_REQUESTS[path]
        url = _fill(path, value, target)
        send = getattr(client, method.lower())
        # Stale step-up: refused, and nothing in the database changed but the audit log (the denial row).
        db.privileged_sessions.update_one({"sid": sid}, stale)
        before = _counts(db)
        r = send(url, headers=h, json=body)
        assert r.status_code == 403 and _code(r) == "step_up_required", (method, path, r.status_code, r.text)
        time.sleep(0.05)
        after = _counts(db)
        changed = {k for k in set(before) | set(after) if before.get(k, 0) != after.get(k, 0)} - {"audit_log"}
        assert not changed, (method, path, changed)
        # No session at all: refused before anything else.
        r = send(url, headers=bare, json=body)
        assert r.status_code == 403 and _code(r) == "no_session", (method, path, r.status_code, r.text)
        # A fresh step-up passes the gate (whatever the handler then says about the fake target).
        db.privileged_sessions.update_one({"sid": sid}, {"$set": {"step_up_at": _iso(_now())}})
        r = send(url, headers=h, json=body)
        assert _code(r) != "step_up_required" and r.status_code != 403, (method, path, r.status_code, r.text)
    # Apply-only routes: a dry run never asks for the step-up; an apply run does.
    db.privileged_sessions.update_one({"sid": sid}, stale)
    for path in ("/api/admin/retention/run", "/api/admin/retention/recovery/rewrap"):
        r = client.post(path, headers=h, json={"apply": False, "limit": 1})
        assert _code(r) != "step_up_required" and r.status_code == 200, (path, r.status_code, r.text)
        r = client.post(path, headers=h, json={"apply": True, "limit": 1})
        assert r.status_code == 403 and _code(r) == "step_up_required", (path, r.status_code, r.text)
    # An editor alias is refused like its handler (the central check matches the alias path).
    db.users.update_one({"id": target}, {"$set": {"account_status": "suspended"}})
    source = client.get("/api/editor-sources/admin_user_action_editor", headers=h, params={"subject_id": target})
    assert source.status_code == 200, source.text
    cmd = {"request_id": "p01d-alias-1", "base_version": source.json()["source_version"],
           "context": {"subject_id": target, "source_version": "everyday-editor:v1", "record_id": "reactivate"}, "data": {}}
    r = client.post("/api/editor-commands/admin_user_action_editor/reactivate", headers=h, json=cmd)
    assert r.status_code == 403 and _code(r) == "step_up_required", r.text
    assert db.users.find_one({"id": target})["account_status"] == "suspended", "no effect through the alias"
    db.privileged_sessions.update_one({"sid": sid}, {"$set": {"step_up_at": _iso(_now())}})
    r = client.post("/api/editor-commands/admin_user_action_editor/reactivate", headers=h, json=cmd)
    assert r.status_code == 200, r.text
    assert db.users.find_one({"id": target})["account_status"] == "active"
    # The whole inventory is what the packet says it is.
    assert len(ps.STEP_UP_ACTIONS) == 57 and len(ps.STEP_UP_ON_APPLY_ACTIONS) == 2


# ---------------------------------------------------------------------------
# R-465-02: the top-level notifications platform branch.

class _StubHttp:
    calls = 0

    def __init__(self, *a, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, json=None, **kw):
        _StubHttp.calls += 1

        class R:
            status_code = 200
            headers = {"content-type": "application/json"}

            def json(self):
                return {"data": {"status": "ok", "id": "ticket-p01d"}}
        return R()


def test_pd20_the_notifications_platform_branch_needs_the_verdict_and_no_provider_call_happens_on_refusal(client, isolated_app_database, monkeypatch):
    import notifications as notifications_module
    db = isolated_app_database
    monkeypatch.setattr(notifications_module.httpx, "AsyncClient", _StubHttp)
    _StubHttp.calls = 0
    email, secret, _, sess = _platform_account(client, db, role="super_admin")  # barn role horse_owner, platform super_admin
    me = db.users.find_one({"email": email})
    db[notifications_module.PUSH_TOKEN_COLLECTION].insert_one({
        "user_id": me["id"], "enabled": True, "provider": "expo", "expo_push_token": "ExponentPushToken[p01d]",
        "token_hash": "h-p01d", "updated_at": _iso(_now())})
    bare = _bearer(create_token(me["id"], me["role"], me.get("barn_id"), session_version=0))
    r = client.post("/api/notifications/push-proof/send-me", headers=bare)
    assert r.status_code == 403 and _code(r) == "no_session", r.text
    assert _StubHttp.calls == 0 and db[notifications_module.PUSH_SEND_COLLECTION].count_documents({}) == 0
    # A stale step-up is not required here (verdict-only branch: the proof goes to the caller's own device).
    db.privileged_sessions.update_one({"sid": _sid(sess["token"])}, {"$set": {"step_up_at": _iso(_now() - timedelta(minutes=11))}})
    r = client.post("/api/notifications/push-proof/send-me", headers=_bearer(sess["token"]))
    assert r.status_code == 200, r.text
    assert _StubHttp.calls == 1
    # An expired session is refused like everywhere else.
    db.privileged_sessions.update_one({"sid": _sid(sess["token"])}, {"$set": {"last_activity_at": _iso(_now() - timedelta(minutes=31))}})
    r = client.post("/api/notifications/push-proof/send-me", headers=_bearer(sess["token"]))
    assert r.status_code == 403 and _code(r) == "expired_idle"
    assert _StubHttp.calls == 1
    # A barn admin keeps the ordinary branch (no platform role, no verdict needed).
    a_email, a = _signup(client)
    db.users.update_one({"id": a["user"]["id"]}, {"$set": {"role": "admin"}})
    r = client.post("/api/notifications/push-proof/send-me", headers=_bearer(a["token"]))
    assert r.status_code == 404 and ps.HEADER.lower() not in {k.lower() for k in r.headers}, r.text


# ---------------------------------------------------------------------------
# Codex R-465-M01: the notification entry points outside /api/admin need the
# step-up, whichever path reaches the handler, with zero effects on refusal.

def _the_apps_own_dispatcher() -> bool:
    """True inside the session app's background dispatcher (the supervisor task core/lifespan.py starts), whose passes
    run every POLL_INTERVAL_SECONDS whatever a test is doing. A stub of drain_once uses it to leave those passes out."""
    task = asyncio.current_task()
    return task is not None and "_notification_dispatcher_supervisor" in task.get_coro().__qualname__


class _StubSms:
    calls = 0

    def __init__(self, *a, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, data=None, auth=None, **kw):
        _StubSms.calls += 1

        class R:
            status_code = 200

            def json(self):
                return {"sid": "SMp01d", "status": "queued"}
        return R()


def test_pd27_sms_proof_drain_and_the_sms_editor_alias_need_a_fresh_step_up(client, isolated_app_database, monkeypatch):
    import notifications as notifications_module
    db = isolated_app_database
    monkeypatch.setattr(notifications_module.httpx, "AsyncClient", _StubSms)
    monkeypatch.setattr(notifications_module, "_sms_send_enabled", lambda: True)
    monkeypatch.setattr(notifications_module, "_is_sms_configured", lambda: True)
    for key in ("TWILIO_ACCOUNT_SID", "TWILIO_MESSAGING_SERVICE_SID", "TWILIO_AUTH_TOKEN"):
        monkeypatch.setenv(key, "p01d-" + key.lower())
    drained = []

    async def _drain(_db, _mailer=None):
        if _the_apps_own_dispatcher():   # only the route's passes count here
            return 0
        drained.append(1)
        return 0
    monkeypatch.setattr(notifications_module, "drain_once", _drain)
    _StubSms.calls = 0
    email, secret, codes, sess = _platform_account(client, db, role="super_admin")
    me = db.users.find_one({"email": email})
    h = _bearer(sess["token"])
    bare = _bearer(create_token(me["id"], me["role"], me.get("barn_id"), session_version=0))
    sid = _sid(sess["token"])
    stale = {"$set": {"step_up_at": _iso(_now() - timedelta(minutes=11))}}
    fresh = {"$set": {"step_up_at": _iso(_now())}}
    sms = {"phone_number": "+18165550100"}
    alias = "/api/editor-commands/notification_sms_proof/send"
    envelope = {"request_id": "request-p01d-sms-1", "base_version": "new",
                "context": {"subject_id": me["barn_id"], "source_version": "everyday-editor:v1"},  # the actor's own barn
                "data": {"phone_number": "+18165550100", "fresh_confirmed": True}}
    for path, body in (("/api/notifications/sms/proof-send", sms), ("/api/notifications/drain", {}), (alias, envelope)):
        # Stale: refused, no provider call, no drain, no delivery row.
        db.privileged_sessions.update_one({"sid": sid}, stale)
        r = client.post(path, headers=h, json=body)
        assert r.status_code == 403 and _code(r) == "step_up_required", (path, r.status_code, r.text)
        assert _StubSms.calls == 0 and not drained and db.sms_delivery_events.count_documents({}) == 0, path
        # Bare: refused before anything else.
        r = client.post(path, headers=bare, json=body)
        assert r.status_code == 403 and _code(r) == "no_session", (path, r.status_code, r.text)
        assert _StubSms.calls == 0 and not drained, path
    # Fresh: each entry point reaches its effect exactly once.
    db.privileged_sessions.update_one({"sid": sid}, fresh)
    r = client.post("/api/notifications/sms/proof-send", headers=h, json=sms)
    assert r.status_code == 200 and _StubSms.calls == 1, r.text
    r = client.post("/api/notifications/drain", headers=h, json={})
    assert r.status_code == 200 and len(drained) == 1, r.text
    r = client.post(alias, headers=h, json=envelope)
    assert r.status_code == 200 and _StubSms.calls == 2, r.text
    assert db.sms_delivery_events.count_documents({"direction": "outbound_proof"}) == 2
    # Inventory: both direct paths are messaging actions; the alias maps to the proof-send handler.
    assert ps.STEP_UP_CLASS[("POST", "/api/notifications/sms/proof-send")] == "messaging"
    assert ps.STEP_UP_CLASS[("POST", "/api/notifications/drain")] == "messaging"
    assert ps.STEP_UP_ALIASES[alias] == "/api/notifications/sms/proof-send"
    # The verdict-only push proof to the caller's own device is still verdict-only (R-465-02 exception kept).
    assert ("POST", "/api/notifications/push-proof/send-me") in ps.VERDICT_ONLY_PLATFORM_BRANCHES
    assert not ps.requires_step_up("POST", "/api/notifications/push-proof/send-me")


@pytest.mark.parametrize("switch,emails", [(None, True), ("0", True), ("true", False), ("Yes", False)])
def test_the_manual_drain_emails_with_the_dispatchers_mail_handle_unless_notifications_are_off(
        client, isolated_app_database, monkeypatch, switch, emails):
    """POST /api/notifications/drain claims queued events as the background dispatcher does, and each event is
    dispatched once. So the pass carries the dispatcher's mail handle: without it, every email it claims is recorded as
    not configured and never sent. DISABLE_NOTIFICATIONS, read as core/lifespan.py reads it to start the dispatcher,
    keeps email off on a service where it is set: the pass has no mail handle, and in-app delivery runs as before."""
    import mailer as mailer_module
    import notifications as notifications_module
    if switch is None:
        monkeypatch.delenv("DISABLE_NOTIFICATIONS", raising=False)
    else:
        monkeypatch.setenv("DISABLE_NOTIFICATIONS", switch)
    db = isolated_app_database
    tag = uuid.uuid4().hex[:8]
    db.users.insert_one({"id": f"mgr_{tag}", "barn_id": f"barn_{tag}", "role": "barn_manager",
                         "email": f"mgr_{tag}@example.test", "full_name": "Manager"})
    handed = []

    async def _email(_db, uid, ev, mailer, to_email=None):
        handed.append((uid, ev["id"], mailer))
        return notifications_module.EMAIL_ACCEPTED
    monkeypatch.setattr(notifications_module, "_deliver_email", _email)
    drain = notifications_module.drain_once

    # The app's own background pass waits, so the route's pass takes the event. Both stubs go in before the event does.
    async def _route_only(db_, mailer=None):
        return 0 if _the_apps_own_dispatcher() else await drain(db_, mailer)
    monkeypatch.setattr(notifications_module, "drain_once", _route_only)
    event = {"id": f"ev_{tag}", "tenant_id": "default", "barn_id": f"barn_{tag}", "event_type": "task.skipped",
             "category": "medication", "occurred_at": _iso(_now()),
             "payload_snapshot": {"title": "Evening bute", "priority": "critical"}}
    db.task_events.insert_one(dict(event))
    email, secret, codes, sess = _platform_account(client, db, role="super_admin")
    db.privileged_sessions.update_one({"sid": _sid(sess["token"])}, {"$set": {"step_up_at": _iso(_now())}})
    r = client.post("/api/notifications/drain", headers=_bearer(sess["token"]), json={})
    assert r.status_code == 200 and r.json()["drained"] >= 1, r.text
    mine = [(uid, mailer) for uid, ev_id, mailer in handed if ev_id == event["id"]]
    assert [uid for uid, _ in mine] == [f"mgr_{tag}"]
    mailer = mine[0][1]
    if emails:
        assert mailer is not None and mailer["send"] is mailer_module.send and mailer["render"] is mailer_module.render
    else:
        assert mailer is None
    stored = db.task_events.find_one({"id": event["id"]})
    assert stored["dispatched_at"] and "inbox" in stored["dispatched_channels"]   # in-app delivery as before


# ---------------------------------------------------------------------------
# Codex R-465-M02 (and its delta review): a recovery code spent on a step-up
# write goes back only on an ACKNOWLEDGED non-grant; a transport failure
# followed by a negative read-back is an unknown outcome and keeps the code
# spent, because the write may still land. One code never yields two proofs.

def test_pd28_an_unconfirmed_step_up_write_keeps_the_code_spent_unless_the_refusal_was_acknowledged(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    email, secret, codes, sess = _platform_account(client, db)
    me = db.users.find_one({"email": email})
    h = _bearer(sess["token"])
    sid = _sid(sess["token"])
    other = _login_with_code(client, email, mfa.totp_now(secret))  # a second sign-in of the same account
    h2 = _bearer(other["token"])
    stale = {"$set": {"step_up_at": _iso(_now() - timedelta(minutes=11))}}
    left = lambda: client.get("/api/auth/mfa", headers=h).json()["recovery_codes_left"]  # noqa: E731
    real_record = ps.record_step_up
    unknown = {"action": "auth.mfa.step_up_failure", "metadata.reason": "step_up_outcome_unknown"}

    def both_stale():
        db.privileged_sessions.update_one({"sid": sid}, stale)
        db.privileged_sessions.update_one({"sid": _sid(other["token"])}, stale)

    def same_code_refused_on_b(code, expected_left):
        r = client.post("/api/auth/mfa/step-up", headers=h2, json={"code": code})
        assert r.status_code == 401, r.text
        assert _row(db, other["token"])["step_up_at"] < _iso(_now() - timedelta(minutes=10)) and left() == expected_left
    before = left()
    # (1) The write lands, then its acknowledgement is lost: the grant stands, the code stays spent.
    both_stale()

    async def _landed_then_lost(d, u, now=None):
        await real_record(d, u, now)
        raise RuntimeError("acknowledgement lost after the write")
    monkeypatch.setattr(ps, "record_step_up", _landed_then_lost)
    r = client.post("/api/auth/mfa/step-up", headers=h, json={"code": codes[0]})
    assert r.status_code == 200 and r.json()["recovery_code_used"] is True, r.text
    assert _row(db, sess["token"])["step_up_at"] >= _iso(_now() - timedelta(seconds=5))
    assert left() == before - 1, "the code that bought a persisted step-up stays spent"
    assert db.audit_log.find_one({"action": "auth.mfa.step_up", "metadata.reconciled": "read_back"})
    monkeypatch.undo()
    same_code_refused_on_b(codes[0], before - 1)
    # (2) A transport error with the write still pending: the read-back sees the old stamp, the code
    #     is NOT restored (503 says it may be gone); the write then lands late and session A is
    #     stepped up by it; the same code on session B is refused: one code, one proof.
    both_stale()
    late = {}

    async def _pending(d, u, now=None):
        late["stamp"] = now
        raise RuntimeError("socket timed out; the write may still complete")
    monkeypatch.setattr(ps, "record_step_up", _pending)
    r = client.post("/api/auth/mfa/step-up", headers=h, json={"code": codes[1]})
    assert r.status_code == 503 and "may have been consumed" in r.json()["detail"], r.text
    assert left() == before - 2, "a negative read-back is not proof of a non-grant"
    assert db.audit_log.find_one({**unknown, "metadata.read_back": "stamp_not_seen"})
    monkeypatch.undo()
    db.privileged_sessions.update_one({"sid": sid, "revoked_at": None}, {"$set": {"step_up_at": ps._iso(late["stamp"])}})  # the late completion
    assert _row(db, sess["token"])["step_up_at"] >= _iso(_now() - timedelta(seconds=5)), "session A now holds the grant"
    same_code_refused_on_b(codes[1], before - 2)
    # (3) The write landed and a later step-up replaced its stamp before the read-back: a different
    #     stamp is not a non-grant either; the code stays spent.
    both_stale()

    async def _landed_then_superseded(d, u, now=None):
        await real_record(d, u, now)
        db.privileged_sessions.update_one({"sid": sid}, {"$set": {"step_up_at": _iso(_now() + timedelta(seconds=2))}})
        raise RuntimeError("acknowledgement lost")
    monkeypatch.setattr(ps, "record_step_up", _landed_then_superseded)
    r = client.post("/api/auth/mfa/step-up", headers=h, json={"code": codes[2]})
    assert r.status_code == 503 and "may have been consumed" in r.json()["detail"], r.text
    assert left() == before - 3
    monkeypatch.undo()
    same_code_refused_on_b(codes[2], before - 3)
    # (4) The read-back itself fails: the same answer, audited as a failed read-back.
    both_stale()
    monkeypatch.setattr(ps, "record_step_up", _pending)

    async def _unresolved(d, u, now):
        return None
    monkeypatch.setattr(ps, "step_up_landed", _unresolved)
    r = client.post("/api/auth/mfa/step-up", headers=h, json={"code": codes[3]})
    assert r.status_code == 503 and "may have been consumed" in r.json()["detail"], r.text
    assert left() == before - 4
    assert db.audit_log.find_one({**unknown, "metadata.read_back": "failed"})
    monkeypatch.undo()
    # (5) An ACKNOWLEDGED refusal (the row ended between the verdict and the write: the update
    #     matched no open row) is the one case that gives the code back; PD-21 proves it too.
    both_stale()

    async def _ends_first(d, u, now=None):
        db.privileged_sessions.update_one({"sid": sid}, {"$set": {"revoked_at": _iso(_now()), "revoked_reason": "race"}})
        return await real_record(d, u, now)
    monkeypatch.setattr(ps, "record_step_up", _ends_first)
    r = client.post("/api/auth/mfa/step-up", headers=h, json={"code": codes[4]})
    assert r.status_code == 403 and _code(r) == "no_session", r.text
    monkeypatch.undo()
    db.privileged_sessions.update_one({"sid": sid}, {"$set": {"revoked_at": None, "revoked_reason": None}})
    assert left() == before - 4, "the acknowledged refusal cost no code"
    # The next code still works.
    r = client.post("/api/auth/mfa/step-up", headers=h, json={"code": codes[4]})
    assert r.status_code == 200 and left() == before - 5, r.text


# ---------------------------------------------------------------------------
# R-465-03: recovery codes are claimed atomically.

def _motor_db():
    from motor.motor_asyncio import AsyncIOMotorClient
    mclient = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=5000)
    return mclient, mclient[os.environ["DB_NAME"]]


def test_pd21_recovery_codes_are_claimed_atomically(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    email, secret, codes, sess = _platform_account(client, db, role="super_admin")
    me = db.users.find_one({"email": email})
    enrolled_at = me["mfa_enrolled_at"]

    async def _direct():
        mclient, mdb = _motor_db()
        try:
            users = mdb.users
            # Same code, two concurrent claims: exactly one succeeds.
            a, b = await asyncio.gather(mfa.claim_recovery(users, me["id"], codes[0], enrolled_at=enrolled_at),
                                        mfa.claim_recovery(users, me["id"], codes[0], enrolled_at=enrolled_at))
            assert [a, b].count(True) == 1
            # Two distinct codes concurrently: both removals persist (six left, not seven).
            c, d = await asyncio.gather(mfa.claim_recovery(users, me["id"], codes[1], enrolled_at=enrolled_at),
                                        mfa.claim_recovery(users, me["id"], codes[2], enrolled_at=enrolled_at))
            assert c and d
            row = await users.find_one({"id": me["id"]}, {"mfa_recovery_hashes": 1})
            assert len(row["mfa_recovery_hashes"]) == 5
            # Sequential reuse is refused; a code of a replaced factor generation is refused (by enrolment
            # time or by secret), and a claim with the right generation is restored on request.
            assert await mfa.claim_recovery(users, me["id"], codes[1], enrolled_at=enrolled_at) is False
            assert await mfa.claim_recovery(users, me["id"], codes[3], enrolled_at="2020-01-01T00:00:00+00:00") is False
            assert await mfa.claim_recovery(users, me["id"], codes[3], secret="NOTTHESECRET") is False
            assert len((await users.find_one({"id": me["id"]}, {"mfa_recovery_hashes": 1}))["mfa_recovery_hashes"]) == 5
            assert await mfa.restore_recovery(users, me["id"], codes[1], enrolled_at=enrolled_at, secret=secret) is True
            assert await mfa.restore_recovery(users, me["id"], codes[1], enrolled_at=enrolled_at, secret=secret) is False
            assert await mfa.restore_recovery(users, me["id"], codes[2], secret="NOTTHESECRET") is False
            assert len((await users.find_one({"id": me["id"]}, {"mfa_recovery_hashes": 1}))["mfa_recovery_hashes"]) == 6
            assert await mfa.claim_recovery(users, me["id"], codes[1], enrolled_at=enrolled_at, secret=secret) is True

            # A storage failure or an unacknowledged write never grants.
            class Boom:
                async def update_one(self, *a, **kw):
                    raise RuntimeError("down")

            class Silent:
                async def update_one(self, *a, **kw):
                    return type("R", (), {"acknowledged": False, "modified_count": 1})()
            for broken in (Boom(), Silent()):
                with pytest.raises(mfa.RecoveryClaimUnknown):
                    await mfa.claim_recovery(broken, me["id"], codes[3], enrolled_at=enrolled_at)
        finally:
            mclient.close()
    asyncio.run(_direct())

    # Through the API: six parallel step-ups with one code → exactly one succeeds.
    h = _bearer(sess["token"])
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: client.post("/api/auth/mfa/step-up", headers=h, json={"code": codes[3]}).status_code, range(6)))
    assert results.count(200) == 1 and results.count(401) == 5, results
    assert client.get("/api/auth/mfa", headers=h).json()["recovery_codes_left"] == 4
    # Sign-in and step-up racing for the same code: one of them, never both.
    challenge = client.post("/api/auth/login", json={"email": email, "password": SECRET_PWD}).json()["challenge"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        verify = pool.submit(lambda: client.post("/api/auth/mfa/verify", json={"challenge": challenge, "code": codes[4]}).status_code)
        step = pool.submit(lambda: client.post("/api/auth/mfa/step-up", headers=h, json={"code": codes[4]}).status_code)
    assert sorted([verify.result(), step.result()]) == [200, 401]
    assert client.get("/api/auth/mfa", headers=h).json()["recovery_codes_left"] == 3
    # The sign-in path consumed nothing it did not win, and the spent code is refused again.
    challenge = client.post("/api/auth/login", json={"email": email, "password": SECRET_PWD}).json()["challenge"]
    assert client.post("/api/auth/mfa/verify", json={"challenge": challenge, "code": codes[4]}).status_code == 401
    # Replacement racing with a claim: once the factor is replaced, old codes are refused by the generation bind.
    assert client.post("/api/auth/mfa/step-up", headers=h, json={"code": mfa.totp_now(secret)}).status_code == 200
    new_secret, new_codes, _ = _enrol(client, sess["token"])
    assert client.post("/api/auth/mfa/step-up", headers=h, json={"code": codes[5]}).status_code == 401
    assert client.post("/api/auth/mfa/step-up", headers=h, json={"code": new_codes[0]}).status_code == 200
    # An unknown storage outcome at the API: 503, step-up untouched, nothing consumed.
    sid = _sid(sess["token"])
    db.privileged_sessions.update_one({"sid": sid}, {"$set": {"step_up_at": _iso(_now() - timedelta(minutes=11))}})

    async def _unknown(*a, **kw):
        raise mfa.RecoveryClaimUnknown("injected")
    monkeypatch.setattr(mfa, "claim_recovery", _unknown)
    r = client.post("/api/auth/mfa/step-up", headers=h, json={"code": new_codes[1]})
    assert r.status_code == 503, r.text
    assert _row(db, sess["token"])["step_up_at"] < _iso(_now() - timedelta(minutes=10))
    challenge = client.post("/api/auth/login", json={"email": email, "password": SECRET_PWD}).json()["challenge"]
    assert client.post("/api/auth/mfa/verify", json={"challenge": challenge, "code": new_codes[1]}).status_code == 503
    assert client.get("/api/auth/mfa", headers=h).json()["recovery_codes_left"] == 7
    # A step-up on a session row that ended between the verdict and the write refuses and gives the code back.
    monkeypatch.undo()
    db.privileged_sessions.update_one({"sid": sid}, {"$set": {"step_up_at": _iso(_now() - timedelta(minutes=11))}})
    real_record = ps.record_step_up

    async def _ends_first(d, u, now=None):
        db.privileged_sessions.update_one({"sid": sid}, {"$set": {"revoked_at": _iso(_now()), "revoked_reason": "race"}})
        return await real_record(d, u, now)
    monkeypatch.setattr(ps, "record_step_up", _ends_first)
    r = client.post("/api/auth/mfa/step-up", headers=h, json={"code": new_codes[1]})
    assert r.status_code == 403 and _code(r) == "no_session", r.text
    assert client.get("/api/auth/mfa", headers=h).json()["recovery_codes_left"] == 7, "the refused step-up cost no code"
    monkeypatch.undo()
    db.privileged_sessions.update_one({"sid": sid}, {"$set": {"revoked_at": None, "revoked_reason": None}})
    # Turning off with a recovery code also goes through the claim (and the step-up gate first).
    assert client.post("/api/auth/mfa/step-up", headers=h, json={"code": mfa.totp_now(new_secret)}).status_code == 200
    assert client.post("/api/auth/mfa/disable", headers=h, json={"code": new_codes[2]}).status_code == 200
    assert db.users.find_one({"id": me["id"]})["mfa_enabled"] is False


# ---------------------------------------------------------------------------
# R-465-04: the operator reset is durable, resumable and barrier-protected.

def _reset_args(email, ticket="SUP-R465"):
    return ["--email", email, "--operator", "cowork", "--reason", "r465 test", "--ticket", ticket, "--apply"]


def test_pd22_a_partial_reset_leaves_a_barrier_old_credentials_cannot_cross_and_a_rerun_finishes_it(client, isolated_app_database):
    db = isolated_app_database
    email, secret, codes, sess = _platform_account(client, db)
    me = db.users.find_one({"email": email})
    old_version = int(me.get("session_version") or 0)
    assert _portal(client, sess["token"]).status_code == 200
    out = []
    # (a) the refresh-token revocation fails after the factor write landed.
    code = _run_reset(_reset_args(email), out.append, wrap=lambda d: _Faulty(d, {("refresh_tokens", "update_many"): "raise"}))
    assert code == 6 and "INCOMPLETE" in "\n".join(out)
    row = db.users.find_one({"id": me["id"]})
    assert row["mfa_enabled"] is False and row["session_version"] == old_version + 1 and row[ps.BARRIER_FIELD]
    op = db.platform_mfa_resets.find_one({"user_id": me["id"]})
    assert op["state"] == "incomplete" and op["steps"].get("factor_cleared") and not op["steps"].get("refresh_revoked")
    assert db.audit_log.count_documents({"action": reset_script.AUDIT_ACTION}) == 0
    # The refresh rows the failed step left behind are still unrevoked (the sign-up's and the
    # sign-in's), yet the token is refused and revoked at the barrier.
    left_behind = db.refresh_tokens.count_documents({"user_id": me["id"], "revoked": False})
    assert left_behind >= 1
    assert client.get("/api/auth/me", headers=_bearer(sess["token"])).status_code == 401
    assert client.post("/api/auth/refresh", json={"refresh_token": sess["refresh_token"]}).status_code == 401
    assert db.refresh_tokens.count_documents({"user_id": me["id"], "revoked": False}) == left_behind - 1, "refused and revoked at the barrier"
    assert db.refresh_tokens.find_one({"user_id": me["id"], "revoked_reason": {"$in": ["session_version", "session_barrier"]}})
    # Codex's counterexample: password sign-in, re-enrolment, then the OLD refresh token must still be refused.
    plain = client.post("/api/auth/login", json={"email": email, "password": SECRET_PWD}).json()
    assert plain.get("token") and _code(_portal(client, plain["token"])) == "enrolment_required"
    new_secret, new_codes, confirmed = _enrol(client, plain["token"])
    again = _login_with_code(client, email, mfa.totp_now(new_secret))
    assert _portal(client, again["token"]).status_code == 200
    assert client.post("/api/auth/refresh", json={"refresh_token": sess["refresh_token"]}).status_code == 401
    # A privileged row that revocation never reached (the failed run stopped before that step) is refused
    # by the verdict at the barrier, even for a token with the current session_version and the new factor on.
    old_sid = _sid(sess["token"])
    assert db.privileged_sessions.find_one({"sid": old_sid})["revoked_at"] is None
    resurrected = create_token(me["id"], me["role"], me.get("barn_id"), session_version=old_version + 1,
                               session_claims={"sid": old_sid, "amr": ["pwd", "otp"], "auth_time": db.privileged_sessions.find_one({"sid": old_sid})["auth_time"]})
    r = _portal(client, resurrected)
    assert r.status_code == 403 and _code(r) == "revoked", r.text
    assert db.privileged_sessions.find_one({"sid": old_sid})["revoked_reason"] in ("session_version", "session_barrier")
    assert client.post("/api/auth/refresh", json={"refresh_token": plain["refresh_token"]}).status_code == 200, "a sign-in after the barrier refreshes"
    # The dry run reports the incomplete operation; the re-run finishes it without repeating the factor write.
    assert _run_reset(["--email", email, "--operator", "cowork", "--reason", "r465 test", "--ticket", "SUP-R465"], out.append) == 0
    assert "is incomplete" in "\n".join(out)
    assert _run_reset(_reset_args(email), out.append) == 0
    row = db.users.find_one({"id": me["id"]})
    assert row["session_version"] == old_version + 1, "the landed write is not repeated"
    op = db.platform_mfa_resets.find_one({"user_id": me["id"]})
    assert op["state"] == "completed" and all(op["steps"].get(step) for step in reset_script.STEPS)
    audit = list(db.audit_log.find({"action": reset_script.AUDIT_ACTION}))
    assert len(audit) == 1 and audit[0]["metadata"]["operation_id"] == op["id"]
    # The re-run's revocations are the cleanup of what existed at the barrier: every refresh token and
    # privileged row from before it is revoked; the sign-ins made after it (legitimate new sessions) stay.
    barrier = db.users.find_one({"id": me["id"]})[ps.BARRIER_FIELD]
    assert db.refresh_tokens.count_documents({"user_id": me["id"], "revoked": False, "created_at": {"$lte": barrier}}) == 0
    assert db.privileged_sessions.count_documents({"user_id": me["id"], "revoked_at": None, "auth_time": {"$lte": barrier}}) == 0
    assert _portal(client, again["token"]).status_code == 200, "the sign-in after the barrier is untouched"
    assert client.post("/api/auth/refresh", json={"refresh_token": again["refresh_token"]}).status_code == 200
    text = "\n".join(out)
    assert secret not in text and new_secret not in text and not any(c in text for c in codes + new_codes)


def test_pd22b_each_remaining_write_failure_is_recoverable_and_a_lost_acknowledgement_is_not_a_missing_write(client, isolated_app_database):
    db = isolated_app_database
    # (b) the factor write lands but its acknowledgement is lost: recognised by the operation id, not repeated.
    email, secret, codes, sess = _platform_account(client, db)
    me = db.users.find_one({"email": email})
    old_version = int(me.get("session_version") or 0)
    out = []
    assert _run_reset(_reset_args(email, "SUP-B"), out.append, wrap=lambda d: _Faulty(d, {("users", "update_one"): "after"})) == 0
    row = db.users.find_one({"id": me["id"]})
    assert row["mfa_enabled"] is False and row["session_version"] == old_version + 1
    assert "did not acknowledge" in "\n".join(out) and "DONE" in "\n".join(out)
    assert db.audit_log.count_documents({"action": reset_script.AUDIT_ACTION, "resource_id": me["id"]}) == 1
    # (c) the audit write fails: incomplete, then one row after the re-run. A re-run under another
    # operator or ticket is refused (exit 7) rather than folded into the old operation's audit row.
    email2, _, _, sess2 = _platform_account(client, db)
    me2 = db.users.find_one({"email": email2})
    assert _run_reset(_reset_args(email2, "SUP-C"), out.append, wrap=lambda d: _Faulty(d, {("audit_log", "replace_one"): "raise"})) == 6
    assert db.audit_log.count_documents({"action": reset_script.AUDIT_ACTION, "resource_id": me2["id"]}) == 0
    assert db.users.find_one({"id": me2["id"]})["mfa_enabled"] is False
    assert client.get("/api/auth/me", headers=_bearer(sess2["token"])).status_code == 401
    assert _run_reset(_reset_args(email2, "SUP-OTHER"), out.append) == 7
    assert "belongs to operator" in "\n".join(out)
    assert _run_reset(["--email", email2, "--operator", "someone-else", "--reason", "r465 test", "--ticket", "SUP-C", "--apply"], out.append) == 7
    assert _run_reset(_reset_args(email2, "SUP-C"), out.append) == 0
    assert "DONE (resumed)" in "\n".join(out)
    assert db.audit_log.count_documents({"action": reset_script.AUDIT_ACTION, "resource_id": me2["id"]}) == 1
    assert db.platform_mfa_resets.find_one({"user_id": me2["id"]})["state"] == "completed"
    # (d) the privileged-session revocation fails: the barrier already refuses the row; the re-run cleans up.
    email3, _, _, sess3 = _platform_account(client, db)
    me3 = db.users.find_one({"email": email3})
    assert _run_reset(_reset_args(email3, "SUP-D"), out.append, wrap=lambda d: _Faulty(d, {("privileged_sessions", "update_many"): "raise"})) == 6
    r = _portal(client, sess3["token"])
    assert r.status_code == 401, "session_version already refuses the access token"
    assert _run_reset(_reset_args(email3, "SUP-D"), out.append) == 0
    assert db.privileged_sessions.count_documents({"user_id": me3["id"], "revoked_at": None}) == 0
    # (e) the operation record itself cannot be written: nothing changes.
    email4, _, _, sess4 = _platform_account(client, db)
    me4 = db.users.find_one({"email": email4})
    assert _run_reset(_reset_args(email4, "SUP-E"), out.append, wrap=lambda d: _Faulty(d, {("platform_mfa_resets", "insert_one"): "raise"})) == 6
    assert db.users.find_one({"id": me4["id"]})["mfa_enabled"] is True and _portal(client, sess4["token"]).status_code == 200
    assert db.platform_mfa_resets.count_documents({"user_id": me4["id"]}) == 0
    # (f) sign-ins around the reset (sequential: before, then after): the earlier one is refused, the later one is fine.
    email5, secret5, _, sess5 = _platform_account(client, db)
    me5 = db.users.find_one({"email": email5})
    earlier = _login_with_code(client, email5, mfa.totp_now(secret5))
    assert _run_reset(_reset_args(email5, "SUP-F"), out.append, wrap=lambda d: _Faulty(d, {("refresh_tokens", "update_many"): "raise"})) == 6
    assert client.post("/api/auth/refresh", json={"refresh_token": earlier["refresh_token"]}).status_code == 401
    later = client.post("/api/auth/login", json={"email": email5, "password": SECRET_PWD}).json()
    assert later.get("token") and client.post("/api/auth/refresh", json={"refresh_token": later["refresh_token"]}).status_code == 200
    assert _run_reset(_reset_args(email5, "SUP-F"), out.append) == 0
    # (g) the account changed under the write (role removed between read and write): nothing written, exit 5.
    email6, _, _, _ = _platform_account(client, db)
    me6 = db.users.find_one({"email": email6})

    class _Demote:
        def __init__(self, d):
            self._d = d

        def __getitem__(self, name):
            coll = self._d[name]
            if name != "users":
                return coll
            outer = self

            class _Users:
                def __getattr__(self, attr):
                    real = getattr(coll, attr)
                    if attr != "update_one":
                        return real

                    async def demote_then_write(*a, **kw):
                        await coll.update_one({"id": me6["id"]}, {"$set": {"platform_role": None}})
                        return await real(*a, **kw)
                    return demote_then_write
            return _Users()

        def __getattr__(self, name):
            return self[name]
    assert _run_reset(_reset_args(email6, "SUP-G"), out.append, wrap=_Demote) == 5
    row = db.users.find_one({"id": me6["id"]})
    assert row["mfa_enabled"] is True and "mfa_secret" in row
    assert db.platform_mfa_resets.find_one({"user_id": me6["id"]})["state"] == "refused"
    # A refused operation is terminal: with the role restored and the factor meanwhile turned off,
    # a new run is refused as "not on" instead of resuming the refused one and stamping a barrier.
    db.users.update_one({"id": me6["id"]}, {"$set": {"platform_role": "super_admin", "mfa_enabled": False}})
    assert _run_reset(_reset_args(email6, "SUP-G"), out.append) == 4
    assert db.users.find_one({"id": me6["id"]}).get(ps.BARRIER_FIELD) is None
    assert db.platform_mfa_resets.count_documents({"user_id": me6["id"]}) == 1


# ---------------------------------------------------------------------------
# R-465-07: the documented launcher.

def test_pd23_the_documented_reset_command_runs_from_the_backend_directory(client, isolated_app_database):
    db = isolated_app_database
    assert not (ROOT / "scripts" / "reset_platform_mfa.py").exists(), "one script, under backend/scripts"
    env = {**os.environ, "MONGO_URL": os.environ["MONGO_URL"], "DB_NAME": os.environ["DB_NAME"]}
    helped = subprocess.run([sys.executable, "-m", "scripts.reset_platform_mfa", "--help"], cwd=BACKEND, env=env,
                            capture_output=True, text=True, timeout=120)
    assert helped.returncode == 0 and "--apply" in helped.stdout and "python -m scripts.reset_platform_mfa" in helped.stdout, helped.stderr
    runbook = (ROOT / "docs" / "admin_portal" / "PLATFORM_MFA_RECOVERY_RUNBOOK.md").read_text()
    assert "cd backend && python -m scripts.reset_platform_mfa" in runbook
    email, secret, codes, sess = _platform_account(client, db)
    dry = subprocess.run([sys.executable, "-m", "scripts.reset_platform_mfa", "--email", email, "--operator", "cowork",
                          "--reason", "launcher test", "--ticket", "SUP-7"], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=120)
    assert dry.returncode == 0 and "DRY RUN" in dry.stdout and "BEFORE" in dry.stdout, dry.stdout + dry.stderr
    assert secret not in dry.stdout and not any(c in dry.stdout for c in codes)
    assert db.users.find_one({"email": email})["mfa_enabled"] is True and _portal(client, sess["token"]).status_code == 200
    unknown = subprocess.run([sys.executable, "-m", "scripts.reset_platform_mfa", "--email", "nobody@example.com", "--operator", "x",
                              "--reason", "y", "--ticket", "z"], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=120)
    assert unknown.returncode == 2
    # Without a database named in the environment the script refuses rather than picking one.
    bare_env = {k: v for k, v in env.items() if k not in ("MONGO_URL", "DB_NAME")}
    bare_env["DOTENV_SKIP"] = "1"
    refused = subprocess.run([sys.executable, "-c",
                              "import os,sys; sys.argv=['x','--email','a@b.c','--operator','x','--reason','y','--ticket','z'];"
                              "import scripts.reset_platform_mfa as m; m.load_dotenv=None;"
                              "import dotenv; dotenv.load_dotenv=lambda *a,**k: None; sys.exit(m.main())"],
                             cwd=BACKEND, env=bare_env, capture_output=True, text=True, timeout=120)
    assert refused.returncode == 6 and "never picks a database" in refused.stdout, refused.stdout + refused.stderr


# ---------------------------------------------------------------------------
# R-465-06: the verdict reaches cross-origin browser code; sign-in responses carry the state.

def test_pd24_the_verdict_header_is_exposed_cross_origin_and_sign_in_responses_report_the_state(client, isolated_app_database):
    db = isolated_app_database
    email, secret, _, sess = _platform_account(client, db)
    me = db.users.find_one({"email": email})
    bare = _bearer(create_token(me["id"], me["role"], me.get("barn_id"), session_version=0))
    origin = {"Origin": "https://admin.equinesync.test"}
    r = client.get("/api/admin/portal/me", headers={**bare, **origin})
    assert r.status_code == 403 and _code(r) == "no_session"
    exposed = {h.strip().lower() for h in r.headers.get("access-control-expose-headers", "").split(",")}
    assert ps.HEADER.lower() in exposed, dict(r.headers)
    assert r.headers.get("access-control-allow-origin") in ("*", origin["Origin"])
    # A step-up refusal on a sensitive route carries the same exposed header.
    target = _suspend_target(client, db)
    db.privileged_sessions.update_one({"sid": _sid(sess["token"])}, {"$set": {"step_up_at": _iso(_now() - timedelta(minutes=11))}})
    r = client.post(f"/api/admin/portal/users/{target}/suspend", headers={**_bearer(sess["token"]), **origin}, json={})
    assert r.status_code == 403 and _code(r) == "step_up_required"
    assert ps.HEADER.lower() in {h.strip().lower() for h in r.headers.get("access-control-expose-headers", "").split(",")}
    # The sign-in responses report the state like /auth/me (no reload needed); a customer's carries nothing.
    again = _login_with_code(client, email, mfa.totp_now(secret))
    assert again["user"]["privileged_session"]["ok"] is True and "sid" not in again["user"]["privileged_session"]
    assert set(again["user"]["privileged_session"]) == {"ok", "code", "step_up_at", "auth_time"}
    c_email, c = _signup(client)
    assert "privileged_session" not in c["user"]
    plain = client.post("/api/auth/login", json={"email": c_email, "password": SECRET_PWD}).json()
    assert "privileged_session" not in plain["user"] and "_privileged_session" not in plain["user"]


# ---------------------------------------------------------------------------
# Factor replacement ends every other session; the version guard needs no clock.

def test_pd25_replacing_the_authenticator_ends_every_other_session_and_refresh_token(client, isolated_app_database):
    db = isolated_app_database
    email, secret, codes, first = _platform_account(client, db)
    second = _login_with_code(client, email, mfa.totp_now(secret))
    third = _login_with_code(client, email, codes[0])
    for sess in (first, second, third):
        assert _portal(client, sess["token"]).status_code == 200
    me = db.users.find_one({"email": email})
    assert db.privileged_sessions.find_one({"sid": _sid(second["token"])})["mfa_generation"] == me["mfa_enrolled_at"]
    # The second session replaces the factor (fresh from sign-in, so the step-up is satisfied).
    h = _bearer(second["token"])
    new_secret = client.post("/api/auth/mfa/enroll", headers=h).json()["secret"]
    confirmed = client.post("/api/auth/mfa/confirm", headers=h, json={"code": mfa.totp_now(new_secret)})
    assert confirmed.status_code == 200 and confirmed.json()["sign_in_again"] is False
    assert _portal(client, second["token"]).status_code == 200, "the replacing session keeps its privilege"
    for other in (first, third):
        r = _portal(client, other["token"])
        assert r.status_code == 403 and _code(r) == "revoked", r.text
        assert db.privileged_sessions.find_one({"sid": _sid(other["token"])})["revoked_reason"] == "factor_replaced"
        assert client.post("/api/auth/refresh", json={"refresh_token": other["refresh_token"]}).status_code == 401
    assert client.post("/api/auth/refresh", json={"refresh_token": second["refresh_token"]}).status_code == 200
    me = db.users.find_one({"email": email})
    assert db.privileged_sessions.find_one({"sid": _sid(second["token"])})["mfa_generation"] == me["mfa_enrolled_at"]
    row = db.audit_log.find_one({"action": "auth.mfa.enabled", "resource_id": me["id"], "metadata.replacement": True})
    assert row["metadata"]["other_sessions_ended"] == 2 and row["metadata"]["other_refresh_revoked"] >= 2, row["metadata"]
    # A new sign-in with the new factor is a fresh, fully privileged session.
    again = _login_with_code(client, email, mfa.totp_now(new_secret))
    assert _portal(client, again["token"]).status_code == 200
    # A customer replacing their factor keeps their other sessions (no platform rows exist for them).
    c_email, c = _signup(client)
    c_secret, _, _ = _enrol(client, c["token"])
    c1 = _login_with_code(client, c_email, mfa.totp_now(c_secret))
    c2 = _login_with_code(client, c_email, mfa.totp_now(c_secret))
    c_new = client.post("/api/auth/mfa/enroll", headers=_bearer(c2["token"])).json()["secret"]
    assert client.post("/api/auth/mfa/confirm", headers=_bearer(c2["token"]), json={"code": mfa.totp_now(c_new)}).status_code == 200
    assert client.get("/api/auth/me", headers=_bearer(c1["token"])).status_code == 200
    assert client.post("/api/auth/refresh", json={"refresh_token": c1["refresh_token"]}).status_code == 200


def test_pd26_the_version_guard_ends_old_sessions_and_refresh_tokens_whatever_the_clocks_say(client, isolated_app_database):
    db = isolated_app_database
    email, secret, _, sess = _platform_account(client, db)
    me = db.users.find_one({"email": email})
    old_version = int(me.get("session_version") or 0)
    sid = _sid(sess["token"])
    refresh_row = db.refresh_tokens.find_one({"session_claims.sid": sid, "revoked": False})
    assert refresh_row["session_version"] == old_version and db.privileged_sessions.find_one({"sid": sid})["session_version"] == old_version
    # Pretend the API host's clock ran a day AHEAD of the database clock: the rows carry a future time.
    future = _iso(_now() + timedelta(days=1))
    db.privileged_sessions.update_one({"sid": sid}, {"$set": {"auth_time": future, "created_at": future, "last_activity_at": future}})
    db.refresh_tokens.update_one({"id": refresh_row["id"]}, {"$set": {"created_at": future}})
    out = []
    assert _run_reset(_reset_args(email, "SUP-V"), out.append, wrap=lambda d: _Faulty(d, {("refresh_tokens", "update_many"): "raise"})) == 6
    row = db.users.find_one({"id": me["id"]})
    assert row["session_version"] == old_version + 1 and row[ps.BARRIER_FIELD] < future, "the time guard alone would miss these rows"
    assert db.refresh_tokens.find_one({"id": refresh_row["id"]})["revoked"] is False, "the cleanup never reached it"
    assert db.privileged_sessions.find_one({"sid": sid})["revoked_at"] is None
    # The refresh token: issued under the old version, refused and revoked, time notwithstanding.
    assert client.post("/api/auth/refresh", json={"refresh_token": sess["refresh_token"]}).status_code == 401
    assert db.refresh_tokens.find_one({"id": refresh_row["id"]})["revoked_reason"] == "session_version"
    # The session row (never reached by the failed revocation step): refused by the verdict once the
    # account is enrolled again, with a token carrying the current session_version.
    plain = client.post("/api/auth/login", json={"email": email, "password": SECRET_PWD}).json()
    new_secret, _, _ = _enrol(client, plain["token"])
    resurrected = create_token(me["id"], me["role"], me.get("barn_id"), session_version=old_version + 1,
                               session_claims={"sid": sid, "amr": ["pwd", "otp"], "auth_time": future})
    r = _portal(client, resurrected)
    assert r.status_code == 403 and _code(r) == "revoked", r.text
    assert db.privileged_sessions.find_one({"sid": sid})["revoked_reason"] == "session_version"
    # The re-run's cleanup is scoped by version: the future-stamped old row is ended, the new sign-in stays.
    again = _login_with_code(client, email, mfa.totp_now(new_secret))
    assert _run_reset(_reset_args(email, "SUP-V"), out.append) == 0
    assert db.privileged_sessions.count_documents({"user_id": me["id"], "revoked_at": None, "session_version": {"$lt": old_version + 1}}) == 0
    assert _portal(client, again["token"]).status_code == 200
    assert "2 open session(s)" in "\n".join(out), "the password sign-in and the code sign-in made after the reset"
    # A refresh row from before the field existed is not judged by the version guard; its rotation writes the current version.
    db.refresh_tokens.update_one({"session_claims.sid": _sid(again["token"]), "revoked": False}, {"$unset": {"session_version": ""}})
    rotated = client.post("/api/auth/refresh", json={"refresh_token": again["refresh_token"]})
    assert rotated.status_code == 200
    assert db.refresh_tokens.find_one({"session_claims.sid": _sid(again["token"]), "revoked": False})["session_version"] == old_version + 1

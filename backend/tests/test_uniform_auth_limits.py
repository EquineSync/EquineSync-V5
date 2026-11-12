"""FF-03-R007 behind IDENTITY_FEATURES=uniform_auth_limits: abuse limits read the same for a known and an unknown address,
say how long to wait, can't be reset by changing screens, can't be spent or read by another caller, and never keep what
was typed for an address with no account.

Real application, test DB. The IP limiter is off in tests (RATE_LIMIT_ENABLED), so the recovery limits are tested on
their own; the IP limiter's retry information is tested on a small app of its own. A client is chosen with
X-Forwarded-For (its last entry is the trusted one)."""
from __future__ import annotations

import hashlib
import inspect
import re

import pytest

from core import auth_abuse
from core.auth import hash_pwd

KNOWN = "uniform-known@example.com"
UNKNOWN = "uniform-nobody@example.com"
PASSWORD = "Correct-horse-1"
A, B, C, D = "198.51.100.1", "198.51.100.2", "198.51.100.3", "198.51.100.4"


@pytest.fixture
def switched_on(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", auth_abuse.FEATURE)
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("AUTH_RECOVERY_IDENTIFIER_LIMIT", "2/hour")
    monkeypatch.setenv("AUTH_RECOVERY_ADDRESS_CAP", "3/hour")
    auth_abuse.reset_for_tests()
    yield
    auth_abuse.reset_for_tests()


@pytest.fixture
def mail(monkeypatch):
    from routes import auth as auth_routes
    sent = []

    async def capture(kind):
        async def send(user, raw, ttl):
            sent.append((kind, user["email"]))
        return send
    import asyncio
    monkeypatch.setattr(auth_routes, "_send_reset_email", asyncio.run(capture("reset")))
    monkeypatch.setattr(auth_routes, "_send_verification_email", asyncio.run(capture("verify")))
    return sent


def _seed(db, verified=True):
    db.users.insert_one({"id": "uniform-user", "email": KNOWN, "full_name": "Uniform", "role": "horse_owner",
                         "password_hash": hash_pwd(PASSWORD), "email_verified": verified, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})


def _forgot(client, address, ip=A):
    return client.post("/api/auth/forgot-password", json={"email": address}, headers={"X-Forwarded-For": ip})


def _resend(client, address, ip=A):
    return client.post("/api/auth/resend-verification", json={"email": address}, headers={"X-Forwarded-For": ip})


def _assert_limited(response):
    assert response.status_code == 429, response.text
    wait = int(response.headers["Retry-After"])
    assert 1 <= wait <= 3600
    assert re.fullmatch(r"Too many recovery requests for this address\. Try again in \d+ (minutes?|seconds?)\.",
                        response.json()["detail"]), response.json()


@pytest.mark.parametrize("address", [KNOWN, UNKNOWN], ids=["known", "unknown"])
def test_recovery_is_limited_per_address_from_one_client_the_same_for_a_known_and_an_unknown_one(
        client, isolated_app_database, switched_on, mail, address):
    _seed(isolated_app_database, verified=False)
    first, second = _forgot(client, address), _resend(client, address.upper())   # another screen, another spelling
    assert (first.status_code, second.status_code) == (200, 200)
    assert first.json()["message"] == "If an account exists for that email, a reset link has been sent."
    _assert_limited(_forgot(client, address))                 # the third, from either screen
    _assert_limited(_resend(client, address))
    assert _forgot(client, "someone-else@example.com").status_code == 200   # another address keeps its own limit
    assert _forgot(client, address, ip=B).status_code == 200                 # another client isn't locked out by A
    assert mail == ([("reset", KNOWN), ("verify", KNOWN), ("reset", KNOWN)] if address == KNOWN else [])


@pytest.mark.parametrize("address", [KNOWN, UNKNOWN], ids=["known", "unknown"])
def test_past_the_address_cap_a_request_is_answered_as_usual_and_nothing_is_sent(
        client, isolated_app_database, switched_on, mail, monkeypatch, address):
    monkeypatch.setenv("AUTH_RECOVERY_IDENTIFIER_LIMIT", "10/hour")
    monkeypatch.setenv("AUTH_RECOVERY_ADDRESS_CAP", "2/hour")
    db = isolated_app_database
    _seed(db, verified=False)
    answers = [_forgot(client, address, ip=ip) for ip in (A, B, C)] + [_resend(client, address, ip=D)]
    assert [r.status_code for r in answers] == [200] * 4
    # nothing tells (outside production a sent request also carries a test token; a held one makes none)
    assert answers[2].json() == {"ok": True, "message": answers[0].json()["message"]}
    assert mail == ([("reset", KNOWN), ("reset", KNOWN)] if address == KNOWN else [])
    rows = list(db.audit_log.find({"action": "auth.password_reset.requested"}, {"_id": 0}).sort("_id", 1))
    assert [r["metadata"].get("held") for r in rows] == [None, None, True]
    held = db.audit_log.find_one({"action": "auth.verification_resend.held"}, {"_id": 0})
    assert held and held["metadata"]["held"] is True
    if address == UNKNOWN:
        assert UNKNOWN not in repr(rows) + repr(held) and held["actor_email"] is None


def test_switched_off_recovery_keeps_todays_behaviour(client, isolated_app_database, monkeypatch, mail):
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("AUTH_RECOVERY_IDENTIFIER_LIMIT", "1/hour")
    auth_abuse.reset_for_tests()
    db = isolated_app_database
    _seed(db)
    assert [_forgot(client, UNKNOWN).status_code for _ in range(3)] == [200, 200, 200]   # no per-address limit
    row = db.audit_log.find_one({"action": "auth.password_reset.requested"}, {"_id": 0})
    assert row["actor_email"] == UNKNOWN                                                  # as typed, as before


def test_every_sign_in_makes_exactly_one_password_check_and_an_unknown_address_is_never_kept(
        client, isolated_app_database, switched_on, monkeypatch):
    import core.auth
    db = isolated_app_database
    _seed(db)
    db.users.insert_one({"id": "uniform-tombstone", "email": "uniform-gone@example.com", "role": "horse_owner",
                         "password_hash": "!" + "ab" * 16, "account_status": "active"})
    checked = []
    real = core.auth.verify_pwd
    monkeypatch.setattr(core.auth, "verify_pwd", lambda p, h: (checked.append(h), real(p, h))[1])
    typed = "Secret-Typed-In-The-Email-Box@example.com"
    answers = [client.post("/api/auth/login", json={"email": who, "password": "wrong-password-1"})
               for who in (typed, KNOWN, "uniform-gone@example.com")]
    assert [(a.status_code, a.json()) for a in answers] == [(401, {"detail": "Invalid credentials"})] * 3
    stored = db.users.find_one({"id": "uniform-user"})["password_hash"]
    assert checked == [auth_abuse._dummy_hash(), stored, auth_abuse._dummy_hash()]   # one each, at the same cost
    rows = list(db.audit_log.find({"action": "auth.login.failure"}, {"_id": 0}))
    stranger = [r for r in rows if r.get("actor_email") is None]
    assert len(stranger) == 1
    assert stranger[0]["metadata"] == {"reason": "invalid_credentials", "identifier": auth_abuse.identifier_tag(typed)}
    assert typed.lower() not in repr(rows).lower()
    assert any(r.get("actor_email") == KNOWN for r in rows)  # a real account is still named by its address
    ok = client.post("/api/auth/login", json={"email": KNOWN, "password": PASSWORD})
    assert ok.status_code == 200, ok.text

    _forgot(client, typed)
    reset = db.audit_log.find_one({"action": "auth.password_reset.requested"}, {"_id": 0})
    assert reset["actor_email"] is None and typed.lower() not in repr(reset).lower()
    assert reset["metadata"]["identifier"] == auth_abuse.identifier_tag(typed)


def test_failed_sign_ins_for_an_address_with_no_account_are_counted_under_its_tag(
        client, isolated_app_database, switched_on, monkeypatch):
    monkeypatch.setenv("LOGIN_LOCKOUT_ENABLED", "true")
    monkeypatch.setenv("LOGIN_MAX_ATTEMPTS", "2")
    db = isolated_app_database
    _seed(db)
    for who in (UNKNOWN, KNOWN):
        for _ in range(3):
            last = client.post("/api/auth/login", json={"email": who, "password": "whatever-1"})
        assert last.status_code == 423, last.text
    counts = {r["email"] for r in db.login_attempts.find({}, {"_id": 0})}
    assert counts == {KNOWN, "unknown:" + auth_abuse.identifier_tag(UNKNOWN)}   # a real account keeps its address
    assert UNKNOWN not in repr(list(db.login_attempts.find({}, {"_id": 0})))
    row = db.audit_log.find_one({"action": "auth.login.locked", "actor_email": None}, {"_id": 0})
    assert row and UNKNOWN not in repr(row)
    assert row["metadata"]["identifier"] == auth_abuse.identifier_tag(UNKNOWN)


def test_in_production_the_token_and_the_mail_come_after_the_answer(client, isolated_app_database, switched_on,
                                                                     mail, monkeypatch):
    from routes import auth as auth_routes
    _seed(isolated_app_database, verified=False)
    monkeypatch.setattr(auth_routes, "is_production", lambda *a, **k: True)
    issued = []
    real = auth_routes.issue_token

    async def watched(*args, **kwargs):
        frames = {f.function for f in inspect.stack()}
        issued.append(bool(frames & {"forgot_password", "resend_verification"}))
        return await real(*args, **kwargs)
    monkeypatch.setattr(auth_routes, "issue_token", watched)
    answers = [_forgot(client, KNOWN), _resend(client, KNOWN)]
    assert [r.status_code for r in answers] == [200, 200]
    assert all("dev_token" not in r.json() for r in answers)
    assert issued == [False, False]                         # neither token was made while the request was answered
    assert mail == [("reset", KNOWN), ("verify", KNOWN)]


def test_an_unreadable_limit_setting_falls_back_rather_than_failing(client, isolated_app_database, switched_on,
                                                                   monkeypatch, mail):
    monkeypatch.setenv("AUTH_RECOVERY_IDENTIFIER_LIMIT", "five an hour")
    monkeypatch.setenv("AUTH_RECOVERY_ADDRESS_CAP", "lots")
    assert [_forgot(client, UNKNOWN).status_code for _ in range(5)] == [200] * 5
    _assert_limited(_forgot(client, UNKNOWN))               # the default, 5/hour


def test_the_recovery_window_keeps_a_bounded_number_of_keys():
    w = auth_abuse._Window(max_keys=3)
    assert w.hit("a", 1, 10, now=0) is None and w.hit("a", 1, 10, now=4) == 6     # the wait until it leaves
    assert w.hit("b", 1, 10, now=20) is None and len(w) == 1                     # a's hits left the window: gone
    for i, key in enumerate("cdefg"):
        w.hit(key, 1, 100, now=21 + i)
    assert len(w) == 3                                                           # never past the bound


def test_the_tag_is_keyed_and_the_dummy_hash_costs_what_a_real_one_does(monkeypatch):
    import core.config
    assert auth_abuse.identifier_tag(" Someone@Example.com ") == auth_abuse.identifier_tag("someone@example.com")
    tag = auth_abuse.identifier_tag("someone@example.com")
    assert len(tag) == 16 and tag != hashlib.sha256(b"someone@example.com").hexdigest()[:16]
    monkeypatch.setattr(core.config, "JWT_SECRET", "another-server-secret")
    assert auth_abuse.identifier_tag("someone@example.com") != tag          # a guess can't be checked without the key
    assert auth_abuse._dummy_hash()[:7] == hash_pwd("x")[:7]   # same scheme and cost ("$2b$12$")


def test_the_ip_limit_says_how_long_to_wait(monkeypatch):
    from fastapi import Depends, FastAPI
    from starlette.testclient import TestClient
    from core.rate_limit import build_rate_limiter

    def app():
        a = FastAPI()

        @a.post("/ping", dependencies=[Depends(build_rate_limiter("1/minute"))])
        async def ping():
            return {"ok": True}
        return TestClient(a)
    monkeypatch.setenv("IDENTITY_FEATURES", auth_abuse.FEATURE)
    on = app()
    assert on.post("/ping").status_code == 200
    limited = on.post("/ping")
    assert limited.status_code == 429 and 1 <= int(limited.headers["Retry-After"]) <= 60
    assert re.fullmatch(r"Too many requests\. Try again in \d+ (seconds?|minutes?)\.", limited.json()["detail"])

    monkeypatch.delenv("IDENTITY_FEATURES")
    off = app()
    off.post("/ping")
    before = off.post("/ping")
    assert before.status_code == 429 and "retry-after" not in before.headers   # switched off: as today


def test_a_browser_on_another_origin_may_read_the_wait(client):
    """The app and the API are on different origins; a browser hides a response header the API doesn't expose."""
    got = client.get("/api/health", headers={"Origin": "https://app.example.com"})
    exposed = {h.strip().lower() for h in got.headers.get("access-control-expose-headers", "").split(",")}
    assert "retry-after" in exposed, got.headers

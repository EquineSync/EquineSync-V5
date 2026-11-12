"""FF-03-R007 behind IDENTITY_FEATURES=uniform_auth_limits: abuse limits read the same for a known and an unknown address,
say how long to wait, can't be reset by changing screens, and never keep what was typed for an address with no account.

Real application, test DB. The IP limiter is off in tests (RATE_LIMIT_ENABLED), so the per-address recovery limit is
tested on its own; the IP limiter's retry information is tested on a small app of its own."""
from __future__ import annotations

import re

import pytest

from core import auth_abuse
from core.auth import hash_pwd

KNOWN = "uniform-known@example.com"
UNKNOWN = "uniform-nobody@example.com"
PASSWORD = "Correct-horse-1"


@pytest.fixture
def switched_on(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", auth_abuse.FEATURE)
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("AUTH_RECOVERY_IDENTIFIER_LIMIT", "2/hour")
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


def _forgot(client, address):
    return client.post("/api/auth/forgot-password", json={"email": address})


def _resend(client, address):
    return client.post("/api/auth/resend-verification", json={"email": address})


def _assert_limited(response):
    assert response.status_code == 429, response.text
    wait = int(response.headers["Retry-After"])
    assert 1 <= wait <= 3600
    assert re.fullmatch(r"Too many recovery requests for this address\. Try again in \d+ (minutes?|seconds?)\.",
                        response.json()["detail"]), response.json()


@pytest.mark.parametrize("address", [KNOWN, UNKNOWN], ids=["known", "unknown"])
def test_recovery_is_limited_per_address_the_same_for_a_known_and_an_unknown_one(client, isolated_app_database,
                                                                                 switched_on, mail, address):
    _seed(isolated_app_database, verified=False)
    first, second = _forgot(client, address), _resend(client, address.upper())   # another screen, another spelling
    assert (first.status_code, second.status_code) == (200, 200)
    assert first.json()["message"] == "If an account exists for that email, a reset link has been sent."
    _assert_limited(_forgot(client, address))                 # the third, from either screen
    _assert_limited(_resend(client, address))
    assert _forgot(client, "someone-else@example.com").status_code == 200   # another address keeps its own limit
    assert mail == ([("reset", KNOWN), ("verify", KNOWN)] if address == KNOWN else [])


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


def test_an_address_with_no_account_costs_a_password_check_and_is_never_kept_as_typed(client, isolated_app_database,
                                                                                    switched_on, monkeypatch):
    db = isolated_app_database
    _seed(db)
    spent = []
    real = auth_abuse.spend_a_password_check
    monkeypatch.setattr(auth_abuse, "spend_a_password_check", lambda password: (spent.append(1), real(password)))
    typed = "Secret-Typed-In-The-Email-Box@example.com"
    unknown = client.post("/api/auth/login", json={"email": typed, "password": "whatever-1"})
    known = client.post("/api/auth/login", json={"email": KNOWN, "password": "wrong-password-1"})
    assert (unknown.status_code, unknown.json()) == (known.status_code, known.json()) == (401, {"detail": "Invalid credentials"})
    assert spent == [1]                                        # the unknown address only; the known one checks its own hash
    rows = list(db.audit_log.find({"action": "auth.login.failure"}, {"_id": 0}))
    stranger = [r for r in rows if r.get("actor_email") != KNOWN]
    assert len(stranger) == 1 and stranger[0]["actor_email"] is None
    assert stranger[0]["metadata"] == {"reason": "invalid_credentials", "identifier": auth_abuse.identifier_tag(typed)}
    assert typed.lower() not in repr(stranger[0]).lower()
    assert any(r.get("actor_email") == KNOWN for r in rows)  # a real account is still named by its address

    _forgot(client, typed)
    reset = db.audit_log.find_one({"action": "auth.password_reset.requested"}, {"_id": 0})
    assert reset["actor_email"] is None and typed.lower() not in repr(reset).lower()
    assert reset["metadata"]["identifier"] == auth_abuse.identifier_tag(typed)


def test_a_locked_address_with_no_account_is_not_kept_as_typed(client, isolated_app_database, switched_on, monkeypatch):
    monkeypatch.setenv("LOGIN_LOCKOUT_ENABLED", "true")
    monkeypatch.setenv("LOGIN_MAX_ATTEMPTS", "2")
    db = isolated_app_database
    for _ in range(3):
        last = client.post("/api/auth/login", json={"email": UNKNOWN, "password": "whatever-1"})
    assert last.status_code == 423, last.text
    row = db.audit_log.find_one({"action": "auth.login.locked"}, {"_id": 0})
    assert row and row["actor_email"] is None and UNKNOWN not in repr(row)
    assert row["metadata"]["identifier"] == auth_abuse.identifier_tag(UNKNOWN)


def test_the_tag_is_keyed_and_the_dummy_hash_costs_what_a_real_one_does():
    assert auth_abuse.identifier_tag(" Someone@Example.com ") == auth_abuse.identifier_tag("someone@example.com")
    assert len(auth_abuse.identifier_tag("a@b.test")) == 16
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

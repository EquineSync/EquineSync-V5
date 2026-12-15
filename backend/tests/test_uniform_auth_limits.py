"""FF-03-R007 behind IDENTITY_FEATURES=uniform_auth_limits: abuse limits read the same for a known and an unknown address,
say how long to wait, can't be reset by changing screens, can't be used to lock an address out or leave it without a
link, and never keep what was typed for an address with no account.

Real application, test DB. The IP limiter is off in tests (RATE_LIMIT_ENABLED), so the recovery limits are tested on
their own; the IP limiter's retry information is tested on a small app of its own. A client is chosen with
X-Forwarded-For (its last entry is the trusted one). The recovery limits' clock is auth_abuse._now, moved by hand."""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging
import os
import re
from datetime import datetime, timedelta, timezone

import pytest

from core import auth_abuse
from core.auth import hash_pwd

KNOWN = "uniform-known@example.com"
UNKNOWN = "uniform-nobody@example.com"
PASSWORD = "Correct-horse-1"
A, B, C, D = "198.51.100.1", "198.51.100.2", "198.51.100.3", "198.51.100.4"
# Tomorrow, so every row the tests write expires in real time's future: the TTL index is real, and its monitor would
# delete a row whose expires_at is already past in the middle of a test.
T0 = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(days=1)
RESET_LIFE = timedelta(hours=1)          # PASSWORD_RESET_TTL_HOURS default
UNIFORM_RESET = {"ok": True, "link_lasts_hours": 1,
                 "message": "If an account exists for that email, we have sent a reset link. Use the most recent email "
                            "from us: a reset link lasts 1 hour."}


@pytest.fixture
def clock(monkeypatch):
    now = [T0]
    monkeypatch.setattr(auth_abuse, "_now", lambda: now[0])
    monkeypatch.setattr(auth_abuse, "_indexed", set())
    monkeypatch.setattr(auth_abuse, "_index_retry_at", {})
    monkeypatch.setattr(auth_abuse, "_index_trying", set())
    return now


@pytest.fixture
def switched_on(monkeypatch, clock):
    monkeypatch.setenv("IDENTITY_FEATURES", auth_abuse.FEATURE)
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("AUTH_RECOVERY_CLIENT_LIMIT", "2/hour")
    monkeypatch.setenv("AUTH_RECOVERY_ADDRESS_CAP", "3/hour")
    monkeypatch.delenv("PASSWORD_RESET_TTL_HOURS", raising=False)
    return clock


@pytest.fixture
def mail(monkeypatch, recovery_inbox):
    """Every recovery mail, with the limits' clock at the moment it went out."""
    from routes import auth as auth_routes
    sent = []

    deliver = auth_routes.send_email

    async def capture(**message):
        result = await deliver(**message)
        kind = {"password_reset": "reset", "verify_email": "verify"}.get(message["template"])
        if kind:
            sent.append((kind, message["to"], auth_abuse._now()))
        return result

    monkeypatch.setattr(auth_routes, "send_email", capture)
    return sent


def _seed(db, verified=True):
    db.users.insert_one({"id": "uniform-user", "email": KNOWN, "full_name": "Uniform", "role": "horse_owner",
                         "password_hash": hash_pwd(PASSWORD), "email_verified": verified, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})


def _forgot(client, address, ip=A):
    return client.post("/api/auth/forgot-password", json={"email": address}, headers={"X-Forwarded-For": ip})


def _resend(client, address, ip=A):
    return client.post("/api/auth/resend-verification", json={"email": address}, headers={"X-Forwarded-For": ip})


def _public(response):
    return response.status_code, response.json()


def _assert_limited(response):
    assert response.status_code == 429, response.text
    wait = int(response.headers["Retry-After"])
    assert 1 <= wait <= 3600
    assert re.fullmatch(r"Too many recovery requests\. Try again in \d+ (minutes?|seconds?)\.",
                        response.json()["detail"]), response.json()


def _ips():
    n = 0
    while True:
        n += 1
        yield f"203.0.113.{n % 250 + 1}" if n < 250 else f"10.{n // 65536 % 256}.{n // 256 % 256}.{n % 256}"


# ---- per client: visible, whatever the address -----------------------------------------------------------------------

def test_a_client_is_limited_across_both_screens_and_every_address_and_nobody_else_is(
        client, isolated_app_database, switched_on, mail):
    _seed(isolated_app_database, verified=False)
    first, second = _forgot(client, KNOWN), _resend(client, UNKNOWN.upper())   # another screen, another address
    assert (first.status_code, second.status_code) == (200, 200)
    on_known, on_unknown = _forgot(client, KNOWN), _resend(client, UNKNOWN)     # the third, from either screen
    _assert_limited(on_known)
    _assert_limited(on_unknown)
    # it never depends on, or names, the address
    assert on_known.json() == on_unknown.json() and on_known.headers["Retry-After"] == on_unknown.headers["Retry-After"]
    assert KNOWN not in on_known.text and UNKNOWN not in on_unknown.text
    # another client asking for the same address is not locked out by A: no address can be locked out openly
    assert _public(_forgot(client, KNOWN, ip=B)) == (200, UNIFORM_RESET)
    switched_on[0] += timedelta(hours=1, seconds=1)                             # A's window has passed
    assert _forgot(client, KNOWN).status_code == 200


def test_a_known_and_an_unknown_address_answer_the_same_below_at_and_past_the_client_limit(
        client, isolated_app_database, switched_on, mail):
    _seed(isolated_app_database)
    answers = {}
    for who, ip in ((KNOWN, A), (UNKNOWN, B)):          # each address from its own client, the same steps
        answers[who] = [_forgot(client, who, ip=ip) for _ in range(4)]   # limit 2: below, at, past, past
    for k, u in zip(answers[KNOWN], answers[UNKNOWN]):
        assert (k.status_code, k.headers.get("Retry-After")) == (u.status_code, u.headers.get("Retry-After"))
        assert _public(k) == _public(u)
    assert [r.status_code for r in answers[KNOWN]] == [200, 200, 429, 429]
    assert answers[KNOWN][2].headers["Retry-After"].isdigit()           # a whole number of seconds
    assert answers[KNOWN][2].headers["Retry-After"] == "3600"           # both hits at T0: the whole window


def test_with_the_switch_on_the_recovery_routes_meet_one_limit_not_two(monkeypatch):
    """auth_abuse's per-client limit replaces the per-IP-and-path one on these two routes, so a person never meets two
    limits with different numbers and words; switched off, today's limiter applies."""
    import asyncio as aio
    from routes import auth as auth_routes
    called = []

    async def ip_limiter(request):
        called.append(("ip", request))

    async def client_limit(db, client):
        called.append(("client", db))
    monkeypatch.setattr(auth_abuse, "check_client", client_limit)
    monkeypatch.setattr(auth_routes, "client_ip", lambda request: "198.51.100.9")
    limiter = auth_routes._recovery_rate_limiter(ip_limiter, "the db")
    with pytest.raises(TypeError):
        auth_routes._recovery_rate_limiter(lambda request: None, "the db")     # a sync limiter is a wiring mistake
    monkeypatch.setenv("IDENTITY_FEATURES", auth_abuse.FEATURE)
    aio.run(limiter("request"))
    assert called == [("client", "the db")]                                    # the client's limit, not the IP's
    called.clear()
    monkeypatch.delenv("IDENTITY_FEATURES")
    aio.run(limiter("request"))
    assert called == [("ip", "request")]
    src = inspect.getsource(auth_routes)
    for path in ("/auth/forgot-password", "/auth/resend-verification"):
        assert f'@router.post("{path}", dependencies=[Depends(recovery_rate_limiter)])' in src


# ---- per address: silent, and never without a link -------------------------------------------------------------------

@pytest.mark.parametrize("address", [KNOWN, UNKNOWN], ids=["known", "unknown"])
def test_past_the_address_cap_a_request_is_answered_as_usual_and_nothing_is_sent(
        client, isolated_app_database, switched_on, mail, monkeypatch, address):
    monkeypatch.setenv("AUTH_RECOVERY_ADDRESS_CAP", "2/hour")
    db = isolated_app_database
    _seed(db, verified=False)
    answers = [_forgot(client, address, ip=ip) for ip in (A, B, C)] + [_resend(client, address, ip=ip) for ip in (D, A)]
    assert [_public(r) for r in answers[:3]] == [(200, UNIFORM_RESET)] * 3     # the same words, sent or held
    assert answers[2].json() == UNIFORM_RESET                                  # held: no token made
    # past the cap, but no verification link has gone to this address yet, so one goes now; the next is held
    uniform_verify = {"ok": True, "link_lasts_hours": 48, "message": auth_abuse.sent_message("verify", 48)}
    assert [_public(r) for r in answers[3:]] == [(200, uniform_verify)] * 2
    assert [m[:2] for m in mail] == ([("reset", KNOWN), ("reset", KNOWN), ("verify", KNOWN)] if address == KNOWN else [])
    rows = list(db.audit_log.find({"action": "auth.password_reset.requested"}, {"_id": 0}).sort("_id", 1))
    held = db.audit_log.find_one({"action": "auth.verification_resend.held"}, {"_id": 0})
    if address == KNOWN:
        assert [r["metadata"] for r in rows] == [
            {"email_queued": True}, {"email_queued": True}, {"email_dispatched": False, "held": True},
        ]
        assert held and held["metadata"]["held"] is True
    else:   # nothing would be mailed, so nothing is counted against the address and nothing is held
        assert [r["metadata"].get("held") for r in rows] == [None, None, None] and held is None
        assert UNKNOWN not in repr(rows)


def test_known_and_unknown_addresses_read_the_same_whether_sent_held_or_sent_past_the_cap(
        client, isolated_app_database, switched_on, mail):
    _seed(isolated_app_database)
    ip = _ips()
    for _ in range(4):                     # sent, sent, held, held
        known, unknown = _forgot(client, KNOWN, ip=next(ip)), _forgot(client, UNKNOWN, ip=next(ip))
        assert _public(known) == _public(unknown) == (200, UNIFORM_RESET)
    switched_on[0] += RESET_LIFE / 2       # past the cap, but the last link is half-way through its life: sent
    known, unknown = _forgot(client, KNOWN, ip=next(ip)), _forgot(client, UNKNOWN, ip=next(ip))
    assert _public(known) == _public(unknown) == (200, UNIFORM_RESET)
    assert [m[0] for m in mail] == ["reset"] * 4 and {m[1] for m in mail} == {KNOWN}


def test_under_a_burst_the_cap_holds_and_a_held_request_leaves_the_earlier_link_valid(
        client, isolated_app_database, switched_on, mail, recovery_inbox):
    _seed(isolated_app_database)
    ip = _ips()
    first = _forgot(client, KNOWN, ip=next(ip))
    first_link = recovery_inbox(KNOWN, "/reset-password")
    answers = [first] + [_forgot(client, KNOWN, ip=next(ip)) for _ in range(39)]          # one instant, forty callers
    assert len(mail) == 3                                  # the cap, then nothing
    assert all(_public(r) == (200, UNIFORM_RESET) for r in answers)
    # the held requests issued nothing, so the first link still works
    done = client.post("/api/auth/reset-password", json={"token": first_link, "new_password": "Another-horse-2"})
    assert done.status_code == 200, done.text
    # half-way through that link's life, the next burst sends exactly one more, then holds again
    switched_on[0] += RESET_LIFE / 2
    again = [_forgot(client, KNOWN, ip=next(ip)) for _ in range(40)]
    assert len(mail) == 4 and all(_public(r) == (200, UNIFORM_RESET) for r in again)


def test_a_concurrent_burst_sends_one_past_the_cap_not_one_each(isolated_app_database, switched_on):
    """The send decision is one atomic update, so callers racing past the cap can't all win the half-life rule."""
    from motor.motor_asyncio import AsyncIOMotorClient

    async def burst(n):
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = motor[isolated_app_database.name]
        try:
            return await asyncio.gather(*[auth_abuse.address_allows(db, KNOWN, "reset", 1, mails=True)
                                          for _ in range(n)])
        finally:
            motor.close()
    assert sum(a.send for a in asyncio.run(burst(30))) == 3                     # the cap
    switched_on[0] += RESET_LIFE / 2
    assert sum(a.send for a in asyncio.run(burst(30))) == 1                     # exactly one past it


def test_under_a_steady_flood_the_address_always_holds_a_link_with_half_its_life_left(
        client, isolated_app_database, switched_on, mail, monkeypatch):
    monkeypatch.setenv("AUTH_RECOVERY_CLIENT_LIMIT", "1000/hour")
    _seed(isolated_app_database)
    ip = _ips()
    for _ in range(180):                                        # one request a minute for three hours, each answered
        now = auth_abuse._now()
        assert _public(_forgot(client, KNOWN, ip=next(ip))) == (200, UNIFORM_RESET)
        last = mail[-1][2]
        assert now - last <= RESET_LIFE / 2, (now, last)        # the newest link has at least half its life left
        switched_on[0] += timedelta(minutes=1)
    assert len(mail) <= 3 + 2 * 3 + 3                           # bounded: the cap, plus one per half-life


def test_reset_and_verification_keep_their_own_last_link(client, isolated_app_database, switched_on, mail, monkeypatch):
    """A flood on one screen fills the shared cap; the other screen's link still goes out."""
    monkeypatch.setenv("AUTH_RECOVERY_CLIENT_LIMIT", "1000/hour")
    _seed(isolated_app_database, verified=False)
    ip = _ips()
    for _ in range(10):
        _resend(client, KNOWN, ip=next(ip))
    assert [m[0] for m in mail] == ["verify"] * 3
    assert _forgot(client, KNOWN, ip=next(ip)).status_code == 200    # no reset link yet: it goes, past the cap
    assert [m[0] for m in mail] == ["verify"] * 3 + ["reset"]


def test_if_the_limit_store_fails_the_mail_goes_and_it_is_logged(
        client, isolated_app_database, switched_on, mail, monkeypatch, caplog):
    _seed(isolated_app_database)

    async def broken(*args, **kwargs):
        raise RuntimeError("store unavailable")
    monkeypatch.setattr(auth_abuse, "_spend_client", broken)
    monkeypatch.setattr(auth_abuse, "_spend_address", broken)
    with caplog.at_level(logging.WARNING, logger="core.auth_abuse"):
        answers = [_forgot(client, KNOWN) for _ in range(5)]
    assert [_public(r) for r in answers] == [(200, UNIFORM_RESET)] * 5
    assert len(mail) == 5
    assert "recovery client limit unavailable" in caplog.text and "recovery address cap unavailable" in caplog.text


@pytest.mark.parametrize("client_limit, cap", [("0/hour", "0/hour"), ("five an hour", "lots")], ids=["zero", "unreadable"])
def test_a_limit_of_nothing_or_an_unreadable_one_falls_back_with_a_warning(
        client, isolated_app_database, switched_on, mail, monkeypatch, caplog, client_limit, cap):
    monkeypatch.setenv("AUTH_RECOVERY_CLIENT_LIMIT", client_limit)
    monkeypatch.setenv("AUTH_RECOVERY_ADDRESS_CAP", cap)
    _seed(isolated_app_database)
    with caplog.at_level(logging.WARNING, logger="core.auth_abuse"):
        answers = [_forgot(client, KNOWN) for _ in range(5)]
    assert [r.status_code for r in answers] == [200] * 5         # never a 500
    assert len(mail) == 5                                        # a cap of nothing would have held every one
    assert auth_abuse._parsed(client_limit, auth_abuse.DEFAULT_CLIENT_LIMIT)[0] == 300
    assert auth_abuse._parsed(cap, auth_abuse.DEFAULT_ADDRESS_CAP)[0] == 20
    # the default for this environment (tests run outside production): the generous one
    assert auth_abuse._fallback("AUTH_RECOVERY_CLIENT_LIMIT", auth_abuse.DEFAULT_CLIENT_LIMIT,
                                auth_abuse.DEV_CLIENT_LIMIT) == auth_abuse.DEV_CLIENT_LIMIT
    assert f"unreadable limit {client_limit!r}" in caplog.text and f"unreadable limit {cap!r}" in caplog.text


def test_the_limits_keep_only_keyed_tags_and_expire_on_their_own(client, isolated_app_database, switched_on, mail):
    db = isolated_app_database
    db.drop_collection(auth_abuse.COLLECTION)                 # no index left over from an earlier test
    typed = "Secret-Typed-In-The-Email-Box@example.com"
    _forgot(client, typed)
    rows = list(db[auth_abuse.COLLECTION].find({}))
    assert sorted(r["_id"] for r in rows) == sorted([f"client:{auth_abuse.identifier_tag(A)}",
                                                     f"client:{auth_abuse.identifier_tag(A)}:burst",
                                                     f"address:{auth_abuse.identifier_tag(typed)}"])
    assert typed.lower() not in repr(rows).lower() and A not in repr(rows)
    window = {f"client:{auth_abuse.identifier_tag(A)}:burst": timedelta(minutes=1)}
    assert all(r["expires_at"].replace(tzinfo=timezone.utc) == T0 + window.get(r["_id"], timedelta(hours=1)) for r in rows)
    ttl = db[auth_abuse.COLLECTION].index_information()      # made on first use
    assert any(i["key"] == [("expires_at", 1)] and i.get("expireAfterSeconds") == 0 for i in ttl.values()), ttl


def test_the_client_limit_is_decided_before_the_address_is_looked_up(client, isolated_app_database, switched_on, mail,
                                                                     monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorCollection
    _seed(isolated_app_database)
    _forgot(client, KNOWN), _forgot(client, KNOWN)                       # client A spends its limit of 2
    read = []
    real = AsyncIOMotorCollection.find_one

    def watched(self, *args, **kwargs):
        read.append(self.name)
        return real(self, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "find_one", watched)
    assert _forgot(client, KNOWN, ip=B).status_code == 200 and "users" in read   # the watch does see a lookup
    read.clear()
    _assert_limited(_forgot(client, KNOWN))
    _assert_limited(_resend(client, UNKNOWN))
    assert "users" not in read, read                                     # refused before anyone was looked for


def test_switched_on_but_with_rate_limits_off_nothing_is_limited_or_stored(
        client, isolated_app_database, switched_on, mail, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "false")
    _seed(isolated_app_database)
    answers = [_forgot(client, KNOWN, ip=A) for _ in range(6)]
    assert [_public(r) for r in answers] == [(200, UNIFORM_RESET)] * 6
    assert len(mail) == 6
    assert isolated_app_database[auth_abuse.COLLECTION].count_documents({}) == 0


def test_past_the_cap_a_verification_link_goes_again_half_way_through_its_48_hours(
        client, isolated_app_database, switched_on, mail, monkeypatch):
    monkeypatch.setenv("AUTH_RECOVERY_CLIENT_LIMIT", "1000/hour")
    monkeypatch.setenv("AUTH_RECOVERY_ADDRESS_CAP", "1/day")
    _seed(isolated_app_database, verified=False)
    ip = _ips()
    _resend(client, KNOWN, ip=next(ip))                                 # sent: the cap is spent for a day
    switched_on[0] += timedelta(hours=24) - timedelta(minutes=1)
    _resend(client, KNOWN, ip=next(ip))                                 # still within half of 48 hours: held
    assert [m[0] for m in mail] == ["verify"]
    switched_on[0] += timedelta(minutes=1)
    _resend(client, KNOWN, ip=next(ip))                                 # 24 hours: past the cap, it goes
    assert [m[0] for m in mail] == ["verify", "verify"]


def test_requests_that_mail_nobody_never_fill_the_cap(client, isolated_app_database, switched_on, mail, monkeypatch):
    """Asking for an address with no account, or a verification for a verified one, mails nobody, so it counts for
    nothing: it can't hold the link a real request needs (an account made later, a reset after resends)."""
    monkeypatch.setenv("AUTH_RECOVERY_CLIENT_LIMIT", "1000/hour")
    _seed(isolated_app_database, verified=True)
    ip = _ips()
    for _ in range(10):
        _resend(client, KNOWN, ip=next(ip))            # verified: nothing to send
        _forgot(client, "not-yet@example.com", ip=next(ip))
    assert mail == []
    for _ in range(3):
        assert _forgot(client, KNOWN, ip=next(ip)).status_code == 200   # the whole cap is still there
    isolated_app_database.users.insert_one({"id": "later", "email": "not-yet@example.com", "full_name": "Later",
                                            "role": "horse_owner", "password_hash": hash_pwd(PASSWORD),
                                            "email_verified": True, "account_status": "active"})
    assert _forgot(client, "not-yet@example.com", ip=next(ip)).status_code == 200   # its first link goes
    assert [m[1] for m in mail] == [KNOWN] * 3 + ["not-yet@example.com"]
    db = isolated_app_database
    assert db.audit_log.count_documents({"action": "auth.verification_resend.held"}) == 0   # nothing would have gone
    assert db.audit_log.count_documents({"metadata.held": True}) == 0


def test_an_ipv6_client_is_counted_by_its_64(client, isolated_app_database, switched_on, mail):
    _seed(isolated_app_database)
    one, two, other = "2001:db8:1:2::10", "2001:db8:1:2:ffff::1", "2001:db8:1:3::10"
    assert [_forgot(client, KNOWN, ip=ip).status_code for ip in (one, two)] == [200, 200]
    _assert_limited(_forgot(client, KNOWN, ip="2001:db8:1:2::abcd"))       # same /64: the same client
    assert _forgot(client, KNOWN, ip=other).status_code == 200              # another /64


def test_a_spaced_address_is_locked_with_the_bare_one_known_or_not(client, isolated_app_database, switched_on,
                                                                    monkeypatch):
    """Login, its lockout and its tag read one normal form: failures typed as " a@b " lock "a@b" the same way whether it
    has an account, so when the lockout lands says nothing about which."""
    monkeypatch.setenv("LOGIN_LOCKOUT_ENABLED", "true")
    monkeypatch.setenv("LOGIN_MAX_ATTEMPTS", "2")
    _seed(isolated_app_database)
    after = {}
    for who in (KNOWN, UNKNOWN):
        for _ in range(3):
            client.post("/api/auth/login", json={"email": f"  {who.upper()}\t", "password": "whatever-1"})
        after[who] = client.post("/api/auth/login", json={"email": who, "password": "whatever-1"})
    assert after[KNOWN].status_code == after[UNKNOWN].status_code == 423, {k: v.text for k, v in after.items()}
    assert after[KNOWN].json() == after[UNKNOWN].json()


def test_switched_off_recovery_keeps_todays_behaviour(client, isolated_app_database, monkeypatch, mail):
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("AUTH_RECOVERY_CLIENT_LIMIT", "1/hour")
    monkeypatch.setenv("AUTH_RECOVERY_ADDRESS_CAP", "1/hour")
    db = isolated_app_database
    db.drop_collection(auth_abuse.COLLECTION)
    _seed(db)
    answers = [_forgot(client, KNOWN) for _ in range(3)]
    assert [_public(r) for r in answers] == [(200, {"ok": True, "message": "If an account exists for that email, a reset "
                                                                          "link has been sent."})] * 3
    assert len(mail) == 3                                                                 # no limit, no cap
    assert auth_abuse.COLLECTION not in db.list_collection_names()                         # not even made
    _forgot(client, UNKNOWN)
    row = db.audit_log.find_one({"action": "auth.password_reset.requested", "actor_email": UNKNOWN}, {"_id": 0})
    assert row is not None                                                                # as typed, as before


def test_inline_reset_audits_undelivered_email(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    monkeypatch.setenv("APP_BASE_URL", "https://inbox.example.test")
    monkeypatch.setenv("RESEND_API_KEY", "")
    _seed(isolated_app_database)
    known = _forgot(client, KNOWN)
    assert _public(known) == _public(_forgot(client, UNKNOWN))
    assert known.status_code == 200
    row = isolated_app_database.audit_log.find_one({"action": "auth.password_reset.requested", "actor_email": KNOWN})
    assert row["metadata"] == {"email_dispatched": False}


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
    row = isolated_app_database.audit_log.find_one({"action": "auth.password_reset.requested"})
    assert row["metadata"] == {"email_queued": True}
    assert issued == [False, False]                         # neither token was made while the request was answered
    assert [m[:2] for m in mail] == [("reset", KNOWN), ("verify", KNOWN)]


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


def test_a_mail_the_provider_refuses_is_given_back(client, isolated_app_database, switched_on, mail, monkeypatch):
    """A refused send (an outage, or a burst the provider throttles) never counts as a link the address holds: the next
    request sends, past the cap and inside the half-life, until the provider takes one."""
    from routes import auth as auth_routes
    monkeypatch.setenv("AUTH_RECOVERY_CLIENT_LIMIT", "1000/hour")
    monkeypatch.setenv("AUTH_RECOVERY_ADDRESS_CAP", "1/hour")
    _seed(isolated_app_database)
    refusing = [True]

    async def provider(user, raw, ttl, **_):
        mail.append(("reset", user["email"], auth_abuse._now()))
        return False if refusing[0] else None
    monkeypatch.setattr(auth_routes, "_send_reset_email", provider)
    ip = _ips()
    for _ in range(3):
        _forgot(client, KNOWN, ip=next(ip))
    assert len(mail) == 3                                   # each refusal gave its claim back, so each went again
    refusing[0] = False
    _forgot(client, KNOWN, ip=next(ip))
    _forgot(client, KNOWN, ip=next(ip))
    assert len(mail) == 4                                   # taken: now the cap and the half-life hold
    row = isolated_app_database[auth_abuse.COLLECTION].find_one({"_id": f"address:{auth_abuse.identifier_tag(KNOWN)}"})
    assert len(row["hits"]) == 1 and row["last_sent"]["reset"] == row["hits"][0]


def test_a_burst_from_one_client_is_limited_within_the_minute(client, isolated_app_database, switched_on, mail,
                                                             monkeypatch):
    monkeypatch.setenv("AUTH_RECOVERY_CLIENT_LIMIT", "1000/hour")
    monkeypatch.setenv("AUTH_RECOVERY_CLIENT_BURST", "2/minute")
    _seed(isolated_app_database)
    assert [_forgot(client, UNKNOWN).status_code for _ in range(2)] == [200, 200]
    limited = _forgot(client, KNOWN)
    _assert_limited(limited)
    assert int(limited.headers["Retry-After"]) == 60
    switched_on[0] += timedelta(minutes=1, seconds=1)
    assert _forgot(client, KNOWN).status_code == 200


def test_an_ipv4_client_seen_through_ipv6_is_still_that_client():
    mapped, plain, other = "::ffff:198.51.100.7", "198.51.100.7", "::ffff:198.51.100.8"
    assert auth_abuse._client_key(mapped) == auth_abuse._client_key(plain)
    assert auth_abuse._client_key(mapped) != auth_abuse._client_key(other)          # not one bucket for all of them
    assert auth_abuse._client_key("2001:db8::1") == auth_abuse._client_key("2001:db8::ffff")
    assert auth_abuse._client_key("not an address") == f"client:{auth_abuse.identifier_tag('not an address')}"


def test_a_damaged_hash_costs_the_same_check_as_no_account(client, isolated_app_database, switched_on, monkeypatch):
    import core.auth
    db = isolated_app_database
    db.users.insert_one({"id": "uniform-damaged", "email": "uniform-damaged@example.com", "role": "horse_owner",
                         "password_hash": "$2b$12$short", "account_status": "active"})
    checked = []
    real = core.auth.verify_pwd
    monkeypatch.setattr(core.auth, "verify_pwd", lambda p, h: (checked.append(h), real(p, h))[1])
    got = client.post("/api/auth/login", json={"email": "uniform-damaged@example.com", "password": "whatever-1"})
    assert got.status_code == 401 and checked == [auth_abuse._dummy_hash()]


def test_a_link_lifetime_under_an_hour_is_an_hour_everywhere(client, isolated_app_database, switched_on, mail,
                                                            monkeypatch, recovery_inbox):
    monkeypatch.setenv("PASSWORD_RESET_TTL_HOURS", "0")
    _seed(isolated_app_database)
    got = _forgot(client, KNOWN)
    assert _public(got) == (200, UNIFORM_RESET)                          # "lasts 1 hour", not 0
    done = client.post("/api/auth/reset-password", json={"token": recovery_inbox(KNOWN, "/reset-password"), "new_password": "Another-horse-2"})
    assert done.status_code == 200, done.text                            # and the link really lasts


def _motor_run(db_name, steps):
    from motor.motor_asyncio import AsyncIOMotorClient

    async def go():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await steps(motor[db_name])
        finally:
            motor.close()
    return asyncio.run(go())


@pytest.mark.parametrize("order", ["newest_first", "oldest_first"])
def test_overlapping_refused_sends_give_back_in_either_order(isolated_app_database, switched_on, monkeypatch, order):
    monkeypatch.setenv("AUTH_RECOVERY_ADDRESS_CAP", "10/hour")
    key = f"address:{auth_abuse.identifier_tag(KNOWN)}"

    async def steps(db):
        kept = await auth_abuse.address_allows(db, KNOWN, "reset", 1, mails=True)        # this one was delivered
        switched_on[0] += timedelta(seconds=1)
        b = await auth_abuse.address_allows(db, KNOWN, "reset", 1, mails=True)
        switched_on[0] += timedelta(seconds=1)
        c = await auth_abuse.address_allows(db, KNOWN, "reset", 1, mails=True)
        for refused in ([c, b] if order == "newest_first" else [b, c]):
            await auth_abuse.release(db, KNOWN, "reset", refused.claim)
        return kept, await db[auth_abuse.COLLECTION].find_one({"_id": key})
    kept, row = _motor_run(isolated_app_database.name, steps)
    stamp = lambda d: d.replace(tzinfo=timezone.utc)
    assert [stamp(h) for h in row["hits"]] == [kept.claim]               # only the delivered one counts
    assert stamp(row["last_sent"]["reset"]) == kept.claim                # and it is the last link, not a refused one


def test_two_sends_in_one_millisecond_each_give_back_their_own(isolated_app_database, switched_on, monkeypatch):
    monkeypatch.setenv("AUTH_RECOVERY_ADDRESS_CAP", "10/hour")

    async def steps(db):
        first = await auth_abuse.address_allows(db, KNOWN, "reset", 1, mails=True)
        second = await auth_abuse.address_allows(db, KNOWN, "reset", 1, mails=True)   # the clock stands still
        assert first.claim == second.claim
        await auth_abuse.release(db, KNOWN, "reset", second.claim)
        return await db[auth_abuse.COLLECTION].find_one({"_id": f"address:{auth_abuse.identifier_tag(KNOWN)}"})
    row = _motor_run(isolated_app_database.name, steps)
    assert len(row["hits"]) == 1 and len(row["claims"]["reset"]) == 1 and row["last_sent"]["reset"] is not None


def test_a_refused_link_rule_send_leaves_the_rule_where_it_was(client, isolated_app_database, switched_on, mail,
                                                               monkeypatch):
    """Past the cap, the half-life send is refused: the last link is still the one delivered half a life ago, so the
    next request sends again rather than wait for one that never arrived."""
    from routes import auth as auth_routes
    monkeypatch.setenv("AUTH_RECOVERY_CLIENT_LIMIT", "1000/hour")
    monkeypatch.setenv("AUTH_RECOVERY_ADDRESS_CAP", "1/hour")
    _seed(isolated_app_database)
    ip = _ips()
    assert _forgot(client, KNOWN, ip=next(ip)).status_code == 200          # delivered at T0; the cap is spent
    switched_on[0] += RESET_LIFE / 2
    refusing = [True]

    async def provider(user, raw, ttl, **_):
        mail.append(("reset", user["email"], auth_abuse._now()))
        return False if refusing[0] else None
    monkeypatch.setattr(auth_routes, "_send_reset_email", provider)
    _forgot(client, KNOWN, ip=next(ip))                                         # the link-rule send, refused
    row = isolated_app_database[auth_abuse.COLLECTION].find_one({"_id": f"address:{auth_abuse.identifier_tag(KNOWN)}"})
    assert row["last_sent"]["reset"].replace(tzinfo=timezone.utc) == T0         # the last link is the delivered one again
    refusing[0] = False
    assert _forgot(client, KNOWN, ip=next(ip)).status_code == 200          # so the next one still goes
    assert len(mail) == 3


def test_a_spent_hour_says_how_long_the_hour_is(client, isolated_app_database, switched_on, mail, monkeypatch):
    monkeypatch.setenv("AUTH_RECOVERY_CLIENT_BURST", "2/minute")
    _seed(isolated_app_database)
    _forgot(client, UNKNOWN), _forgot(client, UNKNOWN)                         # the hour (2) and the minute (2) both spent
    limited = _forgot(client, KNOWN)                                            # the minute refuses it first...
    _assert_limited(limited)
    assert int(limited.headers["Retry-After"]) == 3600                          # ...but names the hour's longer wait


def test_a_burst_the_minute_refuses_does_not_spend_the_hour(client, isolated_app_database, switched_on, mail,
                                                            monkeypatch, recovery_inbox):
    """A script firing at one client: the minute refuses most of it, and none of that counts against the hour, so the
    others behind the same client (a barn office, a carrier NAT) keep their hour."""
    monkeypatch.setenv("AUTH_RECOVERY_CLIENT_LIMIT", "3/hour")
    monkeypatch.setenv("AUTH_RECOVERY_CLIENT_BURST", "1/minute")
    _seed(isolated_app_database)
    assert _forgot(client, UNKNOWN).status_code == 200                         # hour 1
    for _ in range(5):
        _assert_limited(_forgot(client, UNKNOWN))                               # refused by the minute: not counted
    for _ in range(2):
        switched_on[0] += timedelta(minutes=1, seconds=1)
        assert _forgot(client, UNKNOWN).status_code == 200                     # hours 2 and 3
    switched_on[0] += timedelta(minutes=1, seconds=1)
    _assert_limited(_forgot(client, UNKNOWN))                                   # the hour, now really spent
    burst = isolated_app_database[auth_abuse.COLLECTION].find_one({"_id": auth_abuse._client_key(A) + ":burst"})
    assert len([h for h in burst["hits"] if h.replace(tzinfo=timezone.utc) > switched_on[0] - timedelta(minutes=1)]) == 0


@pytest.mark.parametrize("route,kind", [(_forgot, "reset"), (_resend, "verify")])
@pytest.mark.parametrize("blocked", ["missing_provider", "unpaired_frontend"])
def test_undelivered_recovery_releases_claim(client, isolated_app_database, switched_on, monkeypatch,
                                            route, kind, blocked):
    import resend

    _seed(isolated_app_database, verified=False)
    monkeypatch.setenv("AUTH_RECOVERY_ADDRESS_CAP", "1/hour")
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.setenv("APP_BASE_URL", "https://www.equine-sync.com")
    monkeypatch.setenv("RENDER_SERVICE_ID", "srv-d8uc4eraml3c73dd2mng" if blocked == "missing_provider"
                       else "srv-dac5ttp5efls73flnsgg")
    monkeypatch.setenv("RESEND_API_KEY", "" if blocked == "missing_provider" else "synthetic-test-key")
    monkeypatch.setattr(resend, "api_key", "")
    sent = []

    def transport(message):
        sent.append(message["subject"])
        return {"id": "synthetic-delivery"}

    monkeypatch.setattr(resend.Emails, "send", transport)
    answer = route(client, KNOWN, ip=A)
    assert _public(answer) == _public(route(client, UNKNOWN, ip=B))
    assert answer.status_code == 200
    assert sent == []
    address = {"_id": f"address:{auth_abuse.identifier_tag(KNOWN)}"}
    row = isolated_app_database[auth_abuse.COLLECTION].find_one(address)
    assert row["hits"] == [] and row["claims"][kind] == [] and row["last_sent"][kind] is None
    monkeypatch.setenv("RESEND_API_KEY", "synthetic-test-key")
    monkeypatch.setenv("RENDER_SERVICE_ID", "srv-d8uc4eraml3c73dd2mng")
    assert _public(route(client, KNOWN, ip=C)) == _public(answer)
    assert len(sent) == 1


@pytest.mark.parametrize("status, given_back", [("error", True), ("sandbox", True), ("dev_logged", True), ("unknown", False), ("sent", False)])
def test_only_a_definite_refusal_is_given_back(client, isolated_app_database, switched_on, monkeypatch, status,
                                               given_back):
    """The mailer, asked to preserve ambiguity, says "unknown" for a timeout or a 5xx that may follow acceptance: that
    counts as sent, so a degraded provider can't be used to mail an address past its cap."""
    from routes import auth as auth_routes
    monkeypatch.setenv("AUTH_RECOVERY_CLIENT_LIMIT", "1000/hour")
    monkeypatch.setenv("AUTH_RECOVERY_ADDRESS_CAP", "1/hour")
    _seed(isolated_app_database)
    monkeypatch.setenv("APP_BASE_URL", "https://inbox.example.test")
    calls = []

    async def mailer(**kwargs):
        calls.append(kwargs.get("preserve_ambiguity"))
        return {"status": status}
    monkeypatch.setattr(auth_routes, "send_email", mailer)
    ip = _ips()
    _forgot(client, KNOWN, ip=next(ip))
    second = _forgot(client, KNOWN, ip=next(ip))
    assert calls[0] is True                                                     # asked to keep "unknown" apart
    assert second.status_code == 200 and (len(calls) == 2) is given_back                   # given back: the next one goes


def test_a_refusal_already_decided_stands_if_the_store_then_fails(client, isolated_app_database, switched_on, mail,
                                                                   monkeypatch):
    monkeypatch.setenv("AUTH_RECOVERY_CLIENT_BURST", "1/minute")
    _seed(isolated_app_database)
    assert _forgot(client, UNKNOWN).status_code == 200

    async def broken(*args, **kwargs):
        raise RuntimeError("store unavailable")
    monkeypatch.setattr(auth_abuse, "_peek_wait", broken)                      # the hour's wait can't be read
    _assert_limited(_forgot(client, UNKNOWN))                                   # the minute's refusal stands


def test_after_a_limit_is_lowered_the_wait_is_until_one_more_fits():
    now = T0
    hits = [now - timedelta(minutes=m) for m in (50, 40, 30, 20)]       # four held, the limit now two
    assert auth_abuse._wait_for(sorted(hits), 2, 3600, now) == 30 * 60   # the third oldest (30 min old) must leave
    assert auth_abuse._wait_for(sorted(hits), 4, 3600, now) == 10 * 60   # unchanged limit: the oldest


def test_a_minute_hit_that_cannot_be_given_back_leaves_the_refusal_standing(client, isolated_app_database, switched_on,
                                                                          mail, monkeypatch):
    monkeypatch.setenv("AUTH_RECOVERY_CLIENT_LIMIT", "1/hour")
    _seed(isolated_app_database)
    assert _forgot(client, UNKNOWN).status_code == 200
    real = auth_abuse._without_one

    def broken(*args, **kwargs):
        raise RuntimeError("store unavailable")
    monkeypatch.setattr(auth_abuse, "_without_one", broken)
    _assert_limited(_forgot(client, UNKNOWN))                                   # refused by the hour, stands
    monkeypatch.setattr(auth_abuse, "_without_one", real)


def test_a_request_that_would_mail_nobody_is_never_audited_as_held(client, isolated_app_database, switched_on, mail,
                                                                   monkeypatch):
    """The cap filled by real mail, then the account goes: a reset for the address now mails nobody, so it is answered as
    usual and isn't recorded as held (held means a mail that would have gone was kept back)."""
    monkeypatch.setenv("AUTH_RECOVERY_CLIENT_LIMIT", "1000/hour")
    db = isolated_app_database
    _seed(db)
    ip = _ips()
    for _ in range(3):
        _forgot(client, KNOWN, ip=next(ip))                                   # the cap (3) spent by real mail
    db.users.delete_one({"email": KNOWN})
    assert _public(_forgot(client, KNOWN, ip=next(ip))) == (200, UNIFORM_RESET)
    rows = list(db.audit_log.find({"action": "auth.password_reset.requested"}, {"_id": 0, "metadata": 1}))
    assert [r["metadata"].get("held") for r in rows] == [None] * 4


def test_the_address_step_makes_the_ttl_index_on_its_own(isolated_app_database, switched_on):
    isolated_app_database.drop_collection(auth_abuse.COLLECTION)

    async def steps(db):
        await auth_abuse.address_allows(db, KNOWN, "reset", 1, mails=True)   # without the client step before it
    _motor_run(isolated_app_database.name, steps)
    ttl = isolated_app_database[auth_abuse.COLLECTION].index_information()
    assert any(i["key"] == [("expires_at", 1)] for i in ttl.values()), ttl


@pytest.mark.parametrize("body", [{"json": {"email": "not an address"}}, {"json": {}},
                                  {"content": b"", "headers": {"Content-Type": "application/json"}}],
                         ids=["a_bad_address", "a_missing_field", "an_empty_body"])
def test_a_request_with_a_malformed_body_counts_against_the_client(client, isolated_app_database, switched_on, mail,
                                                                   body):
    """The client's limit is a dependency, decided before the body is read, so a body that doesn't fit the schema
    (a bad address, a missing field, an empty body) is counted as the IP limit counted it, and still before any
    address is read."""
    _seed(isolated_app_database)
    headers = {"X-Forwarded-For": A, **body.get("headers", {})}
    for _ in range(2):                                                     # the limit is 2/hour
        bad = client.post("/api/auth/forgot-password", headers=headers,
                          **{k: v for k, v in body.items() if k != "headers"})
        assert bad.status_code == 422, bad.text
    _assert_limited(_forgot(client, KNOWN))                                # spent by the two malformed ones


def test_a_failed_ttl_index_is_tried_again_after_its_window_not_on_every_request(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(auth_abuse, "_seconds", lambda: now[0])
    monkeypatch.setattr(auth_abuse, "_indexed", set())
    monkeypatch.setattr(auth_abuse, "_index_retry_at", {})
    monkeypatch.setattr(auth_abuse, "_index_trying", set())
    attempts, failing = [], [True]

    class Rows:
        async def create_index(self, *args, **kwargs):
            attempts.append(now[0])
            if failing[0]:
                raise RuntimeError("store unavailable")

    class Store:
        name = "limits_db"

        def __getitem__(self, _):
            return Rows()
    store = Store()
    asyncio.run(auth_abuse.ensure_indexes(store))                          # fails: not recorded as made
    asyncio.run(auth_abuse.ensure_indexes(store))                          # within the window: not tried again
    assert attempts == [1000.0] and "limits_db" not in auth_abuse._indexed
    now[0] += auth_abuse.INDEX_RETRY_SECONDS
    failing[0] = False
    asyncio.run(auth_abuse.ensure_indexes(store))                          # the window passed: tried, and made
    asyncio.run(auth_abuse.ensure_indexes(store))                          # made: never tried again
    assert attempts == [1000.0, 1000.0 + auth_abuse.INDEX_RETRY_SECONDS] and "limits_db" in auth_abuse._indexed


def test_an_attempt_past_its_bound_frees_the_request_but_holds_the_claim_until_the_driver_returns(monkeypatch):
    """The client sets no socket timeout and Motor runs the call on a thread a timeout can't stop. So past
    INDEX_ATTEMPT_SECONDS the request goes on and the window starts, but no second call starts beside the stalled one,
    even after the window, until it really returns; one that finally succeeds counts as made."""
    now = [1000.0]
    monkeypatch.setattr(auth_abuse, "_seconds", lambda: now[0])
    monkeypatch.setattr(auth_abuse, "_indexed", set())
    monkeypatch.setattr(auth_abuse, "_index_retry_at", {})
    monkeypatch.setattr(auth_abuse, "_index_trying", set())
    monkeypatch.setattr(auth_abuse, "INDEX_ATTEMPT_SECONDS", 0.05)
    attempts = []

    async def scenario():
        returns = asyncio.Event()

        class Rows:
            async def create_index(self, *args, **kwargs):
                attempts.append(now[0])
                await returns.wait()                                        # the stalled driver call

        class Store:
            name = "limits_db"

            def __getitem__(self, _):
                return Rows()
        store = Store()
        await asyncio.wait_for(auth_abuse.ensure_indexes(store), 5)         # the request gives up and goes on
        assert auth_abuse._index_retry_at["limits_db"] == 1000.0 + auth_abuse.INDEX_RETRY_SECONDS
        now[0] += auth_abuse.INDEX_RETRY_SECONDS + 1                        # past the window, still stalled
        await asyncio.wait_for(auth_abuse.ensure_indexes(store), 5)
        assert attempts == [1000.0] and "limits_db" in auth_abuse._index_trying   # no second call beside it
        returns.set()                                                       # the driver finally answers
        for _ in range(20):
            if "limits_db" not in auth_abuse._index_trying:
                break
            await asyncio.sleep(0)
        assert "limits_db" not in auth_abuse._index_trying and "limits_db" in auth_abuse._indexed
    asyncio.run(scenario())


def test_concurrent_requests_against_a_fast_failure_make_one_attempt_and_a_late_failure_is_logged(monkeypatch, caplog):
    """The window is set before the claim is released, so requests arriving together against a store that refuses at
    once make one attempt between them; and a failure that comes after its request stopped waiting still frees the
    claim, keeps a whole window from the failure, and logs the driver's own error."""
    now = [1000.0]
    monkeypatch.setattr(auth_abuse, "_seconds", lambda: now[0])
    monkeypatch.setattr(auth_abuse, "_indexed", set())
    monkeypatch.setattr(auth_abuse, "_index_retry_at", {})
    released_bare = []

    class Claims(set):
        """Every release of a claim must find the window or the made mark already set: otherwise a request arriving in
        between (a loop turn) would start a second attempt."""
        def discard(self, name):
            if name not in auth_abuse._indexed and auth_abuse._index_retry_at.get(name, 0.0) <= now[0]:
                released_bare.append(name)
            super().discard(name)
    monkeypatch.setattr(auth_abuse, "_index_trying", Claims())
    attempts = []

    async def scenario():
        release = asyncio.Event()

        class Rows:
            async def create_index(self, *args, **kwargs):
                attempts.append(now[0])
                await release.wait()
                raise RuntimeError("index options conflict")

        class Store:
            name = "limits_db"

            def __getitem__(self, _):
                return Rows()
        store = Store()
        release.set()                                                       # refuses at once
        await asyncio.gather(*(asyncio.wait_for(auth_abuse.ensure_indexes(store), 5) for _ in range(5)),
                             *(asyncio.sleep(0) for _ in range(5)))
        for _ in range(5):                                                  # and some more arrive after
            await asyncio.wait_for(auth_abuse.ensure_indexes(store), 5)
            await asyncio.sleep(0)
        assert attempts == [1000.0] and "limits_db" not in auth_abuse._index_trying
        assert released_bare == []                                          # the window was set before the release

        auth_abuse._index_retry_at.clear()                                  # a late failure, past the bound
        monkeypatch.setattr(auth_abuse, "INDEX_ATTEMPT_SECONDS", 0.05)
        release.clear()
        await asyncio.wait_for(auth_abuse.ensure_indexes(store), 5)
        assert "limits_db" in auth_abuse._index_trying
        now[0] = 1100.0
        caplog.clear()
        release.set()
        for _ in range(20):
            if "limits_db" not in auth_abuse._index_trying:
                break
            await asyncio.sleep(0)
        assert "limits_db" not in auth_abuse._index_trying and "limits_db" not in auth_abuse._indexed
        assert auth_abuse._index_retry_at["limits_db"] == 1100.0 + auth_abuse.INDEX_RETRY_SECONDS
        assert any("index options conflict" in str(r.exc_info[1]) for r in caplog.records if r.exc_info)
    with caplog.at_level("WARNING", logger=auth_abuse.logger.name):
        asyncio.run(scenario())
    assert released_bare == []                                              # never a moment with neither


def test_a_call_that_fails_before_it_starts_frees_the_claim_and_the_request_goes_on(monkeypatch):
    """Motor raises at once, without returning anything to wait on, when its executor has shut down: the request goes
    on (housekeeping never fails a sign-in), the claim is freed and the window starts."""
    now = [1000.0]
    monkeypatch.setattr(auth_abuse, "_seconds", lambda: now[0])
    monkeypatch.setattr(auth_abuse, "_indexed", set())
    monkeypatch.setattr(auth_abuse, "_index_retry_at", {})
    monkeypatch.setattr(auth_abuse, "_index_trying", set())

    class Rows:
        def create_index(self, *args, **kwargs):
            raise RuntimeError("cannot schedule new futures after shutdown")

    class Store:
        name = "limits_db"

        def __getitem__(self, _):
            return Rows()
    asyncio.run(auth_abuse.ensure_indexes(Store()))
    assert "limits_db" not in auth_abuse._index_trying
    assert auth_abuse._index_retry_at["limits_db"] == 1000.0 + auth_abuse.INDEX_RETRY_SECONDS


def test_a_slow_attempt_is_the_only_one_and_its_window_starts_when_it_fails(monkeypatch):
    """However long a store takes to answer, requests meanwhile don't start a second attempt; and a failure that took
    most of a window still waits a whole window before the next."""
    now = [1000.0]
    monkeypatch.setattr(auth_abuse, "_seconds", lambda: now[0])
    monkeypatch.setattr(auth_abuse, "_indexed", set())
    monkeypatch.setattr(auth_abuse, "_index_retry_at", {})
    monkeypatch.setattr(auth_abuse, "_index_trying", set())
    attempts = []

    async def scenario():
        answer = asyncio.Event()

        class Rows:
            async def create_index(self, *args, **kwargs):
                attempts.append(now[0])
                await answer.wait()
                raise RuntimeError("store unavailable")

        class Store:
            name = "limits_db"

            def __getitem__(self, _):
                return Rows()
        store = Store()
        async def started(count):   # the attempt runs in wait_for's own task, a turn or two later
            for _ in range(20):
                if len(attempts) >= count:
                    return
                await asyncio.sleep(0)
        first = asyncio.create_task(auth_abuse.ensure_indexes(store))
        await started(1)
        now[0] += auth_abuse.INDEX_RETRY_SECONDS + 100                      # still waiting, past a whole window
        try:   # bounded: a second attempt would wait on the same slow store
            await asyncio.wait_for(auth_abuse.ensure_indexes(store), 1)
        except asyncio.TimeoutError:
            pass
        assert attempts == [1000.0]                                         # no second attempt while one is in flight
        answer.set()
        await first                                                         # it fails now
        failed_at = now[0]
        now[0] = failed_at + auth_abuse.INDEX_RETRY_SECONDS - 1
        await auth_abuse.ensure_indexes(store)
        assert attempts == [1000.0]                                         # the window runs from the failure
        now[0] = failed_at + auth_abuse.INDEX_RETRY_SECONDS
        answer.clear()
        second = asyncio.create_task(auth_abuse.ensure_indexes(store))
        await started(2)
        assert attempts == [1000.0, failed_at + auth_abuse.INDEX_RETRY_SECONDS]
        answer.set()
        await second
    asyncio.run(scenario())

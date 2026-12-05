"""Native Google authenticates an existing explicitly linked EquineSync account."""
import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient


def test_unconfigured_google_has_no_client_and_starts_no_challenge(monkeypatch):
    from routes.auth import build_router

    monkeypatch.delenv("GOOGLE_SIGN_IN_WEB_CLIENT_ID", raising=False)
    app = FastAPI()
    app.include_router(build_router(None), prefix="/api")
    with TestClient(app) as client:
        config = client.get("/api/auth/google/config")
        assert config.status_code == 200
        assert config.json() == {"client_id": None}
        assert client.post("/api/auth/google/challenge").status_code == 503


def test_config_reads_only_the_public_account_audience(monkeypatch):
    from routes.auth import build_router

    monkeypatch.delenv("GOOGLE_SIGN_IN_WEB_CLIENT_ID", raising=False)
    monkeypatch.setenv("GOOGLE_CALENDAR_SYNC_CLIENT_ID", "other-integration")
    app = FastAPI()
    app.include_router(build_router(None))
    with TestClient(app) as client:
        assert client.get("/auth/google/config").json() == {"client_id": None}
        from core.google_account_signin import IOS_CLIENT_ID
        for invalid in (IOS_CLIENT_ID, "not-a-public-web-client"):
            monkeypatch.setenv("GOOGLE_SIGN_IN_WEB_CLIENT_ID", invalid)
            assert client.get("/auth/google/config").json() == {"client_id": None}
            assert client.post("/auth/google/challenge").status_code == 503
        monkeypatch.setenv("GOOGLE_SIGN_IN_WEB_CLIENT_ID", AUDIENCE)
        result = client.get("/auth/google/config")
        assert result.json() == {"client_id": AUDIENCE}
        assert "no-store" in result.headers["cache-control"]


AUDIENCE = "synthetic-account.apps.googleusercontent.com"
BASE = "/api/auth/google"


def _seed(db, client, uid, **extra):
    from routes.auth import hash_pwd
    db.users.insert_one({
        "id": uid, "email": f"{uid}@example.test", "email_verified": True,
        "role": "horse_owner", "password_hash": hash_pwd("example-password"), **extra,
    })
    return _password_login(client, uid)


def _password_login(client, uid):
    result = client.post("/api/auth/login", json={"email": f"{uid}@example.test", "password": "example-password"})
    assert result.status_code == 200
    return {"Authorization": f"Bearer {result.json()['token']}"}


def _challenge(client, headers=None):
    request = (client.post(BASE + "/link/challenge", headers=headers, json={"password": "example-password"})
               if headers else client.post(BASE + "/challenge"))
    assert request.status_code == 200, request.text
    assert request.json()["client_id"] == AUDIENCE
    return request.json()["nonce"]


def _provider(monkeypatch):
    from google.oauth2 import id_token
    monkeypatch.setenv("GOOGLE_SIGN_IN_WEB_CLIENT_ID", AUDIENCE)
    claims = {}

    def verify(token, request, audience):
        assert audience == AUDIENCE
        if token not in claims:
            raise ValueError("Invalid synthetic token")
        return claims[token]
    monkeypatch.setattr(id_token, "verify_oauth2_token", verify)

    def credential(nonce, subject="synthetic-google", **changes):
        from uuid import uuid4
        from time import time
        token = uuid4().hex
        claims[token] = {"nonce": nonce, "sub": subject, "iss": "https://accounts.google.com",
                         "aud": AUDIENCE, "exp": int(time()) + 120, "email_verified": True,
                         "email": "owner@example.test", **changes}
        return {"nonce": nonce, "credential": token}
    return credential


def test_link_then_signin_and_unlink_existing_account(client, isolated_app_database, monkeypatch):
    provider = _provider(monkeypatch)
    headers = _seed(isolated_app_database, client, "owner")
    assert client.get(BASE + "/link", headers=headers).json() == {"linked": False}
    # Matching email alone can never establish ownership.
    unknown = client.post(BASE + "/login", json=provider(_challenge(client)))
    assert unknown.status_code == 401
    assert isolated_app_database.users.count_documents({}) == 1
    assert client.post(BASE + "/link/challenge", headers=headers, json={"password": "wrong"}).status_code == 401
    linked = client.post(BASE + "/link", json=provider(_challenge(client, headers)), headers=headers)
    assert linked.status_code == 200 and linked.json() == {"linked": True}
    assert client.get(BASE + "/link", headers=headers).json() == {"linked": True}
    attempt = provider(_challenge(client), email="renamed@example.test")
    success = client.post(BASE + "/login", json=attempt)
    assert success.status_code == 200 and success.json()["user"]["id"] == "owner"
    assert success.json().get("token") and success.json().get("refresh_token")
    assert client.post(BASE + "/login", json=attempt).status_code == 401
    assert client.post(BASE + "/unlink", json={"password": "wrong"}, headers=headers).status_code == 401
    assert client.post(BASE + "/unlink", json={"password": "example-password"}, headers=headers).json() == {"linked": False}
    assert client.post(BASE + "/login", json=provider(_challenge(client))).status_code == 401


def test_nonce_cannot_cross_operation_account_or_session(client, isolated_app_database, monkeypatch):
    provider = _provider(monkeypatch)
    owner = _seed(isolated_app_database, client, "owner")
    other = _seed(isolated_app_database, client, "other")
    second = _password_login(client, "owner")
    nonce = _challenge(client, owner)
    original = provider(nonce)
    for wrong in (other, second):
        assert client.post(BASE + "/link", headers=wrong, json=original).status_code == 401
    assert client.post(BASE + "/login", json=original).status_code == 401
    assert client.post(BASE + "/link", headers=owner, json=provider(_challenge(client))).status_code == 401
    assert client.post(BASE + "/link", headers=owner, json=original).status_code == 200
    assert client.post(BASE + "/link", headers=other, json=provider(_challenge(client, other))).status_code == 409
    assert client.post(BASE + "/link", headers=owner,
                       json=provider(_challenge(client, owner), subject="another")).status_code == 409


def test_real_verifier_checks_signed_certificates_audience_expiry_issuer_and_nonce(monkeypatch):
    import json
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    import jwt
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    from fastapi import HTTPException
    from core import google_account_signin as auth

    now = datetime.now(timezone.utc)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic signer")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
            .sign(key, hashes.SHA256()))
    def certs(self, url, **kwargs):
        assert url == "https://www.googleapis.com/oauth2/v1/certs"
        return SimpleNamespace(status=200, data=json.dumps({
            "synthetic": cert.public_bytes(serialization.Encoding.PEM).decode()
        }).encode())
    monkeypatch.setattr(auth.GoogleRequest, "__call__", certs)
    claims = {"sub": "only-the-stable-subject", "iss": "https://accounts.google.com",
              "aud": AUDIENCE, "iat": int(now.timestamp()) - 600, "exp": int(now.timestamp()) + 60, "nonce": "expected"}
    def sign(changes=None, signer=key):
        return jwt.encode({**claims, **(changes or {})}, signer, algorithm="RS256", headers={"kid": "synthetic"})
    accepted = auth._verify(sign(), "expected", AUDIENCE)
    assert accepted and accepted != claims["sub"]
    assert auth._verify(sign({"iss": "accounts.google.com"}), "expected", AUDIENCE) == accepted
    for allowed in (AUDIENCE, auth.IOS_CLIENT_ID):
        assert auth._verify(sign({"azp": allowed}), "expected", AUDIENCE) == accepted
    invalid = {
        "unrelated presenter": sign({"azp": "different-presenter"}), "null presenter": sign({"azp": None}),
        "wrong audience": sign({"aud": "calendar"}), "expired": sign({"exp": int(now.timestamp()) - 300}),
        "wrong issuer": sign({"iss": "other"}), "wrong nonce": sign({"nonce": "another"}),
        "empty subject": sign({"sub": ""}), "wrong signing key": sign(signer=other),
    }
    for case, bad in invalid.items():
        try:
            auth._verify(bad, "expected", AUDIENCE)
        except HTTPException as refusal:
            assert refusal.status_code == 401, case
        else:
            pytest.fail(f"Google accepted {case}")


def test_link_claim_survives_neither_unlink_expiry_nor_logout(client, isolated_app_database, monkeypatch):
    from datetime import datetime, timedelta, timezone
    db = isolated_app_database
    provider = _provider(monkeypatch)
    owner = _seed(db, client, "owner")
    for _ in range(2):
        old = provider(_challenge(client, owner))
        assert client.post(BASE + "/unlink", headers=owner, json={"password": "example-password"}).status_code == 200
        assert client.post(BASE + "/link", headers=owner, json=old).status_code == 401
    expired = provider(_challenge(client, owner))
    db.google_signin_challenges.update_many({}, {"$set": {"expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)}})
    assert client.post(BASE + "/link", headers=owner, json=expired).status_code == 401
    signed = client.post("/api/auth/login", json={"email": "owner@example.test", "password": "example-password"}).json()
    fresh = {"Authorization": "Bearer " + signed["token"]}
    ended = provider(_challenge(client, fresh))
    assert client.post("/api/auth/logout", headers=fresh, json={"refresh_token": signed["refresh_token"]}).status_code == 200
    assert client.post(BASE + "/link", headers=fresh, json=ended).status_code == 401


def test_linked_google_login_preserves_account_blocks_and_app_mfa(client, isolated_app_database, monkeypatch):
    import jwt
    from core import mfa
    from core.config import JWT_ALG, JWT_SECRET
    provider = _provider(monkeypatch)
    db = isolated_app_database
    owner = _seed(db, client, "owner")
    assert client.post(BASE + "/link", headers=owner, json=provider(_challenge(client, owner))).status_code == 200
    for status in ("suspended", "deleted", "disabled"):
        db.users.update_one({"id": "owner"}, {"$set": {"account_status": status}})
        assert client.post(BASE + "/login", json=provider(_challenge(client))).status_code == 401
    db.users.update_one({"id": "owner"}, {"$set": {"account_status": "active", "email_verified": False}})
    monkeypatch.setenv("ENFORCE_EMAIL_VERIFICATION", "true")
    assert client.post(BASE + "/login", json=provider(_challenge(client))).status_code == 403
    secret = mfa.generate_secret()
    db.users.update_one({"id": "owner"}, {"$set": {"mfa_enabled": True, "mfa_secret": secret, "email_verified": True}})
    first = client.post(BASE + "/login", json=provider(_challenge(client))).json()
    assert first.get("mfa_required") and "token" not in first and "refresh_token" not in first
    second = client.post("/api/auth/mfa/verify", json={"challenge": first["challenge"], "code": mfa.totp_now(secret)})
    assert second.status_code == 200
    assert jwt.decode(second.json()["token"], JWT_SECRET, algorithms=[JWT_ALG])["amr"] == ["google", "otp"]
    assert "_google_account_key" not in second.json()["user"] and "_google_link_generation" not in second.json()["user"]
    # Removing the link while a Google first factor is outstanding invalidates that proof.
    pending = client.post(BASE + "/login", json=provider(_challenge(client))).json()["challenge"]
    assert client.post(BASE + "/unlink", headers=owner, json={"password": "example-password"}).status_code == 200
    # Even immediately relinking the identical Google subject is a new binding.
    assert client.post(BASE + "/link", headers=owner, json=provider(_challenge(client, owner))).status_code == 200
    assert client.post("/api/auth/mfa/verify", json={"challenge": pending, "code": mfa.totp_now(secret)}).status_code == 401
    later = client.post(BASE + "/login", json=provider(_challenge(client))).json()["challenge"]
    db.users.update_one({"id": "owner"}, {"$inc": {"session_version": 1}})
    assert client.post("/api/auth/mfa/verify", json={"challenge": later, "code": mfa.totp_now(secret)}).status_code == 401


def test_google_login_respects_guardian_managed_child(client, isolated_app_database, monkeypatch):
    from test_under_13_login_lock import _kid, _login, _on, _seed as seed_family, PASSWORD, MESSAGE

    provider = _provider(monkeypatch)
    db = isolated_app_database
    seed_family(db, client)
    _kid(db, link_status="pending")
    _on(monkeypatch)
    logged = _login(client)
    assert logged.status_code == 200
    owner = {"Authorization": "Bearer " + logged.json()["token"]}
    challenge = client.post(BASE + "/link/challenge", headers=owner, json={"password": PASSWORD})
    assert challenge.status_code == 200
    assert client.post(BASE + "/link", headers=owner, json=provider(challenge.json()["nonce"])).status_code == 200
    db.guardian_links.update_many({"student_profile_id": "stu_kid"}, {"$set": {"status": "active"}})
    blocked = client.post(BASE + "/login", json=provider(_challenge(client)))
    assert (blocked.status_code, blocked.json()["detail"]) == (403, MESSAGE)


def test_google_login_preserves_device_and_privileged_session_policy(client, isolated_app_database, monkeypatch):
    from core import mfa
    db = isolated_app_database
    provider = _provider(monkeypatch)
    owner = _seed(db, client, "owner")
    assert client.post(BASE + "/link", headers=owner, json=provider(_challenge(client, owner))).status_code == 200
    secret = mfa.generate_secret()
    db.users.update_one({"id": "owner"}, {"$set": {"mfa_enabled": True, "mfa_secret": secret}})
    challenge = client.post(BASE + "/login", json=provider(_challenge(client))).json()["challenge"]
    verified = client.post("/api/auth/mfa/verify", json={
        "challenge": challenge, "code": mfa.totp_now(secret), "remember_device": True,
    }).json()
    device = verified["device_token"]
    trusted = client.post(BASE + "/login", json={**provider(_challenge(client)), "device_token": device}).json()
    assert trusted.get("token")
    db.users.update_one({"id": "owner"}, {"$set": {"platform_role": "support_admin"}})
    elevated = client.post(BASE + "/login", json={**provider(_challenge(client)), "device_token": device}).json()
    assert elevated.get("mfa_required") and "token" not in elevated
    # The old, unproven customer session cannot change a privileged person's credentials.
    assert client.post(BASE + "/unlink", headers=owner, json={"password": "example-password"}).status_code == 403
    # A fresh privileged sign-in can change its own link after the ordinary factor check.
    promoted = client.post("/api/auth/mfa/verify", json={
        "challenge": elevated["challenge"], "code": mfa.totp_now(secret),
    })
    assert promoted.status_code == 200
    privileged = {"Authorization": "Bearer " + promoted.json()["token"]}
    assert client.post(BASE + "/unlink", headers=privileged, json={"password": "example-password"}).status_code == 200


def test_single_challenge_and_subject_are_claimed_atomically(client, isolated_app_database, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    provider = _provider(monkeypatch)
    a = _seed(isolated_app_database, client, "owner")
    b = _seed(isolated_app_database, client, "other")
    attempts = [(actor, provider(_challenge(client, actor))) for actor in (a, b)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda attempt: client.post(BASE + "/link", headers=attempt[0], json=attempt[1]),
                                  attempts))
    assert sorted(x.status_code for x in responses) == [200, 409]
    one = provider(_challenge(client))
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda _: client.post(BASE + "/login", json=one).status_code, range(2)))
    assert sorted(statuses) == [200, 401]


def test_signin_keeps_provider_credentials_out_of_telemetry():
    from core import monitoring
    from core.logging_config import request_path_var
    url = "/api/auth/google/login"
    event = {"request": {"url": "https://synthetic.example" + url, "data": {"credential": "private-test-token"}},
             "breadcrumbs": {"values": [{"message": "private-test-nonce"}]}}
    token = request_path_var.set(url)
    try:
        assert monitoring._before_send(event, {}) is None
        assert monitoring._before_send_transaction(event, {}) is None
        assert monitoring._before_breadcrumb({"message": "private-test-nonce"}, {}) is None
        assert monitoring._before_send_log({"body": "private-test-token"}, {}) is None
    finally:
        request_path_var.reset(token)


def test_logout_while_google_verifies_prevents_link(client, isolated_app_database, monkeypatch):
    from core import google_account_signin as google
    provider = _provider(monkeypatch)
    _seed(isolated_app_database, client, "owner")
    signed = client.post("/api/auth/login", json={"email": "owner@example.test", "password": "example-password"}).json()
    owner = {"Authorization": "Bearer " + signed["token"]}
    proof = provider(_challenge(client, owner))
    original = google._verify

    def signout_before_provider_returns(*args):
        verified = original(*args)
        assert client.post("/api/auth/logout", headers=owner, json={"refresh_token": signed["refresh_token"]}).status_code == 200
        return verified

    monkeypatch.setattr(google, "_verify", signout_before_provider_returns)
    assert client.post(BASE + "/link", headers=owner, json=proof).status_code == 401
    assert google.SUBJECT not in isolated_app_database.users.find_one({"id": "owner"})


@pytest.mark.parametrize("enrolled", [False, True], ids=["first-factor", "after-mfa"])
def test_unlink_during_session_issuance_returns_no_session(client, isolated_app_database, monkeypatch, enrolled):
    import asyncio
    from core import mfa
    from routes import auth
    db = isolated_app_database
    provider = _provider(monkeypatch)
    owner = _seed(db, client, "owner")
    assert client.post(BASE + "/link", headers=owner, json=provider(_challenge(client, owner))).status_code == 200
    if enrolled:
        secret = mfa.generate_secret()
        db.users.update_one({"id": "owner"}, {"$set": {"mfa_enabled": True, "mfa_secret": secret}})
        first = client.post(BASE + "/login", json=provider(_challenge(client))).json()["challenge"]
    original = auth.user_safe_with_context

    async def unlink_before_result_returns(*args):
        result = await original(*args)
        unlinked = await asyncio.to_thread(client.post, BASE + "/unlink", headers=owner, json={"password": "example-password"})
        assert unlinked.status_code == 200
        return result

    monkeypatch.setattr(auth, "user_safe_with_context", unlink_before_result_returns)
    result = (client.post("/api/auth/mfa/verify", json={"challenge": first, "code": mfa.totp_now(secret)})
              if enrolled else client.post(BASE + "/login", json=provider(_challenge(client))))
    assert result.status_code == 401
    assert "token" not in result.json() and "refresh_token" not in result.json()
    assert db.refresh_tokens.count_documents({"user_id": "owner", "revoked": False}) == 1


def test_disabled_flag_alone_blocks_link_and_login(client, isolated_app_database, monkeypatch):
    provider = _provider(monkeypatch)
    db = isolated_app_database
    owner = _seed(db, client, "owner")
    ready = provider(_challenge(client, owner))
    db.users.update_one({"id": "owner"}, {"$set": {"disabled": True}})
    assert client.post(BASE + "/link", headers=owner, json=ready).status_code == 401
    db.users.update_one({"id": "owner"}, {"$set": {"disabled": False}})
    assert client.post(BASE + "/link", headers=owner, json=provider(_challenge(client, owner))).status_code == 200
    db.users.update_one({"id": "owner"}, {"$set": {"disabled": True}})
    assert client.post(BASE + "/login", json=provider(_challenge(client))).status_code == 401


def test_valid_google_signin_clears_recoverable_password_attempts(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    provider = _provider(monkeypatch)
    owner = _seed(db, client, "owner")
    assert client.post(BASE + "/link", headers=owner, json=provider(_challenge(client, owner))).status_code == 200
    monkeypatch.setenv("LOGIN_LOCKOUT_ENABLED", "true")
    wrong = client.post("/api/auth/login", json={"email": "owner@example.test", "password": "incorrect"})
    assert wrong.status_code == 401 and db.login_attempts.count_documents({}) == 1
    assert client.post(BASE + "/login", json=provider(_challenge(client))).status_code == 200
    assert db.login_attempts.count_documents({}) == 0


def test_link_challenge_follows_normal_same_session_refresh(client, isolated_app_database, monkeypatch):
    provider = _provider(monkeypatch)
    _seed(isolated_app_database, client, "owner")
    signed = client.post("/api/auth/login", json={"email": "owner@example.test", "password": "example-password"}).json()
    before = {"Authorization": "Bearer " + signed["token"]}
    proof = provider(_challenge(client, before))
    rotated = client.post("/api/auth/refresh", json={"refresh_token": signed["refresh_token"]})
    assert rotated.status_code == 200
    after = {"Authorization": "Bearer " + rotated.json()["token"]}
    assert client.post(BASE + "/link", headers=after, json=proof).status_code == 200


def test_link_from_secondary_barn_compares_the_stored_home_role(client, isolated_app_database, monkeypatch):
    provider = _provider(monkeypatch)
    db = isolated_app_database
    actor = _seed(db, client, "owner", barn_id="home", workspace="barn")
    db.account_memberships.insert_one({
        "id": "secondary-membership", "user_id": "owner", "source": "invite", "account_type": "facility",
        "barn_id": "secondary", "account_id": "secondary", "role": "trainer", "membership_status": "active",
    })
    here = {**actor, "X-Active-Barn": "secondary"}
    observed = client.get("/api/auth/me", headers=here)
    assert observed.status_code == 200
    assert (observed.json()["role"], observed.json()["barn_id"]) == ("trainer", "secondary")
    result = client.post(BASE + "/link", headers=here, json=provider(_challenge(client, here)))
    assert result.status_code == 200 and result.json() == {"linked": True}
    assert db.users.find_one({"id": "owner"})["role"] == "horse_owner"


@pytest.mark.parametrize("linking", [True, False], ids=["link", "unlink"])
def test_logout_after_final_preflight_cannot_change_binding(client, isolated_app_database, monkeypatch, linking):
    import asyncio
    from motor.motor_asyncio import AsyncIOMotorCollection
    from core import google_account_signin as google
    provider = _provider(monkeypatch)
    db = isolated_app_database
    _seed(db, client, "owner")
    signed = client.post("/api/auth/login", json={"email": "owner@example.test", "password": "example-password"}).json()
    actor = {"Authorization": "Bearer " + signed["token"]}
    proof = provider(_challenge(client, actor))
    if not linking:
        assert client.post(BASE + "/link", headers=actor, json=proof).status_code == 200
    original = AsyncIOMotorCollection.find_one
    reads = 0

    async def close_after_read(collection, query, *args, **kwargs):
        nonlocal reads
        result = await original(collection, query, *args, **kwargs)
        if collection.name == "refresh_tokens" and "session_claims.sid" in query and not kwargs.get("session"):
            reads += 1
            if reads == (2 if linking else 1):
                logout = await asyncio.to_thread(client.post, "/api/auth/logout", headers=actor,
                                                 json={"refresh_token": signed["refresh_token"]})
                assert logout.status_code == 200
        return result
    monkeypatch.setattr(AsyncIOMotorCollection, "find_one", close_after_read)
    result = (client.post(BASE + "/link", headers=actor, json=proof) if linking else
              client.post(BASE + "/unlink", headers=actor, json={"password": "example-password"}))
    assert reads >= (2 if linking else 1)
    assert result.status_code == 401
    assert bool(db.users.find_one({"id": "owner"}).get(google.SUBJECT)) is (not linking)


def test_legacy_revocation_blocks_a_saved_link_challenge(client, isolated_app_database, monkeypatch):
    provider = _provider(monkeypatch)
    db = isolated_app_database
    actor = _seed(db, client, "owner")
    proof = provider(_challenge(client, actor))
    db.refresh_tokens.update_many({"user_id": "owner"}, {"$set": {"revoked_at": "2026-01-01T00:00:00+00:00"}})
    assert client.post(BASE + "/link", headers=actor, json=proof).status_code == 401


def test_refresh_revoked_inside_transaction_retries_and_refuses_commit(client, isolated_app_database, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorCollection
    from core.google_account_signin import SUBJECT
    db = isolated_app_database
    actor = _seed(db, client, "owner")
    provider = _provider(monkeypatch)
    proof = provider(_challenge(client, actor))
    original = AsyncIOMotorCollection.update_one
    revoked = False

    async def revoke_on_claim(collection, query, update, *args, **kwargs):
        nonlocal revoked
        if collection.name == "refresh_tokens" and kwargs.get("session") and not revoked:
            revoked = True
            assert db.refresh_tokens.update_one(query, {"$set": {"revoked": True}}).modified_count == 1
        return await original(collection, query, update, *args, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", revoke_on_claim)
    response = client.post(BASE + "/link", headers=actor, json=proof)
    assert revoked and response.status_code == 401
    assert SUBJECT not in db.users.find_one({"id": "owner"})


def test_transaction_unavailable_leaves_account_link_unchanged(client, isolated_app_database, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClientSession
    from pymongo.errors import OperationFailure
    from core.google_account_signin import SUBJECT
    provider = _provider(monkeypatch)
    db = isolated_app_database
    owner = _seed(db, client, "owner")

    async def unsupported(*args, **kwargs):
        raise OperationFailure("Transactions unsupported", code=20)

    monkeypatch.setattr(AsyncIOMotorClientSession, "with_transaction", unsupported)
    response = client.post(BASE + "/link", headers=owner, json=provider(_challenge(client, owner)))
    assert response.status_code == 503 and "confirm" in response.json()["detail"]
    assert SUBJECT not in db.users.find_one({"id": "owner"})
    assert client.get(BASE + "/link", headers=owner).json() == {"linked": False}

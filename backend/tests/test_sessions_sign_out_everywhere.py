"""G1 A11/A12 (V5F-014): "sign out everywhere" ends every other session on
its next request, not at access-token expiry. In-process against the real app."""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
from _signup_fixtures import signup_fields  # noqa: E402


def _signup(client):
    email = f"a12_{uuid.uuid4().hex[:10]}@example.com"
    r = client.post("/api/auth/signup", json={"email": email, "password": "securepass1", "full_name": "A12", "role": "horse_owner", **signup_fields("horse_owner")})
    assert r.status_code == 200, r.text
    return email, r.json()


def _login(client, email):
    r = client.post("/api/auth/login", json={"email": email, "password": "securepass1"})
    assert r.status_code == 200, r.text
    return r.json()


def test_logout_all_ends_other_sessions_on_their_next_request(client, isolated_app_database):
    email, first = _signup(client)
    phone = _login(client, email)          # a second device
    h1 = {"Authorization": f"Bearer {first['token']}"}
    h2 = {"Authorization": f"Bearer {phone['token']}"}
    assert client.get("/api/auth/me", headers=h2).status_code == 200
    # sign out everywhere from the first device
    r = client.post("/api/auth/logout-all", headers=h1)
    assert r.status_code == 200 and r.json() == {"ok": True}
    # both access tokens are refused immediately, long before their 4-hour expiry
    assert client.get("/api/auth/me", headers=h2).status_code == 401
    assert client.get("/api/auth/me", headers=h1).status_code == 401
    # the second device's refresh token is gone too
    assert client.post("/api/auth/refresh", json={"refresh_token": phone["refresh_token"]}).status_code in (401, 403)
    # a fresh sign-in works and its token is accepted
    again = _login(client, email)
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {again['token']}"}).status_code == 200
    row = isolated_app_database.users.find_one({"email": email})
    assert row["session_version"] == 1
    assert isolated_app_database.audit_log.count_documents({"action": "auth.logout_all", "resource_id": row["id"]}) == 1


def test_a_legacy_token_without_the_version_claim_keeps_working_until_the_user_signs_out_everywhere(client, isolated_app_database):
    import jwt as pyjwt
    from routes.auth import JWT_ALG, JWT_SECRET
    from datetime import datetime, timedelta, timezone
    email, s = _signup(client)
    uid = s["user"]["id"]
    legacy = pyjwt.encode({"sub": uid, "role": "horse_owner", "exp": datetime.now(timezone.utc) + timedelta(hours=1)}, JWT_SECRET, algorithm=JWT_ALG)
    h = {"Authorization": f"Bearer {legacy}"}
    assert client.get("/api/auth/me", headers=h).status_code == 200
    client.post("/api/auth/logout-all", headers={"Authorization": f"Bearer {s['token']}"})
    assert client.get("/api/auth/me", headers=h).status_code == 401


def test_both_token_minters_carry_the_session_version_claim():
    """server.py hands core.auth.create_token to the invites router while the
    auth router mints with its own copy; both must embed the claim or an
    invite-accepted session would be refused after any sign-out-everywhere."""
    import jwt as pyjwt
    from auth_security import SESSION_VERSION_CLAIM
    from core import auth as core_auth
    from routes import auth as routes_auth
    for minter in (core_auth.create_token, routes_auth.create_token):
        token = minter("u1", "horse_owner", "primary", session_version=3)
        claims = pyjwt.decode(token, options={"verify_signature": False})
        assert claims[SESSION_VERSION_CLAIM] == 3 and claims["iat"] <= claims["exp"]

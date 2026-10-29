"""A suspension really ends the user's refresh sessions.

Suspending a user from the admin portal revokes the user's outstanding refresh
tokens. The revoke used to mark rows with ``revoked_at`` only, while
``consume_refresh_token`` refuses a row only when ``revoked`` is set (the field
every other revoker writes), so a token from before the suspension worked again
once the user was reactivated. These cases use real sign-ins and the real
refresh route on the local database:

* a session from before a suspension stays dead after a reactivation, and a
  fresh sign-in after the reactivation works (control);
* the suspension marks rows with the canonical ``revoked`` field;
* a row an earlier deploy marked with ``revoked_at`` only is refused.
"""
from __future__ import annotations

import hashlib
import secrets
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "backend", Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from _signup_fixtures import signup_fields  # noqa: E402
from privileged_session_support import establish_privileged_session  # noqa: E402

PASSWORD = "Suspend-Refresh-9c!x"


def _operator(db):
    uid = uuid.uuid4().hex
    barn = uuid.uuid4().hex
    db.barns.insert_one({"id": barn, "name": "Revocation barn"})
    db.users.insert_one({"id": uid, "email": f"op-{uid[:8]}@example.com", "role": "admin", "barn_id": barn,
                         "platform_role": "super_admin", "role_status": "active", "account_status": "active",
                         "email_verified": True, "full_name": "Operator"})
    token = establish_privileged_session(db, uid, role="admin", barn_id=barn)
    return {"Authorization": f"Bearer {token}"}


def _customer(client):
    email = f"cust_{uuid.uuid4().hex[:10]}@example.com"
    r = client.post("/api/auth/signup", json={"email": email, "password": PASSWORD, "full_name": "Customer",
                                              "role": "horse_owner", **signup_fields("horse_owner")})
    assert r.status_code == 200, r.text
    return email, r.json()["user"]["id"]


def _sign_in(client, email):
    r = client.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return r.json()["refresh_token"]


def _admin(client, headers, path):
    # An Idempotency-Key names the action where the canonical admin routes require one; ignored elsewhere.
    r = client.post(path, headers={**headers, "Idempotency-Key": "revoke-" + uuid.uuid4().hex[:12]})
    assert r.status_code == 200, r.text


def test_a_session_from_before_a_suspension_stays_dead_after_a_reactivation(client, isolated_app_database):
    db = isolated_app_database
    operator = _operator(db)
    email, user_id = _customer(client)
    before = _sign_in(client, email)

    _admin(client, operator, f"/api/admin/portal/users/{user_id}/suspend")
    rows = list(db.refresh_tokens.find({"user_id": user_id}))
    assert rows and all(row.get("revoked") is True for row in rows)  # the canonical field
    assert all(row.get("revoked_reason") == "admin.user.suspend" for row in rows)

    _admin(client, operator, f"/api/admin/portal/users/{user_id}/reactivate")
    stale = client.post("/api/auth/refresh", json={"refresh_token": before})
    assert stale.status_code == 401, stale.text

    fresh = _sign_in(client, email)  # control: a new session after the reactivation works
    renewed = client.post("/api/auth/refresh", json={"refresh_token": fresh})
    assert renewed.status_code == 200, renewed.text


def test_a_row_marked_with_revoked_at_only_is_refused(client, isolated_app_database):
    """Rows an earlier deploy's suspension marked with ``revoked_at`` alone stay refused."""
    db = isolated_app_database
    email, user_id = _customer(client)
    raw = secrets.token_urlsafe(48)
    now = datetime.now(timezone.utc)
    db.refresh_tokens.insert_one({
        "id": secrets.token_urlsafe(12), "user_id": user_id, "session_version": 0,
        "token_hash": hashlib.sha256(raw.encode()).hexdigest(),
        "created_at": now.isoformat(), "expires_at": (now + timedelta(days=7)).isoformat(),
        "revoked": False, "revoked_at": now.isoformat(), "revoked_reason": "admin.user.suspend",
        "rotated_to": None, "session_claims": None,
    })
    refused = client.post("/api/auth/refresh", json={"refresh_token": raw})
    assert refused.status_code == 401, refused.text

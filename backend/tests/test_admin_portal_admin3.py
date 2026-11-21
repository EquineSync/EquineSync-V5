"""tests/test_admin_portal_admin3.py — Admin Portal user management.

Covers Admin-3 (first mutation surface):
  - GET /api/admin/portal/users        (paginated, filters, search)
  - GET /api/admin/portal/users/{id}   (detail + barn + horses + audit)
  - GET /api/admin/portal/approvals    (pending review queue)
  - POST .../users/{id}/{approve,reject,request-info,suspend,reactivate}

Critical invariants:
  - Non-platform users get 403
  - role="admin" without platform_role STILL blocked
  - read_only_auditor / billing_admin → read-only (cannot mutate)
  - support_admin → request-info only
  - platform_admin → cannot touch a super_admin target
  - No admin can mutate their own account
  - All mutations audit-log with before/after status + note_present
  - Idempotent re-approve / re-reject / re-suspend → no audit double-entry
  - User responses never expose password / password_hash / tokens
  - Filters/search/pagination work
  - Generic 404 for missing targets
"""
from __future__ import annotations

import os
import pathlib
import sys
import uuid
from datetime import datetime, timezone

import pytest

from privileged_session_support import establish_privileged_session  # noqa: E402  (P01-D)
import requests  # noqa: F401
from idempotency_test_support import keyed_requests as requests  # noqa: E402,F811  (P01-E2 R-487-D08)
from pymongo import MongoClient
from dotenv import load_dotenv
from _signup_fixtures import signup_fields  # noqa: E402

sys.path.insert(0, "/app/backend")
load_dotenv("/app/backend/.env")


def _base_url() -> str:
    v = os.environ.get("REACT_APP_BACKEND_URL")
    if v:
        return v.rstrip("/")
    env = pathlib.Path(__file__).resolve().parents[2] / "frontend" / ".env"
    for line in env.read_text().splitlines():
        if line.startswith("REACT_APP_BACKEND_URL="):
            return line.split("=", 1)[1].strip().rstrip("/")
    raise RuntimeError("REACT_APP_BACKEND_URL not configured")


BASE = _base_url()
API = f"{BASE}/api"


@pytest.fixture
def db(_require_mongo):
    c = MongoClient(os.environ["MONGO_URL"])
    yield c[os.environ.get("DB_NAME") or "test_database"]
    c.close()


def _signup(role: str = "horse_owner") -> dict:
    email = f"adm3_{uuid.uuid4().hex[:10]}@example.com"
    r = requests.post(
        f"{API}/auth/signup",
        json={"email": email, "password": "securepass1",
              "full_name": "Adm3 Test", "role": role, **signup_fields(role)},
        timeout=15,
    )
    r.raise_for_status()
    return r.json()


def _promote(db, user_id: str, platform_role: str):
    db.users.update_one({"id": user_id}, {"$set": {"platform_role": platform_role}})


def _admin_session(db, plat_role: str = "platform_admin") -> dict:
    s = _signup()
    _promote(db, s["user"]["id"], plat_role)
    # P01-D (D-03): a platform role reaches the portal only on a privileged
    # session (MFA enrolled and proven on this sign-in); establish one.
    s["token"] = establish_privileged_session(db, s["user"]["id"])
    return s


def _pending_target(role: str = "trainer") -> dict:
    """A marketplace user held for review. No public sign-up is held since the
    founder's decision of 12 Nov 2026, so the hold is written to the user row,
    which is how an account held before that decision carries it."""
    s = _signup(role)
    c = MongoClient(os.environ["MONGO_URL"])
    try:
        written = c[os.environ.get("DB_NAME") or "test_database"].users.update_one(
            {"id": s["user"]["id"]}, {"$set": {"role_status": "pending_review"}})
    finally:
        c.close()
    # A write that matched nothing would leave an active account under every test built on this one.
    assert written.matched_count == 1, "the signed-up user row was not found, so no hold was written"
    s["user"]["role_status"] = "pending_review"
    return s


def _bearer(s: dict) -> dict:
    return {"Authorization": f"Bearer {s['token']}"}


# ---------------------------------------------------------------------
# Access boundary
# ---------------------------------------------------------------------
def test_users_list_requires_platform_role():
    s = _signup()
    r = requests.get(f"{API}/admin/portal/users", headers=_bearer(s), timeout=10)
    assert r.status_code == 403


def test_users_list_unauthenticated_is_401():
    r = requests.get(f"{API}/admin/portal/users", timeout=10)
    assert r.status_code == 401


def test_role_admin_barn_admin_does_not_inherit_admin3_access(db):
    """Founder invariant carried forward from Admin-1: barn-level
    role='admin' must NOT grant admin-portal access, period."""
    s = _signup()
    db.users.update_one({"id": s["user"]["id"]}, {"$set": {"role": "admin"}})
    r = requests.get(f"{API}/admin/portal/users", headers=_bearer(s), timeout=10)
    assert r.status_code == 403


def test_approvals_requires_platform_role():
    s = _signup()
    r = requests.get(f"{API}/admin/portal/approvals", headers=_bearer(s), timeout=10)
    assert r.status_code == 403


def test_user_detail_requires_platform_role(db):
    s = _signup()
    target = _pending_target()
    r = requests.get(
        f"{API}/admin/portal/users/{target['user']['id']}",
        headers=_bearer(s),
        timeout=10,
    )
    assert r.status_code == 403


# ---------------------------------------------------------------------
# Read endpoints — shape + safety
# ---------------------------------------------------------------------
def test_users_list_strips_sensitive_fields(db):
    s = _admin_session(db)
    r = requests.get(f"{API}/admin/portal/users?limit=5", headers=_bearer(s), timeout=10)
    assert r.status_code == 200
    body = r.json()
    assert "items" in body and "total" in body
    for u in body["items"]:
        # Hard-deny on any of these in the safe user shape.
        for forbidden in ("password", "password_hash", "token", "access_token",
                          "refresh_token", "jwt"):
            assert forbidden not in u, f"User leaked '{forbidden}'"


def test_users_list_search_q_finds_email_substring(db):
    s = _admin_session(db)
    # Plant a uniquely-named user we can search for.
    tag = uuid.uuid4().hex[:10]
    t = _pending_target()
    db.users.update_one({"id": t["user"]["id"]}, {"$set": {"full_name": f"Findme_{tag}"}})
    r = requests.get(
        f"{API}/admin/portal/users?q=Findme_{tag}&limit=5",
        headers=_bearer(s), timeout=10,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["total"] >= 1
    assert any(u.get("full_name", "").startswith("Findme_") for u in body["items"])


def test_users_list_pagination_cursor(db):
    s = _admin_session(db)
    r = requests.get(f"{API}/admin/portal/users?limit=2&cursor=0",
                     headers=_bearer(s), timeout=10)
    body = r.json()
    assert len(body["items"]) <= 2
    assert body["cursor"] == 0
    assert "next_cursor" in body


def test_user_detail_returns_barn_and_horses_summary(db):
    s = _admin_session(db)
    t = _pending_target()
    r = requests.get(
        f"{API}/admin/portal/users/{t['user']['id']}",
        headers=_bearer(s), timeout=10,
    )
    assert r.status_code == 200
    body = r.json()
    assert "user" in body
    assert "barn" in body
    assert "horses" in body and "count" in body["horses"]
    assert "recent_audit" in body
    # No sensitive keys in detail either.
    for k in ("password", "password_hash", "token"):
        assert k not in body["user"]


def test_user_detail_returns_generic_404():
    s = _signup()
    _promote_via_fixture = None  # silencer for IDE
    db = MongoClient(os.environ["MONGO_URL"])[os.environ.get("DB_NAME") or "test_database"]
    db.users.update_one({"id": s["user"]["id"]}, {"$set": {"platform_role": "platform_admin"}})
    s["token"] = establish_privileged_session(db, s["user"]["id"])  # P01-D (D-03)
    r = requests.get(
        f"{API}/admin/portal/users/does-not-exist-{uuid.uuid4().hex[:6]}",
        headers=_bearer(s), timeout=10,
    )
    assert r.status_code == 404


def test_approvals_returns_pending_users(db):
    s = _admin_session(db)
    t = _pending_target()
    r = requests.get(f"{API}/admin/portal/approvals", headers=_bearer(s), timeout=10)
    assert r.status_code == 200
    body = r.json()
    ids = [u["id"] for u in body["items"]]
    assert t["user"]["id"] in ids


# ---------------------------------------------------------------------
# Role matrix — mutation permissions
# ---------------------------------------------------------------------
@pytest.mark.parametrize("role,can_approve,can_request_info", [
    ("super_admin",       True,  True),
    ("platform_admin",    True,  True),
    ("support_admin",     False, True),
    ("billing_admin",     False, False),
    ("read_only_auditor", False, False),
])
def test_role_matrix_for_mutations(db, role, can_approve, can_request_info):
    actor = _admin_session(db, role)
    target = _pending_target()
    h = _bearer(actor)

    r_app = requests.post(
        f"{API}/admin/portal/users/{target['user']['id']}/approve",
        headers=h, json={}, timeout=10,
    )
    if can_approve:
        assert r_app.status_code == 200, f"{role} should approve: got {r_app.status_code}"
    else:
        assert r_app.status_code == 403, f"{role} should be denied approve: got {r_app.status_code}"

    # Fresh target for request-info (the approve above may have flipped status).
    t2 = _pending_target()
    r_info = requests.post(
        f"{API}/admin/portal/users/{t2['user']['id']}/request-info",
        headers=h, json={"review_note": "Please verify trainer cert."},
        timeout=10,
    )
    if can_request_info:
        assert r_info.status_code == 200, f"{role} should request-info: got {r_info.status_code}"
    else:
        assert r_info.status_code == 403, f"{role} should be denied request-info: got {r_info.status_code}"


# ---------------------------------------------------------------------
# Mutation business rules
# ---------------------------------------------------------------------
def test_cannot_act_on_own_account(db):
    actor = _admin_session(db, "platform_admin")
    h = _bearer(actor)
    for action in ("approve", "reject", "suspend", "reactivate", "request-info"):
        body = {"review_note": "test"} if action in ("reject", "request-info") else {}
        r = requests.post(
            f"{API}/admin/portal/users/{actor['user']['id']}/{action}",
            headers=h, json=body, timeout=10,
        )
        assert r.status_code == 403, f"Self-action {action} should be 403"


def test_platform_admin_cannot_mutate_super_admin_target(db):
    actor = _admin_session(db, "platform_admin")
    target = _pending_target()
    _promote(db, target["user"]["id"], "super_admin")

    for action in ("approve", "reject", "suspend"):
        body = {"review_note": "test"} if action == "reject" else {}
        r = requests.post(
            f"{API}/admin/portal/users/{target['user']['id']}/{action}",
            headers=_bearer(actor), json=body, timeout=10,
        )
        assert r.status_code == 403, f"platform_admin should not {action} super_admin"


def test_super_admin_can_mutate_super_admin_target(db):
    actor = _admin_session(db, "super_admin")
    target = _pending_target()
    _promote(db, target["user"]["id"], "super_admin")
    r = requests.post(
        f"{API}/admin/portal/users/{target['user']['id']}/suspend",
        headers=_bearer(actor), json={}, timeout=10,
    )
    # super_admin acting on another super_admin is allowed.
    assert r.status_code == 200


def test_approve_idempotent(db):
    actor = _admin_session(db, "platform_admin")
    target = _pending_target()
    h = _bearer(actor)
    r1 = requests.post(
        f"{API}/admin/portal/users/{target['user']['id']}/approve",
        headers=h, json={}, timeout=10,
    )
    assert r1.status_code == 200
    assert r1.json().get("role_status") == "active"
    # Second approve should no-op.
    r2 = requests.post(
        f"{API}/admin/portal/users/{target['user']['id']}/approve",
        headers=h, json={}, timeout=10,
    )
    assert r2.status_code == 200
    assert r2.json().get("_noop") is True


def test_reject_idempotent_and_stores_note(db):
    actor = _admin_session(db, "platform_admin")
    target = _pending_target()
    h = _bearer(actor)
    note = "Application missing trainer certification."
    r1 = requests.post(
        f"{API}/admin/portal/users/{target['user']['id']}/reject",
        headers=h, json={"review_note": note}, timeout=10,
    )
    assert r1.status_code == 200
    body = r1.json()
    assert body.get("role_status") == "rejected"
    assert body.get("review_note") == note
    # Second reject is a no-op.
    r2 = requests.post(
        f"{API}/admin/portal/users/{target['user']['id']}/reject",
        headers=h, json={"review_note": note}, timeout=10,
    )
    assert r2.json().get("_noop") is True


def test_suspend_then_reactivate(db):
    actor = _admin_session(db, "platform_admin")
    target = _pending_target()
    h = _bearer(actor)
    s = requests.post(
        f"{API}/admin/portal/users/{target['user']['id']}/suspend",
        headers=h, json={}, timeout=10,
    )
    assert s.status_code == 200
    assert s.json().get("account_status") == "suspended"
    r = requests.post(
        f"{API}/admin/portal/users/{target['user']['id']}/reactivate",
        headers=h, json={}, timeout=10,
    )
    assert r.status_code == 200
    assert r.json().get("account_status") == "active"


def test_approve_with_barn_id_validates(db):
    actor = _admin_session(db, "platform_admin")
    target = _pending_target()
    r = requests.post(
        f"{API}/admin/portal/users/{target['user']['id']}/approve",
        headers=_bearer(actor),
        json={"barn_id": "definitely-not-a-real-barn"},
        timeout=10,
    )
    assert r.status_code == 404


def test_request_info_does_not_change_role_status(db):
    actor = _admin_session(db, "support_admin")
    target = _pending_target()
    r = requests.post(
        f"{API}/admin/portal/users/{target['user']['id']}/request-info",
        headers=_bearer(actor),
        json={"review_note": "Need additional documents."},
        timeout=10,
    )
    assert r.status_code == 200
    body = r.json()
    # Status remains pending_review — only info_requested_at is stamped.
    assert body.get("role_status") == "pending_review"
    assert body.get("info_requested_at")


def test_review_note_is_capped_at_500_chars(db):
    actor = _admin_session(db, "platform_admin")
    target = _pending_target()
    long_note = "x" * 1000
    r = requests.post(
        f"{API}/admin/portal/users/{target['user']['id']}/reject",
        headers=_bearer(actor), json={"review_note": long_note}, timeout=10,
    )
    # Pydantic max_length rejects with 422; either 422 OR truncation
    # (we use Field max_length so 422 is the contract).
    assert r.status_code in (200, 422)
    if r.status_code == 200:
        assert len(r.json().get("review_note") or "") <= 500


# ---------------------------------------------------------------------
# Audit logging
# ---------------------------------------------------------------------
def test_each_mutation_writes_audit_log_with_before_after(db):
    actor = _admin_session(db, "platform_admin")
    target = _pending_target()
    target_id = target["user"]["id"]
    h = _bearer(actor)

    before_count = db.audit_log.count_documents({"action": "admin.user.approve"})
    requests.post(f"{API}/admin/portal/users/{target_id}/approve",
                  headers=h, json={}, timeout=10)
    after_count = db.audit_log.count_documents({"action": "admin.user.approve"})
    assert after_count == before_count + 1

    entry = db.audit_log.find_one({"action": "admin.user.approve", "resource_id": target_id},
                                  sort=[("ts", -1)])
    assert entry is not None
    meta = entry.get("metadata") or {}
    assert "before" in meta and "after" in meta
    assert meta["after"].get("role_status") == "active"
    assert meta["before"].get("role_status") == "pending_review"
    # Note-present boolean only — no raw note in audit metadata.
    assert "note_present" in meta
    # No PII beyond the masked email tail.
    assert "@" not in str(meta.get("target_email_masked") or "")


# ---------------------------------------------------------------------
# Codex round-1 (Admin-3) blocker — suspension MUST be real, not cosmetic
# ---------------------------------------------------------------------
def test_suspended_user_cannot_access_protected_endpoint_with_existing_token(db):
    """Codex blocker: a user who was holding a valid token when an admin
    suspended them MUST lose access on the very next protected request.

    Steps:
      1. Sign up target → get a working token.
      2. Verify the target can hit /auth/me (sanity).
      3. Admin suspends the target.
      4. SAME token must now be rejected (401).
    """
    actor = _admin_session(db, "platform_admin")
    target = _pending_target()
    target_h = _bearer(target)
    me_ok = requests.get(f"{API}/auth/me", headers=target_h, timeout=10)
    assert me_ok.status_code == 200, "Target should be able to read /auth/me before suspend."

    s = requests.post(
        f"{API}/admin/portal/users/{target['user']['id']}/suspend",
        headers=_bearer(actor), json={}, timeout=10,
    )
    assert s.status_code == 200
    assert s.json().get("account_status") == "suspended"

    # Same token, immediately after suspend.
    me_blocked = requests.get(f"{API}/auth/me", headers=target_h, timeout=10)
    assert me_blocked.status_code == 401, (
        f"Suspended user with valid token should be 401, got {me_blocked.status_code}: {me_blocked.text}"
    )


def test_suspended_user_cannot_log_in(db):
    """Codex blocker: /auth/login must reject suspended accounts, even
    with correct credentials. Response is the generic 401 'Invalid
    credentials' so a probe can't distinguish suspended vs bad password.
    """
    # Sign up fresh target with a known password.
    email = f"adm3_susp_login_{uuid.uuid4().hex[:8]}@example.com"
    pw = "securepass1"
    r = requests.post(
        f"{API}/auth/signup",
        json={"email": email, "password": pw, "full_name": "Suspend Login Test",
              "role": "horse_owner", **signup_fields("horse_owner")},
        timeout=15,
    )
    assert r.status_code == 200
    target_id = r.json()["user"]["id"]

    # Sanity: login works.
    ok = requests.post(f"{API}/auth/login", json={"email": email, "password": pw}, timeout=15)
    assert ok.status_code == 200

    # Admin suspends.
    actor = _admin_session(db, "platform_admin")
    s = requests.post(
        f"{API}/admin/portal/users/{target_id}/suspend",
        headers=_bearer(actor), json={}, timeout=10,
    )
    assert s.status_code == 200

    # Login with correct creds must now 401.
    blocked = requests.post(
        f"{API}/auth/login",
        json={"email": email, "password": pw}, timeout=15,
    )
    assert blocked.status_code == 401, (
        f"Suspended user login should be 401, got {blocked.status_code}: {blocked.text}"
    )


def test_suspended_user_refresh_token_is_rejected(db):
    """Codex blocker: refresh-token flow must NOT mint a fresh session
    for a suspended user — and outstanding refresh tokens for the user
    should be revoked at suspend time (defense-in-depth)."""
    # Fresh signup → get a refresh_token from /auth/login.
    email = f"adm3_susp_refresh_{uuid.uuid4().hex[:8]}@example.com"
    pw = "securepass1"
    requests.post(
        f"{API}/auth/signup",
        json={"email": email, "password": pw, "full_name": "Refresh Test",
              "role": "horse_owner", **signup_fields("horse_owner")},
        timeout=15,
    )
    login = requests.post(f"{API}/auth/login",
                          json={"email": email, "password": pw}, timeout=15)
    assert login.status_code == 200
    body = login.json()
    refresh_token = body["refresh_token"]
    target_id = body["user"]["id"]

    # Suspend.
    actor = _admin_session(db, "platform_admin")
    s = requests.post(
        f"{API}/admin/portal/users/{target_id}/suspend",
        headers=_bearer(actor), json={}, timeout=10,
    )
    assert s.status_code == 200

    # The refresh-token row should have been revoked at suspend time.
    rt_row = db.refresh_tokens.find_one({"user_id": target_id})
    if rt_row is not None:
        # If the collection exists, the row must be revoked.
        assert rt_row.get("revoked_at") is not None, (
            "Suspend must revoke outstanding refresh tokens (defense-in-depth)."
        )

    # /auth/refresh with the (revoked + suspended-owner) token → 401.
    rsp = requests.post(f"{API}/auth/refresh",
                        json={"refresh_token": refresh_token}, timeout=10)
    assert rsp.status_code == 401, (
        f"Suspended user refresh should be 401, got {rsp.status_code}: {rsp.text}"
    )


def test_reactivate_restores_login_and_protected_access(db):
    """Codex blocker: reactivate must fully restore access — both
    /auth/login AND a brand-new protected request via the fresh token."""
    email = f"adm3_react_{uuid.uuid4().hex[:8]}@example.com"
    pw = "securepass1"
    requests.post(
        f"{API}/auth/signup",
        json={"email": email, "password": pw, "full_name": "React Test",
              "role": "horse_owner", **signup_fields("horse_owner")},
        timeout=15,
    )
    login1 = requests.post(f"{API}/auth/login",
                            json={"email": email, "password": pw}, timeout=15).json()
    target_id = login1["user"]["id"]

    actor = _admin_session(db, "platform_admin")
    h = _bearer(actor)

    # Suspend → confirm login blocked.
    requests.post(f"{API}/admin/portal/users/{target_id}/suspend",
                  headers=h, json={}, timeout=10)
    blocked = requests.post(f"{API}/auth/login",
                            json={"email": email, "password": pw}, timeout=15)
    assert blocked.status_code == 401

    # Reactivate → login should succeed and the fresh token must work.
    re = requests.post(f"{API}/admin/portal/users/{target_id}/reactivate",
                       headers=h, json={}, timeout=10)
    assert re.status_code == 200
    assert re.json().get("account_status") == "active"

    login2 = requests.post(f"{API}/auth/login",
                           json={"email": email, "password": pw}, timeout=15)
    assert login2.status_code == 200
    new_token = login2.json()["token"]

    me = requests.get(f"{API}/auth/me",
                      headers={"Authorization": f"Bearer {new_token}"}, timeout=10)
    assert me.status_code == 200


def test_suspend_response_is_generic_for_existing_token(db):
    """The /auth/me 401 response for a suspended token must not disclose
    'suspended' / 'banned' / 'disabled' specifically — generic only."""
    actor = _admin_session(db, "platform_admin")
    target = _pending_target()
    requests.post(f"{API}/admin/portal/users/{target['user']['id']}/suspend",
                  headers=_bearer(actor), json={}, timeout=10)
    rsp = requests.get(f"{API}/auth/me", headers=_bearer(target), timeout=10)
    assert rsp.status_code == 401
    body_text = (rsp.text or "").lower()
    for leaked in ("suspended", "banned", "disabled", "blocked"):
        assert leaked not in body_text, (
            f"401 response leaked status keyword '{leaked}': {body_text!r}"
        )


def test_suspended_user_blocked_on_shared_core_auth_product_endpoint(db):
    """Codex round-2 (Admin-3) blocker: the previous fix only patched
    `routes/auth.py::make_current_user_dependency`, which `/auth/me`
    uses. The MAIN app routers (horses, owners, schedules, etc.) all
    receive the SHARED `core/auth.py::get_current_user` dependency from
    server.py. This regression confirms the suspension gate now sits in
    the shared core dependency by testing against `/api/horses` (a
    normal product endpoint that the auth router does NOT own).
    """
    target = _pending_target()
    target_h = _bearer(target)

    # Sanity: fresh user reaches /api/horses (200, not 401).
    pre = requests.get(f"{API}/horses", headers=target_h, timeout=10)
    assert pre.status_code == 200, (
        f"Pre-suspend /api/horses should be 200, got {pre.status_code}"
    )

    # Admin suspends.
    actor = _admin_session(db, "platform_admin")
    s = requests.post(
        f"{API}/admin/portal/users/{target['user']['id']}/suspend",
        headers=_bearer(actor), json={}, timeout=10,
    )
    assert s.status_code == 200

    # SAME token, immediately after suspend, on a SHARED-dependency
    # product endpoint (NOT /auth/me).
    blocked = requests.get(f"{API}/horses", headers=target_h, timeout=10)
    assert blocked.status_code == 401, (
        f"Suspended user on /api/horses should be 401, got {blocked.status_code}: {blocked.text}"
    )
    # Response stays generic (no status keyword leak).
    body_text = (blocked.text or "").lower()
    for leaked in ("suspended", "banned", "disabled", "blocked"):
        assert leaked not in body_text


def test_idempotent_mutation_does_NOT_double_audit(db):
    """A no-op re-approve must not create a second audit entry."""
    actor = _admin_session(db, "platform_admin")
    target = _pending_target()
    target_id = target["user"]["id"]
    h = _bearer(actor)
    requests.post(f"{API}/admin/portal/users/{target_id}/approve",
                  headers=h, json={}, timeout=10)
    before = db.audit_log.count_documents({"action": "admin.user.approve",
                                            "resource_id": target_id})
    requests.post(f"{API}/admin/portal/users/{target_id}/approve",
                  headers=h, json={}, timeout=10)
    after = db.audit_log.count_documents({"action": "admin.user.approve",
                                           "resource_id": target_id})
    assert after == before, "Idempotent no-op must not double-audit."

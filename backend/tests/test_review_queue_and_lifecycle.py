"""tests/test_review_queue_and_lifecycle.py — Phase 14 backend coverage.

Covers:
- Admin review-queue: list pending, approve, reject (soft, with reason),
  history endpoint, 403 for non-admins, 404 for missing user, 409 for
  already-decided.
- Sign-up never starts a no-card trial (lead, 12 Nov 2026): a legacy paid tier
  is refused (422) and nothing is stored as trialing.
- /membership/start-trial is retired (lead, 12 Nov 2026): it answers 410 and
  writes nothing (in-process coverage: tests/test_no_card_trial_retired.py).
- /membership/cancel is retired (lead, 13 Nov 2026): it answers 410 and writes
  nothing (in-process coverage: tests/test_no_card_trial_retired.py).
"""
from __future__ import annotations

import os
import pathlib
import time

import requests
from _signup_fixtures import signup_fields  # noqa: E402


def _base_url():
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


def _signup(role: str, *, tier: str | None = None):
    p = {
        "email": f"r14_{role}_{time.time_ns()}@test.com",
        "password": "phase14pass",
        "full_name": f"P14 {role}",
        "role": role,
        **signup_fields(role),
    }
    if tier:
        p["tier"] = tier
    r = requests.post(f"{API}/auth/signup", json=p, timeout=15)
    assert r.status_code == 200, r.text
    return r.json()


def _held(role: str):
    """A sign-up held for review. No public sign-up is held since the founder's
    decision of 12 Nov 2026, so the hold is written to the user row, which is
    how an account held before that decision carries it."""
    out = _signup(role)
    from pymongo import MongoClient
    client = MongoClient(os.environ["MONGO_URL"])
    try:
        written = client[os.environ.get("DB_NAME") or "test_database"].users.update_one(
            {"id": out["user"]["id"]}, {"$set": {"role_status": "pending_review"}})
    finally:
        client.close()
    # A write that matched nothing would leave an active account under every test built on this one.
    assert written.matched_count == 1, "the signed-up user row was not found, so no hold was written"
    out["user"]["role_status"] = "pending_review"
    return out


def _admin_session():
    """Promote a fresh marketplace owner to admin and return its session.

    Uses a sync pymongo client (not motor) so we can mutate the user record
    without fighting motor's per-call event loop.
    """
    out = _signup("horse_owner")
    uid = out["user"]["id"]
    from pymongo import MongoClient
    mongo_url = os.environ["MONGO_URL"]
    db_name = os.environ.get("DB_NAME") or "test_database"
    client = MongoClient(mongo_url)
    client[db_name].users.update_one({"id": uid}, {"$set": {"role": "admin"}})
    client.close()
    r = requests.post(f"{API}/auth/login",
                      json={"email": out["user"]["email"], "password": "phase14pass"}, timeout=15)
    assert r.status_code == 200, r.text
    return r.json()["token"], uid


# ---------- Admin review queue ----------

def test_review_queue_lists_pending_user():
    trainer = _held("trainer")
    tid = trainer["user"]["id"]
    admin_tok, _ = _admin_session()
    r = requests.get(f"{API}/admin/review-queue", headers={"Authorization": f"Bearer {admin_tok}"}, timeout=15)
    assert r.status_code == 200, r.text
    ids = [u["id"] for u in r.json()["items"]]
    assert tid in ids


def test_review_queue_forbidden_to_owners():
    owner = _signup("horse_owner")
    r = requests.get(f"{API}/admin/review-queue",
                     headers={"Authorization": f"Bearer {owner['token']}"}, timeout=15)
    assert r.status_code == 403


def test_review_queue_approve_flow():
    trainer = _held("trainer")
    tid = trainer["user"]["id"]
    admin_tok, _ = _admin_session()
    h = {"Authorization": f"Bearer {admin_tok}"}
    r = requests.post(f"{API}/admin/review-queue/{tid}/approve", headers=h, timeout=15)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["role_status"] == "active"   # FF-42-R002: as the portal's approve stores it
    assert body.get("review_decided_at")
    # Repeat approve should 409.
    r2 = requests.post(f"{API}/admin/review-queue/{tid}/approve", headers=h, timeout=15)
    assert r2.status_code == 409


def test_review_queue_reject_with_reason():
    barn = _held("barn_owner")
    bid = barn["user"]["id"]
    admin_tok, _ = _admin_session()
    h = {"Authorization": f"Bearer {admin_tok}"}
    r = requests.post(f"{API}/admin/review-queue/{bid}/reject",
                      json={"reason": "Insufficient credentials"}, headers=h, timeout=15)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["role_status"] == "rejected"
    assert body["review_rejection_reason"] == "Insufficient credentials"
    # Soft reject — user still exists.
    me = requests.get(f"{API}/auth/me",
                      headers={"Authorization": f"Bearer {barn['token']}"}, timeout=15)
    assert me.status_code == 200
    assert me.json()["role_status"] == "rejected"


def test_review_queue_404_for_unknown_user():
    admin_tok, _ = _admin_session()
    h = {"Authorization": f"Bearer {admin_tok}"}
    r = requests.post(f"{API}/admin/review-queue/nope-nope/approve", headers=h, timeout=15)
    assert r.status_code == 404


def test_review_queue_history_lists_decisions():
    # Create a fresh rejected user so history is non-empty.
    trainer = _held("trainer")
    tid = trainer["user"]["id"]
    admin_tok, _ = _admin_session()
    h = {"Authorization": f"Bearer {admin_tok}"}
    requests.post(f"{API}/admin/review-queue/{tid}/reject",
                  json={"reason": "test"}, headers=h, timeout=15)
    r = requests.get(f"{API}/admin/review-queue/history", headers=h, timeout=15)
    assert r.status_code == 200
    ids = [u["id"] for u in r.json()["items"]]
    assert tid in ids


# ---------- 7-day trial ----------

def test_legacy_paid_tier_signup_is_refused():
    for role in ("horse_owner", "trainer", "service_provider"):
        p = {
            "email": f"r14_{role}_{time.time_ns()}@test.com",
            "password": "testpass123",
            "full_name": f"R14 {role}",
            "role": role,
            "tier": "owner_rider",
            **signup_fields(role),
        }
        r = requests.post(f"{API}/auth/signup", json=p, timeout=15)
        assert r.status_code == 422, r.text


def test_free_tier_signup_no_trial():
    out = _signup("horse_owner")  # default tier=free
    u = out["user"]
    assert u["subscription_status"] == "free"
    assert u.get("trial_expires_at") in (None, "")
    assert u.get("trial_used") is False


def test_start_trial_is_retired():
    # Free signup → /start-trial answers 410 and the account stays as it was.
    out = _signup("horse_owner")
    h = {"Authorization": f"Bearer {out['token']}"}
    for tier in ("owner_rider", "barn_facility"):
        r = requests.post(f"{API}/membership/start-trial",
                          json={"tier": tier, "origin_url": BASE}, headers=h, timeout=15)
        assert r.status_code == 410, r.text
        assert r.json()["detail"]["successor"] == "/api/subscriptions/checkout"
    me = requests.get(f"{API}/auth/me", headers=h, timeout=15).json()
    assert me["subscription_status"] == out["user"]["subscription_status"]
    assert me.get("trial_used") in (False, None)


def test_start_trial_is_retired_for_the_free_tier_too():
    out = _signup("horse_owner")
    h = {"Authorization": f"Bearer {out['token']}"}
    r = requests.post(f"{API}/membership/start-trial",
                      json={"tier": "free", "origin_url": BASE}, headers=h, timeout=15)
    assert r.status_code == 410


# ---------- retired billing lifecycle ----------

def test_cancel_membership_is_retired():
    out = _signup("horse_owner")
    h = {"Authorization": f"Bearer {out['token']}"}
    r = requests.post(f"{API}/membership/cancel", headers=h, timeout=15)
    assert r.status_code == 410, r.text
    assert r.json()["detail"]["successor"] == "/api/subscriptions/customer-portal"
    me = requests.get(f"{API}/auth/me", headers=h, timeout=15).json()
    assert me["subscription_status"] == out["user"]["subscription_status"]

"""tests/test_marketplace_signup.py — public marketplace signup + Stripe flow.

Tightly scoped to the new /auth/signup endpoint and /membership/* routes.
Does NOT touch /auth/register (Security Patch 2E still owns that).
"""
from __future__ import annotations

import os
import pathlib
import time

import requests
from _signup_fixtures import presented_versions, signup_fields  # noqa: E402
from core import paywall_gate  # noqa: E402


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


def _payload(role: str, *, tier: str | None = None, profile: dict | None = None):
    return {
        "email": f"mkt_{role}_{time.time_ns()}@test.com",
        "password": "marketpass1",
        "full_name": f"Mkt {role}",
        "role": role,
        "location": "Lexington, KY",
        # A public sign-up in a role the paywall gate covers is refused on "free" (core/paywall_gate
        # .refuses_signup_tier): horse owners always, barn owners and trainers where PAYWALL_GATE_ROLES names them. The
        # role's own default plan is accepted whether or not the gate covers it; other roles keep "free".
        "tier": tier or paywall_gate.DEFAULT_PLANS.get(role, "free"),
        **signup_fields(role),
        "profile": {**signup_fields(role)["profile"], **(profile or {})},
    }


def test_tier_catalog_public():
    r = requests.get(f"{API}/membership/tiers", timeout=10)
    assert r.status_code == 200, r.text
    tiers = {t["id"]: t for t in r.json()}
    assert {"free", "owner_rider", "trainer_provider", "barn_facility"} <= set(tiers)
    assert tiers["free"]["amount"] == 0.0
    assert tiers["owner_rider"]["amount"] == 15.0
    assert tiers["trainer_provider"]["amount"] == 49.0
    assert tiers["barn_facility"]["amount"] == 149.0


def test_signup_horse_owner_active():
    r = requests.post(f"{API}/auth/signup", json=_payload("horse_owner"), timeout=15)
    assert r.status_code == 200, r.text
    body = r.json()
    u = body["user"]
    assert u["role"] == "horse_owner"
    assert u["role_status"] == "active"
    assert body.get("token")  # session issued under default enforce=off


def test_signup_rider_active():
    r = requests.post(f"{API}/auth/signup", json=_payload("rider"), timeout=15)
    assert r.status_code == 200, r.text
    assert r.json()["user"]["role_status"] == "active"


# Founder, 12 Nov 2026 (supersedes FD-2026-09-09-07): no public sign-up role is
# held for review. Trainers, barn owners and providers start active.
def test_signup_trainer_active_at_once():
    r = requests.post(f"{API}/auth/signup", json=_payload("trainer"), timeout=15)
    assert r.status_code == 200, r.text
    assert r.json()["user"]["role_status"] == "active"


def test_signup_barn_owner_active_at_once():
    r = requests.post(f"{API}/auth/signup", json=_payload("barn_owner"), timeout=15)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["user"]["role_status"] == "active"
    assert body.get("token")


def test_signup_service_provider_active_at_once():
    r = requests.post(f"{API}/auth/signup", json=_payload("service_provider"), timeout=15)
    assert r.status_code == 200, r.text
    assert r.json()["user"]["role_status"] == "active"


def test_signup_rejects_unknown_role():
    p = _payload("rider")
    p["role"] = "admin"  # NOT in marketplace whitelist
    r = requests.post(f"{API}/auth/signup", json=p, timeout=15)
    assert r.status_code == 400, r.text


def test_signup_rejects_short_password():
    p = _payload("rider")
    p["password"] = "short"
    r = requests.post(f"{API}/auth/signup", json=p, timeout=15)
    assert r.status_code == 400, r.text


def test_signup_rejects_duplicate_email():
    p = _payload("rider")
    a = requests.post(f"{API}/auth/signup", json=p, timeout=15)
    assert a.status_code == 200
    b = requests.post(f"{API}/auth/signup", json=p, timeout=15)
    assert b.status_code == 400, b.text


def test_register_endpoint_still_role_locked():
    """Security Patch 2E invariant: /auth/register must NOT honor a privileged role."""
    payload = {
        "email": f"locked_{time.time_ns()}@test.com",
        "password": "lockedpass1",
        "full_name": "Locked",
        "role": "admin",
    }
    r = requests.post(f"{API}/auth/register", json={**presented_versions(), **payload, "accept_terms": True, "accept_privacy": True}, timeout=15)
    assert r.status_code == 200, r.text
    assert r.json()["user"]["role"] == "horse_owner"  # forced


def test_checkout_free_flips_subscription_status():
    """Phase 15.G: legacy /api/membership/checkout returns 410 Gone.
    Free-tier finalize now flows through /api/subscriptions/checkout —
    covered by tests/test_subscriptions_15g.py.
    """
    p = _payload("horse_owner", tier="individual_owner")   # the gated owner plan; "free" is refused
    r = requests.post(f"{API}/auth/signup", json=p, timeout=15)
    assert r.status_code == 200
    token = r.json()["token"]
    h = {"Authorization": f"Bearer {token}"}
    r2 = requests.post(
        f"{API}/membership/checkout",
        json={"tier": "free", "origin_url": BASE},
        headers=h, timeout=15,
    )
    assert r2.status_code == 410


def test_checkout_paid_returns_stripe_url():
    """Phase 15.G: legacy /api/membership/checkout returns 410 Gone.
    Paid checkout now flows through /api/subscriptions/checkout.
    """
    p = _payload("horse_owner", tier="individual_owner")   # the gated owner plan; "free" is refused
    r = requests.post(f"{API}/auth/signup", json=p, timeout=15)
    assert r.status_code == 200
    token = r.json()["token"]
    h = {"Authorization": f"Bearer {token}"}
    r2 = requests.post(
        f"{API}/membership/checkout",
        json={"tier": "owner_rider", "origin_url": BASE},
        headers=h, timeout=20,
    )
    assert r2.status_code == 410


def test_checkout_rejects_invalid_tier():
    """Phase 15.G: the 410 sunset applies uniformly — invalid tier
    validation has been moved to /api/subscriptions/checkout (covered
    elsewhere).
    """
    p = _payload("rider")
    r = requests.post(f"{API}/auth/signup", json=p, timeout=15)
    token = r.json()["token"]
    h = {"Authorization": f"Bearer {token}"}
    bad = requests.post(
        f"{API}/membership/checkout",
        json={"tier": "platinum", "origin_url": BASE},
        headers=h, timeout=10,
    )
    assert bad.status_code == 410


def test_checkout_status_blocks_other_users_session():
    """Phase 15.G: per-user scoping on the status endpoint still applies
    for sessions created BEFORE the sunset. The new system uses Stripe
    Customer Portal for session management. This test now asserts the
    create endpoint is 410 — cross-user status scoping is still enforced
    by the route handler but cannot be exercised end-to-end here.
    """
    a = requests.post(f"{API}/auth/signup", json=_payload("horse_owner"), timeout=15).json()
    ha = {"Authorization": f"Bearer {a['token']}"}
    co = requests.post(
        f"{API}/membership/checkout",
        json={"tier": "owner_rider", "origin_url": BASE},
        headers=ha, timeout=15,
    )
    assert co.status_code == 410

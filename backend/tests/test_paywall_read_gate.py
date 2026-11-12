"""Payment before access, for the routers mounted without the facility gate (lead, 12 Nov 2026; founder, 10 Nov 2026:
"we need to collect payment info before access is granted"). A self-serve horse owner on a paid owner plan who has not
paid gets 402 payment_required on their horses, dashboard, pulse, horse moves, owner intake, timeline and the owner's
provider and trainer bills and packages. Auth, billing and subscriptions, account export, barn search and join
requests stay open. Nobody else changes: a paid-once owner in dunning, invited owners, limited trials, barn staff,
trainers and providers read as before, anonymous webhooks are untouched, and PAYWALL_GATE_DISABLED=1 opens everything.
The real app over a real MongoDB; synthetic people only.
"""
from __future__ import annotations

import uuid

import pytest

from _signup_fixtures import signup_fields
from core import paywall_gate as gate
from core.auth import create_token, hash_pwd
from core.billing_workspace import personal_workspace_id

GATED = [
    "/api/horses",
    "/api/horses/member-sharing",
    "/api/horses/h_probe/member-sharing",
    "/api/horses/h_probe",
    "/api/horses/h_probe/timeline",
    "/api/dashboard/summary",
    "/api/pulse/today",
    "/api/horse-moves",
    "/api/owner-intake/profile",
    "/api/provider-invoices",
    "/api/trainer-packages",
    "/api/trainer-package-purchases",
]
OPEN = [
    "/api/auth/me",
    "/api/billing/plans",
    "/api/account/export",
    "/api/account/context",
    "/api/barn-access",
]


def _signup(client, *, tier="individual_owner", **extra):
    body = {"email": f"rg_{uuid.uuid4().hex[:10]}@example.com", "password": "securepass1", "full_name": "Pat Payer",
            "role": "horse_owner", **signup_fields("horse_owner"), **extra}
    if tier is not None:
        body["tier"] = tier
    r = client.post("/api/auth/signup", json=body)
    assert r.status_code == 200, r.text
    b = r.json()
    return b["user"], {"Authorization": f"Bearer {b['token']}"}


def _staff(db, role):
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"
    db.barns.insert_one({"id": barn_id, "name": "Synthetic Barn", "status": "active"})
    uid = f"{role}_{uuid.uuid4().hex[:8]}"
    db.users.insert_one({"id": uid, "email": f"{uid}@example.com", "full_name": f"Synthetic {role}", "role": role,
                         "barn_id": barn_id, "password_hash": hash_pwd("securepass1"), "email_verified": True})
    return {"Authorization": f"Bearer {create_token(uid, role, barn_id)}"}


@pytest.fixture
def gate_on(monkeypatch):
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)


def test_an_owner_who_has_not_paid_is_refused_their_product_reads(client, isolated_app_database, gate_on):
    _, headers = _signup(client)
    for path in GATED:
        r = client.get(path, headers=headers)
        assert r.status_code == 402, (path, r.status_code, r.text)
        assert r.json()["detail"]["code"] == "payment_required", path


def test_auth_billing_export_and_barn_search_stay_open(client, isolated_app_database, gate_on):
    _, headers = _signup(client)
    for path in OPEN:
        assert client.get(path, headers=headers).status_code == 200, path
    assert client.get("/api/subscriptions/me", headers=headers).status_code != 402


def test_a_paid_once_owner_in_dunning_still_reads(client, isolated_app_database, gate_on):
    """The dunning carve-out: a workspace once charged keeps its data after its plan lapses."""
    db = isolated_app_database
    user, headers = _signup(client)
    workspace = personal_workspace_id(user)
    sid = f"sub_{uuid.uuid4().hex[:8]}"
    db.subscriptions.insert_one({"id": sid, "barn_id": workspace, "status": "canceled",
                                 "plan_tier_code": "individual_owner", "stripe_subscription_id": f"sub_stripe_{sid}"})
    db.barns.update_one({"id": workspace}, {"$set": {"id": workspace, "subscription_id": None,
                                                     "last_inactive_subscription_id": sid}}, upsert=True)
    invoice = f"in_{uuid.uuid4().hex[:6]}"
    db.payments.insert_one({"id": invoice, "stripe_payment_intent_id": f"pi_{invoice}", "barn_id": workspace,
                            "status": "succeeded", "amount_cents": 1500, "subscription_id": "sub_stripe_old",
                            "stripe_invoice_id": invoice})
    for path in ("/api/horses", "/api/dashboard/summary", "/api/pulse/today"):
        assert client.get(path, headers=headers).status_code != 402, path


def test_an_owner_with_a_plan_in_force_reads(client, isolated_app_database, gate_on):
    db = isolated_app_database
    user, headers = _signup(client)
    workspace = personal_workspace_id(user)
    sid = f"sub_{uuid.uuid4().hex[:8]}"
    db.subscriptions.insert_one({"id": sid, "barn_id": workspace, "status": "trialing",
                                 "plan_tier_code": "individual_owner", "stripe_subscription_id": f"sub_stripe_{sid}"})
    db.barns.update_one({"id": workspace}, {"$set": {"id": workspace, "subscription_id": sid}}, upsert=True)
    for path in GATED:
        assert client.get(path, headers=headers).status_code != 402, path


@pytest.mark.parametrize("who", ["limited_trial", "barn_manager", "trainer", "service_provider"])
def test_nobody_else_is_refused(client, isolated_app_database, gate_on, who):
    db = isolated_app_database
    if who == "limited_trial":
        r = client.post("/api/auth/signup", json={
            "email": f"lt_{uuid.uuid4().hex[:10]}@example.com", "password": "securepass1", "full_name": "Lee Looker",
            "phone": "555-0100", "country": "US", "state": "KY", "accept_terms": True, "accept_privacy": True,
            "profile_type": "prospective_horse_owner", "profile": {"ownership_interest": "A schoolmaster"}})
        assert r.status_code == 200, r.text
        headers = {"Authorization": f"Bearer {r.json()['token']}"}
    else:
        headers = _staff(db, who)
    for path in GATED:
        assert client.get(path, headers=headers).status_code != 402, (who, path)


def test_an_invited_owner_on_the_free_plan_is_not_refused(client, isolated_app_database, gate_on):
    """Only a self-serve owner on a paid owner plan is gated; an owner a barn invites is on the free plan."""
    db = isolated_app_database
    user, headers = _signup(client)
    db.users.update_one({"id": user["id"]}, {"$set": {"signup_source": "invite", "subscription_plan_code": "free",
                                                      "membership_tier": "free"}})
    for path in GATED:
        assert client.get(path, headers=headers).status_code != 402, path


def test_the_off_switch_opens_everything(client, isolated_app_database, monkeypatch):
    _, headers = _signup(client)
    monkeypatch.setenv(gate.DISABLE_ENV, "1")
    for path in GATED:
        assert client.get(path, headers=headers).status_code != 402, path


@pytest.mark.parametrize("path", ["/api/webhook/stripe-provider-payments", "/api/webhook/stripe-trainer-packages"])
def test_anonymous_webhooks_on_the_gated_routers_are_untouched(client, isolated_app_database, gate_on, path):
    r = client.post(path, content=b"{}", headers={"Content-Type": "application/json"})
    assert r.status_code != 402, r.text

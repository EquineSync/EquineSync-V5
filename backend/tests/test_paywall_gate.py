"""Payment before access for a self-serve horse owner (founder, 10 Nov 2026: "we need to collect payment info before
access is granted"; core/paywall_gate.py).

A horse owner who signs up on the public page onto a paid owner plan reaches the product API only once their own
workspace has had a paid plan in force (active, trialing or past due; never "free"), read from subscriptions, never
the user row. A workspace whose paid plan has since lapsed falls through to the dunning rules. Every other account type
is untouched. PAYWALL_GATE_DISABLED=1 turns the gate off. The real app over a real MongoDB; synthetic people only.
"""
from __future__ import annotations

import uuid

import pytest

from _signup_fixtures import signup_fields
from core import paywall_gate as gate
from core.billing_workspace import personal_workspace_id

PRODUCT = "/api/delegations"      # a GET on a product router mounted behind require_active_facility


def _signup_response(client, role="horse_owner", tier="individual_owner", **extra):
    email = f"paywall_{uuid.uuid4().hex[:10]}@example.com"
    body = {"email": email, "password": "securepass1", "full_name": "Pat Payer", "role": role,
            **signup_fields(role), **extra}
    if tier is not None:
        body["tier"] = tier
    return client.post("/api/auth/signup", json=body)


def _signup(client, role="horse_owner", tier="individual_owner", **extra):
    r = _signup_response(client, role=role, tier=tier, **extra)
    assert r.status_code == 200, r.text
    body = r.json()
    return body["user"], {"Authorization": f"Bearer {body['token']}"}


def _paid(db, user, status="trialing", plan="individual_owner", pointer=True):
    """A subscription row on the owner's workspace. pointer=False is how the webhooks leave an ended one
    (_mirror_inactive_subscription_to_barn): the barn's pointer cleared, the row kept as the last inactive one."""
    workspace = personal_workspace_id(user)
    sub_id = f"sub_{uuid.uuid4().hex[:8]}"
    db.subscriptions.insert_one({"id": sub_id, "barn_id": workspace, "status": status, "plan_tier_code": plan,
                                 "stripe_subscription_id": f"sub_stripe_{sub_id}"})
    fields = {"id": workspace, "subscription_id": sub_id} if pointer else {
        "id": workspace, "subscription_id": None, "last_inactive_subscription_id": sub_id}
    db.barns.update_one({"id": workspace}, {"$set": fields}, upsert=True)


# --- who the gate applies to (pure) -------------------------------------------------------------------------------

def _owner(**over):
    base = {"id": "u-pay", "role": "horse_owner", "signup_source": "marketplace", "workspace": "private",
            "subscription_plan_code": "individual_owner"}
    base.update(over)
    base.setdefault("barn_id", personal_workspace_id(base))
    return base


@pytest.mark.parametrize("user,applies", [
    (_owner(), True),
    (_owner(subscription_plan_code="private_owner_plus"), True),
    (_owner(subscription_plan_code="free"), False),                          # older or no-plan sign-ups
    (_owner(role="barn_owner", subscription_plan_code="starter_barn"), False),
    (_owner(role="trainer", subscription_plan_code="trainer_no_lesson"), False),
    (_owner(role="service_provider", subscription_plan_code="service_provider_premium"), False),
    (_owner(role="parent"), False),
    (_owner(role="rider"), False),
    (_owner(signup_source="invite"), False),                                 # invited by a barn
    (_owner(signup_source=None), False),                                     # legacy accounts
    (_owner(workspace=None), False),
    (_owner(barn_id="barn-joined"), False),                                  # joined a barn
    (_owner(enrollment_path="limited_trial_prospective_owner"), False),      # limited trial
    (None, False),
], ids=["owner", "owner_plus", "free_plan", "barn_owner", "trainer", "provider", "parent", "rider", "invited",
        "legacy", "no_workspace", "joined_a_barn", "limited_trial", "none"])
def test_who_the_gate_applies_to(user, applies, monkeypatch):
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)
    assert gate.applies_to(user) is applies


def test_the_off_switch_turns_the_gate_off(monkeypatch):
    monkeypatch.setenv(gate.DISABLE_ENV, "1")
    assert gate.applies_to(_owner()) is False


# --- the real app ---------------------------------------------------------------------------------------------------

def test_a_self_serve_owner_who_has_not_paid_is_refused_and_told(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)
    user, headers = _signup(client)
    refused = client.get(PRODUCT, headers=headers)
    assert refused.status_code == 402 and refused.json()["detail"]["code"] == "payment_required"
    made = client.post("/api/horses", json={"name": "Hay"}, headers=headers)     # nothing can be recorded either
    assert made.status_code == 402, made.text
    me = client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200 and me.json()["payment_required"] is True
    # What they need to pay, and to leave, stays open.
    for path in ("/api/billing/plans", "/api/subscriptions/me", "/api/account/export"):
        assert client.get(path, headers=headers).status_code != 402, path


@pytest.mark.parametrize("status,plan,pointer,allowed", [
    ("trialing", "individual_owner", True, True),      # Stripe's 14-day trial, card collected
    ("active", "individual_owner", True, True),
    ("past_due", "private_owner_plus", True, True),    # a paying customer behind: dunning's business, not this gate
    ("active", "free", True, False),                   # "free" is never a self-serve choice
    ("incomplete", "individual_owner", True, False),   # the first payment never went through
    # Once paid, then ended: the webhooks clear the pointer; the owner falls through to dunning and keeps their data.
    ("canceled", "individual_owner", False, True),
    ("unpaid", "individual_owner", False, True),
    ("incomplete_expired", "individual_owner", False, False),   # ended without ever being paid
    ("canceled", "free", False, False),
], ids=["trialing", "active", "past_due", "free", "incomplete", "canceled_after_paying", "unpaid_after_paying",
        "incomplete_expired", "free_canceled"])
def test_paid_is_read_from_the_subscription(client, isolated_app_database, monkeypatch, status, plan, pointer,
                                            allowed):
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)
    user, headers = _signup(client)
    _paid(isolated_app_database, user, status=status, plan=plan, pointer=pointer)
    r = client.get(PRODUCT, headers=headers)
    assert (r.status_code != 402) is allowed, r.text
    assert client.get("/api/auth/me", headers=headers).json()["payment_required"] is (not allowed)


def test_the_user_row_never_decides(client, isolated_app_database, monkeypatch):
    """A user row saying "active" (or the legacy no-card "trialing") opens nothing without a paid subscription."""
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)
    user, headers = _signup(client)
    isolated_app_database.users.update_one({"id": user["id"]}, {"$set": {"subscription_status": "active"}})
    assert client.get(PRODUCT, headers=headers).status_code == 402


def test_the_off_switch_restores_access(client, isolated_app_database, monkeypatch):
    user, headers = _signup(client)
    monkeypatch.setenv(gate.DISABLE_ENV, "1")
    assert client.get(PRODUCT, headers=headers).status_code != 402
    assert client.get("/api/auth/me", headers=headers).json()["payment_required"] is False


def test_other_self_serve_accounts_are_not_gated(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)
    # A sign-up naming no plan is recorded on "free" by the server's default and is not gated (a known limit: the
    # sign-up page always names one).
    for role, tier in (("horse_owner", None), ("trainer", "trainer_no_lesson"),
                       ("service_provider", "service_provider_premium")):
        _, headers = _signup(client, role=role, tier=tier)
        assert client.get(PRODUCT, headers=headers).status_code != 402, role
        assert client.get("/api/auth/me", headers=headers).json()["payment_required"] is False, role


# --- the ways out of the gate are closed --------------------------------------------------------------------------

@pytest.mark.parametrize("tier", ["free", "service_provider_free"])
def test_a_self_serve_owner_cannot_sign_up_on_a_free_plan(client, isolated_app_database, monkeypatch, tier):
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)
    r = _signup_response(client, tier=tier)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "plan_required", r.text


def test_the_free_plan_refusal_spares_limited_trials_and_other_roles_and_turns_off(monkeypatch):
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)
    assert gate.refuses_free_signup("horse_owner", "free", None) is True
    assert gate.refuses_free_signup("horse_owner", "individual_owner", None) is False
    assert gate.refuses_free_signup("horse_owner", "free", "limited_trial_prospective_owner") is False
    assert gate.refuses_free_signup("service_provider", "service_provider_free", None) is False
    monkeypatch.setenv(gate.DISABLE_ENV, "1")
    assert gate.refuses_free_signup("horse_owner", "free", None) is False


def test_the_off_switch_allows_a_free_plan_sign_up(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv(gate.DISABLE_ENV, "1")
    assert _signup_response(client, tier="free").status_code == 200


def test_creating_a_barn_does_not_open_the_gate(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)
    user, headers = _signup(client)
    made = client.post("/api/barn-access/create", json={"name": "Escape Stables", "facility_type": "boarding"},
                       headers=headers)
    assert made.status_code == 402 and made.json()["detail"]["code"] == "payment_required", made.text
    me = client.get("/api/auth/me", headers=headers).json()
    assert me["role"] == "horse_owner" and me["payment_required"] is True
    # Once paid, the same owner may create one.
    _paid(isolated_app_database, user)
    assert client.post("/api/barn-access/create", json={"name": "Paid Stables", "facility_type": "boarding"},
                       headers=headers).status_code == 201

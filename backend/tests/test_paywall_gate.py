"""Payment before access for a self-serve horse owner (founder, 10 Nov 2026: "we need to collect payment info before
access is granted"; core/paywall_gate.py).

A horse owner who signs up on the public page onto a paid owner plan reaches the product API only once their own
workspace has a paid plan in force (active, trialing or past due; never "free"), read from subscriptions, never the
user row. Once that ends, only a workspace that was actually charged (or comped) falls through to the dunning rules. Every other account type
is untouched. PAYWALL_GATE_DISABLED=1 turns the gate off. The real app over a real MongoDB; synthetic people only.
"""
from __future__ import annotations

import uuid
from urllib.parse import parse_qs, urlparse

import pytest

from _signup_fixtures import signup_fields
from core import paywall_gate as gate
from core.auth import create_token, hash_pwd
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
    (_owner(platform_role="billing_admin"), False),                         # platform staff, session or not
    (_owner(platform_role=" Super_Admin "), False),
    (_owner(platform_role="hacker"), True),                                  # an unknown role is no exemption
    (None, False),
], ids=["owner", "owner_plus", "free_plan", "barn_owner", "trainer", "provider", "parent", "rider", "invited",
        "legacy", "no_workspace", "joined_a_barn", "limited_trial", "platform_staff", "platform_staff_spaced",
        "unknown_platform_role", "none"])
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


def test_platform_staff_without_a_privileged_session_get_that_refusal_not_a_402(client, isolated_app_database,
                                                                                monkeypatch):
    """A platform account that began as a self-serve owner, presenting a token with no privileged session: the app
    must be told to start one (403), never sent to billing (402)."""
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)
    user, headers = _signup(client)
    isolated_app_database.users.update_one({"id": user["id"]}, {"$set": {"platform_role": "billing_admin"}})
    run = client.post("/api/admin/care-reminders/run", headers=headers)
    assert run.status_code == 403, run.text
    assert client.get(PRODUCT, headers=headers).status_code != 402
    me = client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200 and me.json()["payment_required"] is False


def _money(db, user, evidence):
    """What the webhooks record when money is collected (see core.paywall_gate._ever_paid)."""
    workspace = personal_workspace_id(user)
    if evidence == "ledger":        # invoice.paid with amount_paid > 0, or a store purchase outside a trial
        db.subscription_payment_ledger.insert_one({"_id": f"stripe:paid:in_{uuid.uuid4().hex[:8]}",
                                                   "account_id": workspace, "source": "stripe", "kind": "paid",
                                                   "amount_cents": 1500})
    elif evidence == "payment":     # db.payments, written on invoice.paid before the ledger began
        db.payments.insert_one({"id": f"pi_{uuid.uuid4().hex[:8]}", "barn_id": workspace, "status": "succeeded",
                                "amount_cents": 1500, "subscription_id": "sub_stripe_old"})
    elif evidence == "zero_payment":  # a $0 invoice (trial start) collects nothing
        db.payments.insert_one({"id": f"pi_{uuid.uuid4().hex[:8]}", "barn_id": workspace, "status": "succeeded",
                                "amount_cents": 0, "subscription_id": "sub_stripe_old"})
    elif evidence == "promo_100":   # a 100%-off first invoice: Stripe marks it paid with nothing collected
        db.subscription_invoices.insert_one({"id": f"in_{uuid.uuid4().hex[:8]}", "barn_id": workspace,
                                             "status": "paid", "amount_cents": 0})
    elif evidence == "comp":        # an EquineSync comp (core.comped_plans), since ended
        db.subscriptions.insert_one({"id": f"comp_{uuid.uuid4().hex[:8]}", "barn_id": workspace,
                                     "billing_provider": "comped", "status": "canceled",
                                     "plan_tier_code": "individual_owner"})


@pytest.mark.parametrize("status,plan,pointer,evidence,allowed", [
    ("trialing", "individual_owner", True, None, True),      # Stripe's 14-day trial, card collected
    ("active", "individual_owner", True, None, True),
    ("past_due", "private_owner_plus", True, "ledger", True),   # a paying customer behind: dunning's business
    # Stripe keeps a subscription past_due for weeks after the trial's first charge fails: never charged, so refused.
    ("past_due", "individual_owner", True, None, False),
    ("past_due", "individual_owner", True, "zero_payment", False),
    ("active", "free", True, None, False),                   # "free" is never a self-serve choice
    ("incomplete", "individual_owner", True, None, False),   # the first payment never went through
    # Ended: the webhooks clear the pointer. Only money once collected (or a comp) sends them to dunning.
    ("canceled", "individual_owner", False, "ledger", True),
    ("unpaid", "individual_owner", False, "payment", True),  # paid before the ledger began
    ("canceled", "individual_owner", False, "comp", True),
    ("canceled", "individual_owner", False, None, False),    # a trial cancelled before any charge
    ("unpaid", "individual_owner", False, "zero_payment", False),   # the card failed at the trial's end
    ("incomplete_expired", "individual_owner", False, None, False),
    # Lead's decision, 10 Nov 2026: a fully discounted first invoice collected no money, so it is not "paid once";
    # once that subscription lapses the owner chooses a plan again rather than reaching dunning.
    ("canceled", "individual_owner", False, "promo_100", False),
], ids=["trialing", "active", "past_due_after_paying", "past_due_never_charged", "past_due_zero_payment", "free", "incomplete", "canceled_after_paying", "unpaid_paid_before_ledger",
        "comp_ended", "trial_canceled_unpaid", "trial_card_failed", "incomplete_expired", "promo_100_then_lapsed"])
def test_paid_is_read_from_the_subscription(client, isolated_app_database, monkeypatch, status, plan, pointer,
                                            evidence, allowed):
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)
    user, headers = _signup(client)
    _paid(isolated_app_database, user, status=status, plan=plan, pointer=pointer)
    _money(isolated_app_database, user, evidence)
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
    for role, tier in (("trainer", "trainer_no_lesson"),
                       ("service_provider", "service_provider_premium")):
        _, headers = _signup(client, role=role, tier=tier)
        assert client.get(PRODUCT, headers=headers).status_code != 402, role
        assert client.get("/api/auth/me", headers=headers).json()["payment_required"] is False, role


# --- the ways out of the gate are closed --------------------------------------------------------------------------

@pytest.mark.parametrize("tier", ["free", "service_provider_free", "owner_rider", "trainer_provider", "barn_facility",
                                  "starter_barn", "service_provider_premium", "trainer_no_lesson"])
def test_a_self_serve_owner_cannot_sign_up_on_a_free_plan(client, isolated_app_database, monkeypatch, tier):
    """Only the gated owner plans: "free" (ruling (b)), and another role's or a legacy tier, which the gate would not
    cover (the legacy ones also carried a 7-day trial with no card)."""
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)
    r = _signup_response(client, tier=tier)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "plan_required", r.text


def test_the_free_plan_refusal_spares_limited_trials_and_other_roles_and_turns_off(monkeypatch):
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)
    assert gate.refuses_signup_tier("horse_owner", "free", None) is True
    assert gate.refuses_signup_tier("horse_owner", "owner_rider", None) is True
    assert gate.refuses_signup_tier("horse_owner", "individual_owner", None) is False
    assert gate.refuses_signup_tier("horse_owner", "private_owner_plus", None) is False
    assert gate.refuses_signup_tier("horse_owner", "free", "limited_trial_prospective_owner") is False
    assert gate.refuses_signup_tier("service_provider", "service_provider_free", None) is False
    monkeypatch.setenv(gate.DISABLE_ENV, "1")
    assert gate.refuses_signup_tier("horse_owner", "free", None) is False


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


# --- a sign-up that names no plan (lead's ruling, 10 Nov 2026) ----------------------------------------------------

def test_a_self_serve_owner_who_names_no_plan_chooses_and_pays_before_access(client, isolated_app_database,
                                                                             monkeypatch):
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)
    user, headers = _signup(client, tier=None)
    row = isolated_app_database.users.find_one({"id": user["id"]})
    assert row["subscription_plan_code"] == gate.DEFAULT_OWNER_PLAN and row["subscription_status"] == "pending_payment"
    assert client.get("/api/auth/me", headers=headers).json()["payment_required"] is True   # sent to plan choice
    refused = client.get(PRODUCT, headers=headers)
    assert refused.status_code == 402 and refused.json()["detail"]["code"] == "payment_required"


def test_a_no_plan_owner_is_let_in_once_a_trial_starts(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)
    user, headers = _signup(client, tier=None)
    _paid(isolated_app_database, user, status="trialing")
    assert client.get(PRODUCT, headers=headers).status_code != 402
    assert client.get("/api/auth/me", headers=headers).json()["payment_required"] is False


def test_an_invited_owner_stays_on_the_free_plan_and_is_not_gated(client, isolated_app_database, monkeypatch):
    """Only an invitation lands on the $0 plan: a barn invites an owner, who accepts and is never asked to pay."""
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)
    monkeypatch.setenv("RESEND_API_KEY", "")
    db = isolated_app_database
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"
    db.barns.insert_one({"id": barn_id, "name": "Inviting Barn"})
    admin_id = f"u_{uuid.uuid4().hex[:10]}"
    db.users.insert_one({"id": admin_id, "email": f"{admin_id}@example.com", "full_name": "Barn Admin", "role": "admin",
                         "barn_id": barn_id, "password_hash": hash_pwd("securepass1"), "email_verified": True})
    admin = {"Authorization": f"Bearer {create_token(admin_id, 'admin', barn_id)}"}
    email = f"invited_{uuid.uuid4().hex[:8]}@example.com"
    invite = client.post("/api/invites", headers=admin, json={"email": email, "role": "horse_owner", "full_name": "Invited"})
    assert invite.status_code in (200, 201), invite.text
    token = parse_qs(urlparse(invite.json()["dev_accept_url"]).query)["token"][0]
    accepted = client.post("/api/invites/accept", json={"token": token, "password": "securepass1", "full_name": "Invited"})
    assert accepted.status_code == 200, accepted.text
    row = db.users.find_one({"email": email})
    assert row["role"] == "horse_owner" and row.get("signup_source") != "marketplace"
    assert (row.get("subscription_plan_code") or "free") == "free"
    headers = {"Authorization": f"Bearer {accepted.json()['token']}"}
    assert client.get("/api/auth/me", headers=headers).json()["payment_required"] is False
    assert client.get(PRODUCT, headers=headers).status_code != 402


def test_the_off_switch_restores_the_free_default(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv(gate.DISABLE_ENV, "1")
    user, headers = _signup(client, tier=None)
    assert isolated_app_database.users.find_one({"id": user["id"]})["subscription_plan_code"] == "free"
    assert client.get(PRODUCT, headers=headers).status_code != 402


def test_a_limited_trial_keeps_the_free_default(monkeypatch):
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)
    assert gate.default_signup_tier("horse_owner", None) == gate.DEFAULT_OWNER_PLAN
    assert gate.default_signup_tier("horse_owner", "limited_trial_prospective_owner") == "free"
    assert gate.default_signup_tier("trainer", None) == "free"


def test_checkout_stays_open_but_never_finalizes_free_for_a_gated_owner(client, isolated_app_database, monkeypatch):
    """Paying is reachable; "free" is refused there too, and nothing is written (it would spend the 14-day trial)."""
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)
    user, headers = _signup(client)
    body = {"billing_cycle": "monthly", "origin_url": "http://localhost:3000"}
    paid = client.post("/api/subscriptions/checkout", headers=headers, json={**body, "plan_tier_code": "individual_owner"})
    assert paid.status_code != 402, paid.text   # Stripe is not configured here; the gate never answers
    free = client.post("/api/subscriptions/checkout", headers=headers, json={**body, "plan_tier_code": "free"})
    assert free.status_code == 422 and free.json()["detail"]["code"] == "plan_required", free.text
    assert isolated_app_database.subscriptions.count_documents({"barn_id": personal_workspace_id(user)}) == 0
    assert client.get("/api/auth/me", headers=headers).json()["payment_required"] is True


# --- "paid once" is judged per payment (lead's ruling, 10 Nov 2026) -----------------------------------------------

def _payment(db, workspace, invoice, amount=1500, **state):
    """A Stripe subscription payment as invoice.paid writes it, with charge.refunded / charge.dispute.* written back."""
    pi = f"pi_{uuid.uuid4().hex[:10]}"
    db.payments.insert_one({"id": pi, "stripe_payment_intent_id": pi, "barn_id": workspace, "status": "succeeded",
                            "amount_cents": amount, "subscription_id": "sub_stripe_old", "stripe_invoice_id": invoice,
                            **state})
    db.subscription_payment_ledger.insert_one({"_id": f"stripe:paid:{invoice}", "account_id": workspace,
                                               "source": "stripe", "kind": "paid", "amount_cents": amount,
                                               "refs": {"stripe_invoice_id": invoice}})


def _store_fact(db, workspace, kind):
    db.subscription_payment_ledger.insert_one({"_id": f"store:{uuid.uuid4().hex[:10]}", "account_id": workspace,
                                               "source": "store", "kind": kind, "refs": {"store": "app_store"}})


@pytest.mark.parametrize("payments,store,allowed", [
    ([{"stripe_amount_refunded_cents": 1500}], [], False),                    # fully refunded only
    ([{"refunded_amount_cents": 1500, "status": "refunded"}], [], False),    # fully refunded by an admin
    ([{"stripe_amount_refunded_cents": 500}], [], True),                      # partial refund: some money kept
    ([{"stripe_dispute_status": "lost"}], [], False),                         # lost dispute only
    ([{"stripe_dispute_status": "needs_response"}], [], False),               # open dispute: the money is held
    ([{"stripe_dispute_status": "won"}], [], True),                           # won: the money came back
    ([{}, {"stripe_amount_refunded_cents": 1500}], [], True),                 # a kept month plus a refunded month
    ([{"stripe_amount_refunded_cents": 1500}, {"stripe_dispute_status": "lost"}], [], False),
    ([], ["paid", "refunded"], False),                                        # a store purchase refunded
    ([], ["paid", "paid", "refunded"], True),                                 # two store purchases, one refunded
], ids=["full_refund", "full_admin_refund", "partial_refund", "lost_dispute", "open_dispute", "won_dispute",
        "kept_plus_refunded", "refunded_plus_lost", "store_refunded", "store_two_one_refunded"])
def test_paid_once_means_a_payment_whose_money_was_kept(client, isolated_app_database, monkeypatch, payments, store,
                                                       allowed):
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)
    user, headers = _signup(client)
    _paid(isolated_app_database, user, status="canceled", pointer=False)   # lapsed: the pointer is cleared
    workspace = personal_workspace_id(user)
    for i, state in enumerate(payments):
        _payment(isolated_app_database, workspace, f"in_{uuid.uuid4().hex[:6]}_{i}", **state)
    for kind in store:
        _store_fact(isolated_app_database, workspace, kind)
    r = client.get(PRODUCT, headers=headers)
    assert (r.status_code != 402) is allowed, r.text


def test_a_subscription_in_force_with_no_status_recorded_counts_as_paid(client, isolated_app_database, monkeypatch):
    """As store_subscriptions.is_active reads it: never refused over a missing field."""
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)
    user, headers = _signup(client)
    _paid(isolated_app_database, user)
    isolated_app_database.subscriptions.update_one({"barn_id": personal_workspace_id(user)}, {"$unset": {"status": ""}})
    assert client.get(PRODUCT, headers=headers).status_code != 402


@pytest.mark.parametrize("state,allowed", [
    ({"stripe_amount_refunded_cents": 1500}, False),
    ({"stripe_dispute_status": "lost"}, False),
    ({"stripe_dispute_status": "won"}, True),
    ({"stripe_amount_refunded_cents": 500}, True),
], ids=["full_refund", "lost_dispute", "won_dispute", "partial_refund"])
def test_past_due_is_judged_by_the_same_kept_payments(client, isolated_app_database, monkeypatch, state, allowed):
    """past_due with the pointer still set (Stripe's retry window) lets in only a workspace with a payment it kept."""
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)
    user, headers = _signup(client)
    _paid(isolated_app_database, user, status="past_due")
    _payment(isolated_app_database, personal_workspace_id(user), f"in_{uuid.uuid4().hex[:6]}", **state)
    assert (client.get(PRODUCT, headers=headers).status_code != 402) is allowed

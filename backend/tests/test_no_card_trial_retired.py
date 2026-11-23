"""No account is put into an entitlement-active status without Stripe (lead, 12 Nov 2026, P1).

POST /membership/start-trial set the user row to "trialing" with no card, and nothing ended it. Every reader prefers
``subscription_plan_code``, so the plan the account signed up for read as trialing: a Premium provider awaiting
Checkout became Premium, an owner plan read as paid, a limited trial was lifted for good. The route now answers 410
for everyone and writes nothing. Sign-up likewise refuses every paid tier Stripe Checkout does not sell (the legacy
marketplace tiers, whose local no-card trial nothing ended), for every role and path, the limited trial included.
The start-trial tests run the real application over a real MongoDB; the sign-up tests the in-process auth harness
(tests/test_signup_profile_types.py). Synthetic people only.
"""
from __future__ import annotations

import uuid

import pytest

from _signup_fixtures import presented_versions, signup_fields
from core import limited_trial
from core import provider_entitlements as pe
from core import paywall_gate
from core import signup_profile_types as pt
from core.entitlements import is_entitlement_active_status
from routes.auth import FREE_SIGNUP_TIERS, MODERN_STRIPE_PLAN_TIERS, RETIRED_SIGNUP_TIERS
from test_signup_profile_types import DECIDED, _age_birthdate, _client as _harness, _post
from test_signup_profile_types import _quiet_audit  # noqa: F401  (autouse here too: no real audit writes)

LEGACY_TIERS = ("owner_rider", "trainer_provider", "barn_facility")

# Every account a call could have changed: each role's Stripe Checkout plans awaiting payment, a free provider, and a
# limited trial (tier "free", trial_used False, as every one of these is).
ACCOUNTS = [
    ("service_provider", "service_provider_premium", None),
    ("service_provider", "service_provider_free", None),
    ("horse_owner", "individual_owner", None),
    ("horse_owner", "private_owner_plus", None),
    ("trainer", "trainer_no_lesson", None),
    ("trainer", "trainer_lesson_50", None),
    ("barn_owner", "starter_barn", None),
    ("barn_owner", "elite_barn", None),
    ("horse_owner", None, "prospective_horse_owner"),
]


def _sign_up(client, db, role, tier, profile_type):
    email = f"p1_{uuid.uuid4().hex[:10]}@example.com"
    if profile_type:
        body = {**presented_versions(), "email": email, "password": "securepass1", "full_name": "Lee Limited", "phone": "555-0100",
                "country": "US", "state": "KY", "accept_terms": True, "accept_privacy": True,
                "profile_type": profile_type, "profile": dict(DECIDED[profile_type]), "birthdate": _age_birthdate(30)}
    else:
        body = {"email": email, "password": "securepass1", "full_name": "Pat Plan", "role": role,
                "birthdate": _age_birthdate(30), **signup_fields(role)}
        if tier:
            body["tier"] = tier
    r = client.post("/api/auth/signup", json=body)
    assert r.status_code == 200, r.text
    # As an approved account (the review hold answers 403 before the route on main; #1442 removes it).
    db.users.update_one({"email": email}, {"$set": {"role_status": "active"}})
    return db.users.find_one({"email": email}, {"_id": 0}), {"Authorization": f"Bearer {r.json()['token']}"}


def _assert_retired(response):
    assert response.status_code == 410, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "membership_start_trial_retired"
    assert detail["successor"] == "/api/subscriptions/checkout"


@pytest.mark.parametrize("role,tier,profile_type", ACCOUNTS, ids=[a[2] or a[1] for a in ACCOUNTS])
def test_start_trial_answers_410_and_writes_nothing(client, isolated_app_database, role, tier, profile_type):
    before, headers = _sign_up(client, isolated_app_database, role, tier, profile_type)
    assert before["trial_used"] is False and not is_entitlement_active_status(before["subscription_status"])
    for legacy in LEGACY_TIERS:
        _assert_retired(client.post("/api/membership/start-trial",
                                    json={"tier": legacy, "origin_url": "http://localhost:3000"}, headers=headers))
    _assert_retired(client.post("/api/membership/start-trial", headers=headers))   # the body is not read
    after = isolated_app_database.users.find_one({"id": before["id"]}, {"_id": 0})
    assert after == before


def test_a_premium_sign_up_stays_awaiting_payment_and_holds_no_premium(client, isolated_app_database):
    before, headers = _sign_up(client, isolated_app_database, "service_provider", "service_provider_premium", None)
    _assert_retired(client.post("/api/membership/start-trial",
                                json={"tier": "trainer_provider", "origin_url": "http://localhost:3000"},
                                headers=headers))
    row = isolated_app_database.users.find_one({"id": before["id"]}, {"_id": 0})
    assert row["subscription_status"] == "pending_payment"
    # What the provider's screens read: the resolved plan, not Premium, and client invites not granted.
    center = client.get("/api/service-provider/operating-center", headers=headers)
    assert center.status_code == 200, center.text
    entitlements = center.json()["entitlements"]
    assert entitlements["premium"] is False and entitlements["plan_code"] == pe.PROVIDER_FREE_PLAN
    assert entitlements["capabilities"]["client_invites"] != pe.STATE_GRANTED


def test_a_limited_trial_stays_limited(client, isolated_app_database):
    before, headers = _sign_up(client, isolated_app_database, "horse_owner", None, "prospective_horse_owner")
    assert limited_trial.is_limited_trial_account(before)
    _assert_retired(client.post("/api/membership/start-trial",
                                json={"tier": "owner_rider", "origin_url": "http://localhost:3000"}, headers=headers))
    me = client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    state = me.json()["limited_trial"]
    assert state["limited"] is True and state["converted"] is False
    # The cap still holds: one horse, then a refusal.
    db = isolated_app_database
    if not db.horses.count_documents({"owner_id": before["id"]}):
        first = client.post("/api/horses", headers=headers, json={"name": "Only One"})
        assert first.status_code == 200, first.text
    second = client.post("/api/horses", headers=headers, json={"name": "One Too Many"})
    assert second.status_code == 409 and second.json()["detail"]["code"] == "limited_trial_horse_cap", second.text
    # And so does the seven-day lock: once the window has passed, a write is refused.
    db.users.update_one({"id": before["id"]}, {"$set": {"limited_trial_expires_at": "2026-01-01T00:00:00+00:00"}})
    late = client.post("/api/horses", headers=headers, json={"name": "After The Trial"})
    assert late.status_code == 402 and late.json()["detail"]["code"] == "limited_trial_expired", late.text


@pytest.mark.parametrize("field,value,status", [("role_status", "pending_review", 403),
                                                ("role_status", "rejected", 403),
                                                ("account_status", "suspended", 401)])
def test_an_account_auth_refuses_never_reaches_start_trial(client, isolated_app_database, field, value, status):
    before, headers = _sign_up(client, isolated_app_database, "service_provider", "service_provider_premium", None)
    isolated_app_database.users.update_one({"id": before["id"]}, {"$set": {field: value}})
    r = client.post("/api/membership/start-trial", json={"tier": "trainer_provider", "origin_url": "x"},
                    headers=headers)
    assert r.status_code == status, r.text
    if status == 403:   # the review hold's own refusal, not some other 403
        from core.auth import PENDING_REFUSAL
        assert r.json()["detail"] == PENDING_REFUSAL, r.text
    after = isolated_app_database.users.find_one({"id": before["id"]}, {"_id": 0})
    assert {k: v for k, v in after.items() if k != field} == {k: v for k, v in before.items() if k != field}


def test_start_trial_still_needs_a_signed_in_account(client, isolated_app_database):
    r = client.post("/api/membership/start-trial", json={"tier": "owner_rider", "origin_url": "http://localhost:3000"})
    assert r.status_code == 401, r.text


# --- sign-up never stores a paid tier without Stripe ----------------------------------------------------------------

def test_the_retired_tiers_are_the_three_legacy_ones():
    assert RETIRED_SIGNUP_TIERS == frozenset(LEGACY_TIERS)


@pytest.mark.parametrize("tier", LEGACY_TIERS)
@pytest.mark.parametrize("profile_type", pt.PROFILE_TYPE_IDS)
def test_every_profile_type_is_refused_a_legacy_tier_and_nothing_is_stored(monkeypatch, profile_type, tier):
    monkeypatch.delenv(paywall_gate.DISABLE_ENV, raising=False)
    client, db = _harness()
    r = _post(client, profile_type, tier=tier)
    assert r.status_code == 422, r.text
    # A public horse-owner sign-up meets the paywall gate's own refusal first; every other path, the limited
    # trials included, meets this one.
    ptype = pt.get(profile_type)
    gated_owner = ptype.role == "horse_owner" and ptype.posture != pt.POSTURE_LIMITED_TRIAL
    retired = {"code": "plan_retired",
               "message": "That plan is no longer offered. Choose a current plan to create your account."}
    assert r.json()["detail"] == (paywall_gate.SIGNUP_DETAIL if gated_owner else retired)
    assert db.users.rows == []


@pytest.mark.parametrize("tier", LEGACY_TIERS)
def test_with_the_paywall_gate_off_a_horse_owner_is_still_refused(monkeypatch, tier):
    monkeypatch.setenv(paywall_gate.DISABLE_ENV, "1")
    client, db = _harness()
    r = _post(client, "horse_owner", tier=tier)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "plan_retired", r.text
    assert db.users.rows == []


PLAN_FOR_TYPE = {"horse_owner": "individual_owner", "horse_trainer": "trainer_no_lesson",
                 "equine_facility_owner": "starter_barn", "farrier": "service_provider_premium"}


@pytest.mark.parametrize("profile_type,tier", sorted(PLAN_FOR_TYPE.items()))
def test_a_stripe_checkout_plan_still_signs_up_awaiting_payment(monkeypatch, profile_type, tier):
    monkeypatch.delenv(paywall_gate.DISABLE_ENV, raising=False)
    assert tier in MODERN_STRIPE_PLAN_TIERS
    client, db = _harness()
    r = _post(client, profile_type, tier=tier)
    assert r.status_code == 200, r.text
    row = db.users.rows[-1]
    assert (row["subscription_status"], row["trial_expires_at"], row["trial_used"]) == ("pending_payment", None, False)


@pytest.mark.parametrize("profile_type,tier", [("farrier", "service_provider_free"),
                                               ("prospective_horse_owner", None), ("rider_lesson_participant", None)])
def test_a_free_sign_up_stays_free(monkeypatch, profile_type, tier):
    monkeypatch.delenv(paywall_gate.DISABLE_ENV, raising=False)
    client, db = _harness()
    r = _post(client, profile_type, **({"tier": tier} if tier else {}))
    assert r.status_code == 200, r.text
    row = db.users.rows[-1]
    assert row["membership_tier"] in FREE_SIGNUP_TIERS
    assert (row["subscription_status"], row["trial_expires_at"], row["trial_used"]) == ("free", None, False)


@pytest.mark.parametrize("tier", LEGACY_TIERS)
def test_the_legacy_request_shape_is_refused_too(monkeypatch, tier):
    """An older client sends a role and an enrolment path, and no profile type."""
    monkeypatch.delenv(paywall_gate.DISABLE_ENV, raising=False)
    client, db = _harness()
    body = {**presented_versions(), "email": "legacy@example.com", "password": "longenough1", "full_name": "Lee Legacy", "phone": "555-0100",
            "country": "US", "state": "KY", "accept_terms": True, "accept_privacy": True, "role": "horse_owner",
            "enrollment_path": "limited_trial_prospective_owner", "tier": tier,
            "profile": signup_fields("horse_owner")["profile"], "birthdate": _age_birthdate(30)}
    r = client.post("/api/auth/signup", json=body)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "plan_retired", r.text
    assert db.users.rows == []


@pytest.mark.parametrize("tier", LEGACY_TIERS)
@pytest.mark.parametrize("role", ["trainer", "barn_owner", "service_provider", "horse_owner"])
def test_a_role_only_request_with_a_legacy_tier_is_refused(monkeypatch, role, tier):
    """The oldest shape: a role and a tier, no profile type and no enrolment path."""
    monkeypatch.delenv(paywall_gate.DISABLE_ENV, raising=False)
    client, db = _harness()
    body = {"email": f"{role}@example.com", "password": "longenough1", "full_name": "Role Only", "role": role,
            "tier": tier, "birthdate": _age_birthdate(30), **signup_fields(role)}
    r = client.post("/api/auth/signup", json=body)
    # A public horse owner meets the paywall gate's refusal first; every other role meets plan_retired.
    expected = "plan_required" if role == "horse_owner" else "plan_retired"
    assert r.status_code == 422 and r.json()["detail"]["code"] == expected, r.text
    assert db.users.rows == []


@pytest.mark.parametrize("profile_type,code", [("prospective_horse_owner", "plan_retired"),
                                               ("horse_owner", "plan_required")])
def test_a_plan_refusal_is_audited_with_nothing_typed(monkeypatch, _quiet_audit, profile_type, code):  # noqa: F811
    monkeypatch.delenv(paywall_gate.DISABLE_ENV, raising=False)
    client, db = _harness()
    r = _post(client, profile_type, tier="owner_rider")
    assert r.status_code == 422 and r.json()["detail"]["code"] == code, r.text
    [row] = [c for c in _quiet_audit if c.get("action") == "auth.signup_rejected"]
    assert row["outcome"] == "denied" and row["status_code"] == 422 and "actor_email" not in row
    assert row["metadata"] == {"role": pt.get(profile_type).role, "profile_type": profile_type, "code": code,
                               "tier": "owner_rider"}


def test_the_invalid_tier_message_lists_only_tiers_still_offered():
    client, db = _harness()
    r = _post(client, "farrier", tier="platinum")
    assert r.status_code == 400, r.text
    message = r.json()["detail"]
    assert isinstance(message, str) and message.startswith("Invalid tier. Choose one of "), r.text
    assert "individual_owner" in message and "service_provider_premium" in message, r.text   # offered ones named
    for retired in LEGACY_TIERS:
        assert f"'{retired}'" not in message, r.text


def test_the_legacy_catalogue_says_only_free_is_offered(client, isolated_app_database):
    r = client.get("/api/membership/tiers")
    assert r.status_code == 200, r.text
    rows = {row["id"]: row for row in r.json()}
    assert rows["free"]["offered"] is True
    for retired in LEGACY_TIERS:
        assert rows[retired]["offered"] is False and rows[retired]["successor"] == "/api/billing/plans-public"


# --- /membership/cancel is retired too (lead, 13 Nov 2026) ---------------------------------------------------------

@pytest.mark.parametrize("role,tier,profile_type", ACCOUNTS, ids=[a[2] or a[1] for a in ACCOUNTS])
def test_cancel_answers_410_and_writes_nothing(client, isolated_app_database, role, tier, profile_type):
    before, headers = _sign_up(client, isolated_app_database, role, tier, profile_type)
    r = client.post("/api/membership/cancel", headers=headers)
    assert r.status_code == 410, r.text
    assert r.json()["detail"]["code"] == "membership_cancel_retired"
    assert r.json()["detail"]["successor"] == "/api/subscriptions/customer-portal"
    assert isolated_app_database.users.find_one({"id": before["id"]}, {"_id": 0}) == before


@pytest.mark.parametrize("field,value,status", [("role_status", "pending_review", 403),
                                                ("role_status", "rejected", 403),
                                                ("account_status", "suspended", 401)])
def test_an_account_auth_refuses_never_reaches_cancel(client, isolated_app_database, field, value, status):
    before, headers = _sign_up(client, isolated_app_database, "service_provider", "service_provider_premium", None)
    isolated_app_database.users.update_one({"id": before["id"]}, {"$set": {field: value}})
    r = client.post("/api/membership/cancel", headers=headers)
    assert r.status_code == status, r.text
    if status == 403:   # the review hold's own refusal, not some other 403
        from core.auth import PENDING_REFUSAL
        assert r.json()["detail"] == PENDING_REFUSAL, r.text
    after = isolated_app_database.users.find_one({"id": before["id"]}, {"_id": 0})
    assert {k: v for k, v in after.items() if k != field} == {k: v for k, v in before.items() if k != field}


def test_cancel_still_needs_a_signed_in_account(client, isolated_app_database):
    assert client.post("/api/membership/cancel").status_code == 401

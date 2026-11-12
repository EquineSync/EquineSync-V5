"""No account is put into an entitlement-active status without Stripe (lead, 12 Nov 2026, P1).

POST /membership/start-trial set the user row to "trialing" with no card, and nothing ended it. Every reader prefers
``subscription_plan_code``, so the plan the account signed up for read as trialing: a Premium provider awaiting
Checkout became Premium, an owner plan read as paid, a limited trial was lifted for good. The route now answers 410
for everyone and writes nothing. The real application over a real MongoDB; synthetic people only.
"""
from __future__ import annotations

import uuid

import pytest

from _signup_fixtures import signup_fields
from core import limited_trial
from core import provider_entitlements as pe
from core.entitlements import is_entitlement_active_status
from test_signup_profile_types import DECIDED, _age_birthdate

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
        body = {"email": email, "password": "securepass1", "full_name": "Lee Limited", "phone": "555-0100",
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
    from_row = pe._premium_from_user_row(row)
    assert from_row is not None and from_row["active"] is False


def test_a_limited_trial_stays_limited(client, isolated_app_database):
    before, headers = _sign_up(client, isolated_app_database, "horse_owner", None, "prospective_horse_owner")
    assert limited_trial.is_limited_trial_account(before)
    _assert_retired(client.post("/api/membership/start-trial",
                                json={"tier": "owner_rider", "origin_url": "http://localhost:3000"}, headers=headers))
    me = client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    state = me.json()["limited_trial"]
    assert state["limited"] is True and state["converted"] is False and state["horse_cap"] == 1


def test_start_trial_still_needs_a_signed_in_account(client, isolated_app_database):
    r = client.post("/api/membership/start-trial", json={"tier": "owner_rider", "origin_url": "http://localhost:3000"})
    assert r.status_code == 401, r.text

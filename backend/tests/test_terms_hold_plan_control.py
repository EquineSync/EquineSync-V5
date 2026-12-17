"""#1587: a person held by the Terms hold (IDENTITY_FEATURES=terms_hold) can stop a paid plan without agreeing.

The lead (#1587 comment 7793067402): a person who won't agree must be able to stop a paid plan without agreeing. The
customer portal (POST /api/subscriptions/customer-portal), where a plan is cancelled, was held; someone who pays for a
barn's plan can't delete their account either. So the hold allows that one route, matched exactly, with the route's own
checks unchanged. Buying a plan, the reinstatement fee and every other billing route stay held. GET
/api/account/deletion-check, already allowed, names the plans the screen offers the control for.

Real app over a real MongoDB; only the Stripe client is a stand-in.
"""
from __future__ import annotations

import pytest

from core import billing_workspace
from core import terms_prompt
from core.auth import PENDING_REFUSAL, create_token
from routes import subscriptions as S

HELD = (403, terms_prompt.HOLD_REFUSAL)
ORIGIN = {"origin_url": "http://localhost:3000"}
BARN = "plan_hold_barn"


class _Stripe:
    """Answers a portal session with a URL and records the customer it was opened for."""
    def __init__(self):
        self.portals = []
        outer = self

        class _PortalSessions:
            def create(self, params=None, **_):
                outer.portals.append(params)
                return {"url": "https://stripe.test/portal"}

        class _NS:
            pass
        self.v1 = _NS()
        self.v1.billing_portal = _NS()
        self.v1.billing_portal.sessions = _PortalSessions()


@pytest.fixture
def stripe(monkeypatch):
    fake = _Stripe()
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_plan_control")
    monkeypatch.setenv("APP_BASE_URL", "http://localhost:3000")
    monkeypatch.setattr(S, "stripe_client", lambda *_a, **_k: fake)
    return fake


@pytest.fixture(autouse=True)
def _hold_on(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "terms_prompt,terms_hold")


def _answer(response):
    return response.status_code, response.json().get("detail")


def _headers(uid, role, barn):
    return {"Authorization": f"Bearer {create_token(uid, role, barn)}"}


def _barn_plan_buyer(db, uid="plan_payer", **extra):
    """A barn manager who pays for the barn's plan, with no agreement on record: held."""
    db.barns.insert_one({"id": BARN, "name": "Plan Barn", "status": "active", "owner_user_id": uid,
                         "stripe_customer_id": "cus_plan_barn", "subscription_id": "sub_plan_barn"})
    db.subscriptions.insert_one({"id": "sub_plan_barn", "barn_id": BARN, "status": "active",
                                 "plan_tier_code": "starter_barn", "owner_user_id": uid,
                                 "stripe_subscription_id": "sub_stripe_plan_barn"})
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": "Plan Payer", "role": "barn_manager",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "birthdate": "1980-01-01", "minor_status": "adult", **extra})
    return _headers(uid, "barn_manager", BARN)


def _own_plan_holder(db, uid="plan_owner"):
    """A horse owner with a plan of their own, bought through Stripe, and no agreement on record: held."""
    person = {"id": uid, "email": f"{uid}@example.test", "full_name": "Plan Owner", "role": "horse_owner",
              "email_verified": True, "account_status": "active", "role_status": "active",
              "birthdate": "1980-01-01", "minor_status": "adult"}
    workspace = billing_workspace.personal_workspace_id(person)
    person["barn_id"] = workspace
    db.barns.insert_one({"id": workspace, "name": "Own", "status": "active", "owner_user_id": uid,
                         "billing_scope": "personal", "stripe_customer_id": "cus_plan_own", "subscription_id": "sub_own"})
    db.subscriptions.insert_one({"id": "sub_own", "barn_id": workspace, "status": "active",
                                 "plan_tier_code": "private_owner_plus", "owner_user_id": uid,
                                 "stripe_subscription_id": "sub_stripe_own"})
    db.users.insert_one(person)
    return _headers(uid, "horse_owner", workspace)


def test_the_portal_is_allowed_exactly_and_nothing_beside_it():
    assert terms_prompt.hold_allows("/api/subscriptions/customer-portal") is True
    for path in ("/api/subscriptions/customer-portal/x", "/api/subscriptions/customer-portals", "/api/subscriptions",
                 "/api/subscriptions/checkout", "/api/subscriptions/reinstatement-fee/checkout",
                 "/api/subscriptions/me", "/api/billing/subscription"):
        assert terms_prompt.hold_allows(path) is False, path


def test_a_held_barn_plan_buyer_reaches_the_portal(client, isolated_app_database, stripe):
    headers = _barn_plan_buyer(isolated_app_database)
    assert _answer(client.get("/api/horses", headers=headers)) == HELD                   # held everywhere else
    r = client.post("/api/subscriptions/customer-portal", headers=headers, json=ORIGIN)
    assert r.status_code == 200, r.text
    assert r.json() == {"url": "https://stripe.test/portal"}
    assert [p["customer"] for p in stripe.portals] == ["cus_plan_barn"]


def test_a_held_person_reaches_the_portal_for_a_plan_of_their_own(client, isolated_app_database, stripe):
    headers = _own_plan_holder(isolated_app_database)
    r = client.post("/api/subscriptions/customer-portal", headers=headers, json={**ORIGIN, "scope": "own"})
    assert r.status_code == 200, r.text
    assert [p["customer"] for p in stripe.portals] == ["cus_plan_own"]


def test_a_held_member_with_no_plan_gets_the_portal_s_own_answer_not_the_hold_s(client, isolated_app_database, stripe):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Plan Barn", "status": "active", "owner_user_id": "someone"})
    db.users.insert_one({"id": "plan_groom", "email": "plan_groom@example.test", "full_name": "Groom", "role": "groom",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "birthdate": "1980-01-01", "minor_status": "adult"})
    r = client.post("/api/subscriptions/customer-portal", headers=_headers("plan_groom", "groom", BARN), json=ORIGIN)
    assert r.status_code == 403, r.text
    assert _answer(r) != HELD                                                            # the route's own check
    assert stripe.portals == []


@pytest.mark.parametrize(("method", "path", "body"), [
    ("post", "/api/subscriptions/checkout", {"plan_tier_code": "starter_barn", "billing_cycle": "monthly", **ORIGIN}),
    ("post", "/api/subscriptions/reinstatement-fee/checkout", ORIGIN),
    ("get", "/api/subscriptions/me", None),
])
def test_buying_the_reinstatement_fee_and_other_billing_stay_held(client, isolated_app_database, stripe, method, path,
                                                                   body):
    headers = _barn_plan_buyer(isolated_app_database)
    r = getattr(client, method)(path, headers=headers, **({"json": body} if body is not None else {}))
    assert _answer(r) == HELD, (path, r.text)


def test_a_person_awaiting_review_still_gets_the_review_s_answer_first(client, isolated_app_database, stripe):
    headers = _barn_plan_buyer(isolated_app_database, role_status="rejected")
    assert _answer(client.get("/api/billing/plans", headers=headers)) == (403, PENDING_REFUSAL)


def test_with_the_hold_off_the_portal_and_checkout_answer_as_on_main(client, isolated_app_database, stripe, monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "terms_prompt")
    headers = _barn_plan_buyer(isolated_app_database)
    assert client.post("/api/subscriptions/customer-portal", headers=headers, json=ORIGIN).status_code == 200
    assert _answer(client.get("/api/subscriptions/me", headers=headers)) != HELD

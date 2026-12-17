"""#1587: a person held by the Terms hold (IDENTITY_FEATURES=terms_hold) can stop a paid plan without agreeing.

The lead (#1587 comment 7793067402): a person who won't agree must be able to stop a paid plan without agreeing. The
customer portal (POST /api/subscriptions/customer-portal), where a plan is cancelled, was held; someone who pays for a
barn's plan can't delete their account either. So the hold allows that one route, matched exactly, with the route's own
checks unchanged. Buying a plan, the reinstatement fee and every other billing route stay held. GET
/api/account/deletion-check, already allowed, names the plans the screen offers the control for.

The portal opens the barn the person is standing in, and only for that barn's management. So the check says, for each
barn plan the person pays for, whether the portal opens it here (``portal_opens_here``), and whether the portal can be
opened at all (``portal_available``): the screen offers a control only for a plan that will open, and otherwise says
where to go (independent review of the plan control, 17 Dec).

Real app over a real MongoDB; only the Stripe client is a stand-in.
"""
from __future__ import annotations

import time

import pytest

from core import billing_workspace
from core import terms_prompt
from core.auth import PENDING_REFUSAL, create_token
from routes import subscriptions as S

HELD = (403, terms_prompt.HOLD_REFUSAL)
ORIGIN = {"origin_url": "http://localhost:3000"}
BARN = "plan_hold_barn"
OTHER_BARN = "plan_hold_other_barn"


class _Stripe:
    """Stripe as both routes read it: subscriptions as Stripe holds them (the deletion check reads them), and portal
    sessions, each recorded with the customer it was opened for."""

    def __init__(self):
        self.portals, self.subs = [], {}
        self.unreadable = False
        outer = self

        class _NS:
            pass

        class _PortalSessions:
            def create(self, params=None, **_):
                outer.portals.append(params)
                return {"url": "https://stripe.test/portal"}

        class _Subscriptions:
            def list(self, params=None, options=None):
                if outer.unreadable:
                    raise RuntimeError("Stripe unreachable")
                mine = [dict(s) for s in outer.subs.values() if s["customer"] == params["customer"]]
                return {"data": mine, "has_more": False}

            def retrieve(self, sid, params=None, options=None):
                if outer.unreadable:
                    raise RuntimeError("Stripe unreachable")
                return dict(outer.subs[sid])

        class _Empty:
            def list(self, params=None, options=None):
                return {"data": [], "has_more": False}

        self.v1 = _NS()
        self.v1.billing_portal = _NS()
        self.v1.billing_portal.sessions = _PortalSessions()
        self.v1.subscriptions = _Subscriptions()
        self.v1.checkout = _NS()
        self.v1.checkout.sessions = _Empty()
        self.v1.invoice_items = _Empty()

    def charging(self, sid, customer):
        self.subs[sid] = {"id": sid, "customer": customer, "status": "active", "cancel_at": None,
                          "cancel_at_period_end": False, "current_period_end": int(time.time()) + 20 * 86400,
                          "canceled_at": None, "ended_at": None}


@pytest.fixture
def stripe(monkeypatch):
    fake = _Stripe()
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_plan_control")
    monkeypatch.setenv("APP_BASE_URL", "http://localhost:3000")
    monkeypatch.setattr(S, "stripe_client", lambda *_a, **_k: fake)
    monkeypatch.setattr("routes.account.stripe_client", lambda *_a, **_k: fake)
    return fake


@pytest.fixture(autouse=True)
def _hold_on(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "terms_prompt,terms_hold")


def _answer(response):
    return response.status_code, response.json().get("detail")


def _headers(uid, role, barn, active=None):
    return {"Authorization": f"Bearer {create_token(uid, role, barn)}", **({"X-Active-Barn": active} if active else {})}


def _check(client, headers):
    r = client.get("/api/account/deletion-check", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _portal(client, headers, **body):
    return client.post("/api/subscriptions/customer-portal", headers=headers, json={**ORIGIN, **body})


def _barn_plan_buyer(db, stripe, uid="plan_payer", role="barn_manager", **extra):
    """Someone who bought the barn's plan (a facility checkout records the buyer as owner_user_id), standing in that
    barn as ``role``, with no agreement on record: held."""
    db.barns.insert_one({"id": BARN, "name": "Plan Barn", "status": "active", "owner_user_id": uid,
                         "stripe_customer_id": "cus_plan_barn", "subscription_id": "sub_plan_barn"})
    db.subscriptions.insert_one({"id": "sub_plan_barn", "barn_id": BARN, "status": "active",
                                 "plan_tier_code": "starter_barn", "owner_user_id": uid,
                                 "stripe_subscription_id": "sub_stripe_plan_barn",
                                 "stripe_customer_id": "cus_plan_barn"})
    stripe.charging("sub_stripe_plan_barn", "cus_plan_barn")
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": "Plan Payer", "role": role,
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "birthdate": "1980-01-01", "minor_status": "adult", **extra})
    return _headers(uid, role, BARN)


def _own_plan_holder(db, stripe, uid="plan_owner"):
    """A horse owner with a plan of their own, bought through Stripe, and no agreement on record: held."""
    person = {"id": uid, "email": f"{uid}@example.test", "full_name": "Plan Owner", "role": "horse_owner",
              "email_verified": True, "account_status": "active", "role_status": "active",
              "birthdate": "1980-01-01", "minor_status": "adult"}
    workspace = billing_workspace.personal_workspace_id(person)
    person["barn_id"] = workspace
    db.barns.insert_one({"id": workspace, "name": "Own", "status": "active", "owner_user_id": uid,
                         "account_type": "individual_owner", "billing_scope": "standalone_individual_owner",
                         "stripe_customer_id": "cus_plan_own", "subscription_id": "sub_own"})
    db.subscriptions.insert_one({"id": "sub_own", "barn_id": workspace, "status": "active",
                                 "plan_tier_code": "private_owner_plus", "owner_user_id": uid,
                                 "stripe_subscription_id": "sub_stripe_own", "stripe_customer_id": "cus_plan_own"})
    stripe.charging("sub_stripe_own", "cus_plan_own")
    db.users.insert_one(person)
    return _headers(uid, "horse_owner", workspace)


def test_the_portal_is_allowed_exactly_and_nothing_beside_it():
    assert terms_prompt.hold_allows("/api/subscriptions/customer-portal") is True
    for path in ("/api/subscriptions/customer-portal/x", "/api/subscriptions/customer-portals", "/api/subscriptions",
                 "/api/subscriptions/checkout", "/api/subscriptions/reinstatement-fee/checkout",
                 "/api/subscriptions/me", "/api/billing/subscription"):
        assert terms_prompt.hold_allows(path) is False, path


def test_a_held_barn_plan_buyer_is_told_it_opens_here_and_reaches_that_barn_s_portal(
        client, isolated_app_database, stripe):
    headers = _barn_plan_buyer(isolated_app_database, stripe)
    assert _answer(client.get("/api/horses", headers=headers)) == HELD                   # held everywhere else
    check = _check(client, headers)
    assert check["facility_plans"] == [{"plan_tier_code": "starter_barn", "status": "active",
                                        "portal_opens_here": True}]
    assert check["plans_to_cancel"] == [] and check["portal_available"] is True
    r = _portal(client, headers)                                                        # no scope: the barn's
    assert r.status_code == 200, r.text
    assert r.json() == {"url": "https://stripe.test/portal"}
    assert [p["customer"] for p in stripe.portals] == ["cus_plan_barn"]


def test_a_barn_plan_paid_for_while_standing_in_another_barn_does_not_open_here(client, isolated_app_database, stripe):
    """The portal opens the barn the request stands in: here, another barn this person manages, whose plan someone
    else pays for. So the check says the plan they pay for does not open here, and the screen offers no control."""
    db = isolated_app_database
    _barn_plan_buyer(db, stripe)
    db.barns.insert_one({"id": OTHER_BARN, "name": "Other Barn", "status": "active", "owner_user_id": "someone_else",
                         "stripe_customer_id": "cus_other_barn"})
    db.account_memberships.insert_one({"id": "m_other", "user_id": "plan_payer", "barn_id": OTHER_BARN,
                                       "membership_status": "active", "account_type": "facility",
                                       "role": "barn_manager", "role_status": "active"})
    there = _headers("plan_payer", "barn_manager", BARN, active=OTHER_BARN)
    check = _check(client, there)
    assert check["facility_plans"] == [{"plan_tier_code": "starter_barn", "status": "active",
                                        "portal_opens_here": False}]
    assert _portal(client, there).status_code == 200
    assert [p["customer"] for p in stripe.portals] == ["cus_other_barn"]                # why: not the barn they pay for
    # Back in the barn they pay for, it opens there.
    assert _check(client, _headers("plan_payer", "barn_manager", BARN))["facility_plans"][0]["portal_opens_here"]


def test_a_payer_who_no_longer_manages_the_barn_is_not_offered_it(client, isolated_app_database, stripe):
    """A manager who bought the barn's plan and was later made a trainer: the portal opens nothing of the barn's for
    them (the route's own check, unchanged), so the check says it does not open here."""
    headers = _barn_plan_buyer(isolated_app_database, stripe, role="trainer")
    check = _check(client, headers)
    assert [p["portal_opens_here"] for p in check["facility_plans"]] == [False]
    r = _portal(client, headers)
    assert r.status_code == 403 and _answer(r) != HELD, r.text
    assert stripe.portals == []


def _member_elsewhere(db, stripe, uid, home_role, barn, member_role, customer):
    """Someone whose home barn is their own, in ``home_role``, and who is ``member_role`` in ``barn``, whose plan they
    pay for."""
    home = f"{uid}_home"
    db.barns.insert_one({"id": home, "name": "Home", "status": "active", "owner_user_id": "someone"})
    db.barns.insert_one({"id": barn, "name": "Paid Barn", "status": "active", "owner_user_id": uid,
                         "stripe_customer_id": customer, "subscription_id": f"sub_{barn}"})
    db.subscriptions.insert_one({"id": f"sub_{barn}", "barn_id": barn, "status": "active",
                                 "plan_tier_code": "starter_barn", "owner_user_id": uid,
                                 "stripe_subscription_id": f"sub_stripe_{barn}", "stripe_customer_id": customer})
    stripe.charging(f"sub_stripe_{barn}", customer)
    db.account_memberships.insert_one({"id": f"m_{uid}", "user_id": uid, "barn_id": barn, "membership_status": "active",
                                       "account_type": "facility", "role": member_role, "role_status": "active"})
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": "Two Roles", "role": home_role,
                         "barn_id": home, "email_verified": True, "account_status": "active", "role_status": "active",
                         "birthdate": "1980-01-01", "minor_status": "adult"})
    return home


def test_the_role_that_counts_is_the_one_held_in_the_barn_stood_in(client, isolated_app_database, stripe):
    """A trainer at home who owns the barn they pay for: standing there, the plan opens, as the portal opens it. The
    reverse, a manager at home who is only a trainer in the barn they pay for: it doesn't, as the portal refuses."""
    db = isolated_app_database
    home = _member_elsewhere(db, stripe, "two_roles_a", "trainer", BARN, "barn_owner", "cus_plan_barn")
    there = _headers("two_roles_a", "trainer", home, active=BARN)
    assert [p["portal_opens_here"] for p in _check(client, there)["facility_plans"]] == [True]
    assert _portal(client, there).status_code == 200
    assert [p["customer"] for p in stripe.portals] == ["cus_plan_barn"]
    assert [p["portal_opens_here"] for p in _check(client, _headers("two_roles_a", "trainer", home))[
        "facility_plans"]] == [False]                                                   # at home, it isn't the barn
    home = _member_elsewhere(db, stripe, "two_roles_b", "barn_manager", OTHER_BARN, "trainer", "cus_other_barn")
    there = _headers("two_roles_b", "barn_manager", home, active=OTHER_BARN)
    assert [p["portal_opens_here"] for p in _check(client, there)["facility_plans"]] == [False]
    r = _portal(client, there)
    assert r.status_code == 403 and _answer(r) != HELD, r.text
    assert [p["customer"] for p in stripe.portals] == ["cus_plan_barn"]                 # nothing more opened


def test_when_stripe_cannot_be_read_the_check_still_says_where_each_barn_plan_opens(
        client, isolated_app_database, stripe):
    """The check falls back to the local rows when Stripe can't be read, and says the same of them."""
    db = isolated_app_database
    stripe.unreadable = True
    headers = _barn_plan_buyer(db, stripe)
    check = _check(client, headers)
    assert check["reason_code"] == "subscription_state_unconfirmed"                    # read from the local rows
    assert [p["portal_opens_here"] for p in check["facility_plans"]] == [True]
    assert check["portal_available"] is True
    db.users.update_one({"id": "plan_payer"}, {"$set": {"role": "trainer"}})
    check = _check(client, _headers("plan_payer", "trainer", BARN))
    assert [p["portal_opens_here"] for p in check["facility_plans"]] == [False]


def test_a_held_person_with_a_plan_of_their_own_is_told_of_it_and_reaches_its_portal(
        client, isolated_app_database, stripe):
    headers = _own_plan_holder(isolated_app_database, stripe)
    check = _check(client, headers)
    assert [p["plan_tier_code"] for p in check["plans_to_cancel"]] == ["private_owner_plus"]
    assert check["facility_plans"] == [] and check["portal_available"] is True
    r = _portal(client, headers, scope="own")
    assert r.status_code == 200, r.text
    assert [p["customer"] for p in stripe.portals] == ["cus_plan_own"]


def test_the_check_says_when_the_portal_cannot_be_opened(client, isolated_app_database, stripe, monkeypatch):
    """A live key with the self-service switch off: the portal refuses everyone, so the screen must not offer it."""
    headers = _own_plan_holder(isolated_app_database, stripe)
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_plan_control")
    monkeypatch.delenv("STRIPE_LIVE_PORTAL_ENABLED", raising=False)
    assert _check(client, headers)["portal_available"] is False
    assert _portal(client, headers, scope="own").status_code != 200 and stripe.portals == []
    monkeypatch.setenv("STRIPE_LIVE_PORTAL_ENABLED", "true")
    assert _check(client, headers)["portal_available"] is True


def test_a_held_member_with_no_plan_is_named_none_and_gets_the_portal_s_own_answer(
        client, isolated_app_database, stripe):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Plan Barn", "status": "active", "owner_user_id": "someone"})
    db.users.insert_one({"id": "plan_groom", "email": "plan_groom@example.test", "full_name": "Groom", "role": "groom",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "birthdate": "1980-01-01", "minor_status": "adult"})
    headers = _headers("plan_groom", "groom", BARN)
    check = _check(client, headers)
    assert check["plans_to_cancel"] == [] and check["facility_plans"] == []             # nothing to offer
    r = _portal(client, headers)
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
    headers = _barn_plan_buyer(isolated_app_database, stripe)
    r = getattr(client, method)(path, headers=headers, **({"json": body} if body is not None else {}))
    assert _answer(r) == HELD, (path, r.text)


def test_a_person_awaiting_review_still_gets_the_review_s_answer_first(client, isolated_app_database, stripe):
    """Held and awaiting review: a product route answers with the review's words, not the hold's. Billing is open to
    an account under review, so the portal still opens, and the rest of billing is held by the Terms hold."""
    headers = _barn_plan_buyer(isolated_app_database, stripe, role_status="pending_review")
    assert _answer(client.get("/api/horses", headers=headers)) == (403, PENDING_REFUSAL)
    assert _portal(client, headers).status_code == 200
    assert [p["customer"] for p in stripe.portals] == ["cus_plan_barn"]
    assert _answer(client.get("/api/subscriptions/me", headers=headers)) == HELD


def test_with_the_hold_off_the_portal_and_checkout_answer_as_on_main(client, isolated_app_database, stripe, monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "terms_prompt")
    headers = _barn_plan_buyer(isolated_app_database, stripe)
    assert _portal(client, headers).status_code == 200
    assert _answer(client.get("/api/subscriptions/me", headers=headers)) != HELD

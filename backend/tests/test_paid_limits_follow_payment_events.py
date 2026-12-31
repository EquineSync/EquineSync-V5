"""FF-35-R004: an account's paid limits follow the payment events Stripe and the stores send, on every read.

The row (Build Plan, 27 Dec 2026): "A customer whose payment failed and who then pays must get their paid limits back
… The larger proof, that limits always follow real payment events from Stripe and the stores, is still to do." Its
pickup: "show that an authoritative renewal or recovery event restores paid limits after failed payment", and "Checkout
return alone cannot grant benefits." The reading this is built on is posted on #1670 (8126786278).

The fix itself is #1566 (17 Nov 2026, live): a plan that went unpaid and is paid again points the account back, with
its limits (``_point_back_at_recovered_plan`` in routes/subscriptions_webhook_handlers.py). Its tests assert the barn's
snapshot. These pin the same journey on the three reads an account's limits come from:
- the barn's ``subscription_entitlements`` snapshot;
- ``account_usage_limits``, the record ``GET /billing/usage`` reads first (routes/subscriptions.py, ``get_usage``);
- ``GET /billing/usage`` itself, what the app shows and warns from.

For a store plan the same is pinned on the first two through the store webhook.

Stripe's authority is the plan's own status event. ``invoice.paid`` alone records the payment and the dunning
recovery but restores no limits; Stripe sends the plan's update for the same payment, and that restores them.

Tests only: nothing here changes behaviour. The Stripe journeys run the real app over a real MongoDB, with
test_checkout_after_deletion's fake Stripe; the store journeys use test_store_subscriptions_webhook's harness.
"""
from __future__ import annotations

import time
import uuid

import pytest

from core.entitlements import plan_by_code
from test_barn_plan_buyer_deleted import WEBHOOK, _barn, _me, _member, _paid_checkout, _plan, _subscription_event
from test_checkout_after_deletion import stripe  # noqa: F401  (the fixture)
from test_plan_repointed_after_recovery import _bought, _goes
from test_store_subscriptions_webhook import (  # noqa: F401  (secret is a fixture)
    USER, T0, _DB, _client as _store_client, _event, _post, _seed, secret,
)

DAY_MS = 86_400_000
PAID_HORSES = 10        # the starter_barn plan row the Stripe harness stores (test_barn_plan_buyer_deleted._plan)


def _snapshot(barn):
    """Whether the barn points at a plan, and the horse limit on its stored snapshot."""
    return barn.get("subscription_id") is not None, (barn.get("subscription_entitlements") or {}).get("horses")


def _reads(client, db, barn_id, headers):
    """What each of the three reads says the account may have, as (plan, horse limit) per read."""
    barn = db.barns.find_one({"id": barn_id})
    limits = db.account_usage_limits.find_one({"account_id": barn_id}, {"_id": 0}) or {}
    answer = client.get("/api/billing/usage", headers=headers)
    assert answer.status_code == 200, answer.text
    usage = answer.json()
    return {
        "snapshot": _snapshot(barn),
        "account_usage_limits": (limits.get("plan_code"), limits.get("horse_limit")),
        "billing_usage": (usage["plan_tier_code"], usage["usage"]["horses"]["limit"]),
    }


PAID = {"snapshot": (True, PAID_HORSES), "account_usage_limits": ("starter_barn", PAID_HORSES),
        "billing_usage": ("starter_barn", PAID_HORSES)}


FREE_HORSES = plan_by_code("free")["feature_limits"]["horses"]
FREE = {"snapshot": (False, FREE_HORSES), "account_usage_limits": ("free", FREE_HORSES),
        "billing_usage": ("free", FREE_HORSES)}


def _invoice_paid(sid):
    now = int(time.time())
    return {"id": f"evt_{uuid.uuid4().hex[:12]}", "type": "invoice.paid", "created": now,
            "data": {"object": {"id": f"in_{uuid.uuid4().hex[:8]}", "subscription": sid, "customer": "cus_barn",
                                "amount_paid": 6999, "status": "paid", "status_transitions": {"paid_at": now},
                                "payment_intent": f"pi_{uuid.uuid4().hex[:8]}",
                                "billing_reason": "subscription_cycle"}}}


# --- Stripe ----------------------------------------------------------------------------------------------------------

def test_a_stripe_plan_keeps_its_paid_limits_while_past_due_loses_them_unpaid_and_gets_them_back_when_paid(
        client, isolated_app_database, stripe):  # noqa: F811
    db = isolated_app_database
    barn_id, buyer, headers, sid = _bought(client, db, stripe)
    assert _reads(client, db, barn_id, headers) == PAID
    _goes(client, buyer, barn_id, sid, "past_due")       # Stripe is still retrying: the plan is in force
    assert _reads(client, db, barn_id, headers) == PAID
    _goes(client, buyer, barn_id, sid, "unpaid")         # retries ran out: the account is let go
    assert _reads(client, db, barn_id, headers) == FREE
    _goes(client, buyer, barn_id, sid, "active")         # its open invoice was paid: Stripe makes it active again
    assert _reads(client, db, barn_id, headers) == PAID


def test_a_paid_invoice_alone_restores_nothing_until_the_plans_own_update(
        client, isolated_app_database, stripe):  # noqa: F811
    """Stripe's authority on a plan's limits is the plan's status. Paying its open invoice sends ``invoice.paid`` and
    the plan's update; the payment alone records the payment and grants nothing, and the update grants the limits."""
    db = isolated_app_database
    barn_id, buyer, headers, sid = _bought(client, db, stripe)
    _goes(client, buyer, barn_id, sid, "unpaid")
    answer = client.post(WEBHOOK, json=_invoice_paid(sid))
    assert answer.status_code == 200, answer.text
    assert _reads(client, db, barn_id, headers) == FREE
    assert db.payments.count_documents({"subscription_id": sid, "status": "succeeded"}) == 1
    _goes(client, buyer, barn_id, sid, "active")
    assert _reads(client, db, barn_id, headers) == PAID


def test_a_recovery_event_delivered_twice_restores_the_limits_once(client, isolated_app_database, stripe):  # noqa: F811
    db = isolated_app_database
    barn_id, buyer, headers, sid = _bought(client, db, stripe)
    unpaid = _subscription_event("customer.subscription.updated", buyer, barn_id, sid, status="unpaid",
                                 created_ago=86400)
    answer = client.post(WEBHOOK, json=unpaid)
    assert answer.status_code == 200, answer.text
    assert _reads(client, db, barn_id, headers) == FREE
    back = _subscription_event("customer.subscription.updated", buyer, barn_id, sid, status="active", created_ago=86400)
    for _ in range(2):
        answer = client.post(WEBHOOK, json=back)
        assert answer.status_code == 200, answer.text
        assert _reads(client, db, barn_id, headers) == PAID
    assert db.account_usage_limits.count_documents({"account_id": barn_id}) == 1


def test_a_checkout_return_alone_grants_nothing(client, isolated_app_database, stripe):  # noqa: F811
    """The browser comes back to /billing/success?session_id=… before Stripe's webhook. The reads that page makes
    write nothing, with or without the session id, so the account stays on its free limits until the webhook."""
    db = isolated_app_database
    _plan(db)
    barn_id = _barn(db)
    buyer, headers = _member(db, barn_id, "barn_manager")
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    stripe.subs[sid] = {"id": sid, "customer": "cus_barn", "status": "active",
                        "items": {"data": [{"price": {"id": "price_starter", "unit_amount": 6999}}]}}
    session_id = f"cs_{uuid.uuid4().hex[:10]}"
    stripe.sessions[session_id] = {"id": session_id, "customer": "cus_barn", "status": "complete",
                                   "subscription": sid, "payment_status": "paid"}
    for params in ({}, {"session_id": session_id}):
        assert _me(client, headers, **params)["subscription"] is None
        answer = client.get("/api/billing/usage", headers=headers, params=params)
        assert answer.status_code == 200, answer.text
    # Nothing was written: no plan on the barn, no limits row, and the usage read is on the free plan.
    assert db.barns.find_one({"id": barn_id}).get("subscription_id") is None
    assert db.account_usage_limits.find_one({"account_id": barn_id}) is None
    assert _reads(client, db, barn_id, headers)["billing_usage"][0] == "free"
    answer = client.post(WEBHOOK, json=_paid_checkout(buyer, barn_id, sid))   # the webhook is what grants
    assert answer.status_code == 200, answer.text
    assert _reads(client, db, barn_id, headers) == PAID


# --- the stores ------------------------------------------------------------------------------------------------------

def _store_limits(db):
    barn = db.barns.rows[0]
    limits = db.account_usage_limits.rows[0]
    return {"snapshot": _snapshot(barn),
            "account_usage_limits": (limits.get("plan_code"), limits.get("horse_limit"))}


STORE_PAID = {"snapshot": (True, plan_by_code("starter_barn")["feature_limits"]["horses"]),
              "account_usage_limits": ("starter_barn", plan_by_code("starter_barn")["feature_limits"]["horses"])}
STORE_FREE = {"snapshot": (False, FREE_HORSES), "account_usage_limits": ("free", FREE_HORSES)}


@pytest.mark.parametrize("lost_by", [
    {"kind": "EXPIRATION", "extra": {"expiration_reason": "BILLING_ERROR"}},
    {"kind": "SUBSCRIPTION_PAUSED", "extra": {}},
], ids=["expired_for_billing_error", "paused"])
def test_a_store_plan_lost_after_a_billing_issue_gets_its_paid_limits_back_at_its_renewal(
        secret, lost_by):  # noqa: F811
    db = _DB()
    _seed(db, USER)
    client = _store_client(db)
    assert _post(client, _event("INITIAL_PURCHASE", event_id="e-1", at=T0)).status_code == 200
    assert _store_limits(db) == STORE_PAID
    assert _post(client, _event("BILLING_ISSUE", event_id="e-2", at=T0 + 30 * DAY_MS)).status_code == 200
    assert _store_limits(db) == STORE_PAID                # the store's grace period: still in force
    lost = _event(lost_by["kind"], event_id="e-3", at=T0 + 46 * DAY_MS, **lost_by["extra"])
    assert _post(client, lost).status_code == 200
    assert _store_limits(db) == STORE_FREE
    renewal = _event("RENEWAL", event_id="e-4", at=T0 + 50 * DAY_MS)
    for _ in range(2):                                    # the store sends it again: restored once, the same
        assert _post(client, renewal).status_code == 200
        assert _store_limits(db) == STORE_PAID
    assert len(db.account_usage_limits.rows) == 1

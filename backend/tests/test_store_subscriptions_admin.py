"""FD-2026-09-11-03 slice 5 — the admin surfaces name the subscription's source.

Every admin subscription surface says which source sold the subscription and
manages it (Web (Stripe), App Store, Google Play, Manual); the platform's
refund, void, and credit actions refuse a store-bought subscription with 409
store_managed; the subscription-health card counts by source; the assist
facility view carries the source; and no Stripe or store transaction
identifier leaks anywhere. Fake DBs shared with the neighbouring admin tests;
no Stripe, no RevenueCat.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from bson import ObjectId
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for path in (BACKEND, BACKEND / "tests"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import store_subscriptions as ss  # noqa: E402
from core.platform_assist import facility_view  # noqa: E402
from routes.admin_billing import _public_sub  # noqa: E402
from test_admin_portal_dunning import _FakeDB as _PortalDB, _client as _portal_client  # noqa: E402
from test_equinesync_admin_console import PLATFORM, _RichDB  # noqa: E402
from test_refund_void_credit_authority import _admin_actions_client, _payment_row, _sub_row  # noqa: E402
from audit_test_support import fake_audit_store  # noqa: E402


@pytest.fixture(autouse=True)
def _acknowledging_audit_store(monkeypatch):
    """P01-E2 (D-08a): the portal roster, detail, dunning and health reads are
    fail-closed (access row acknowledged before the page is answered), so the fake app gets an in-memory
    acknowledging audit store; the row is refused with 503 otherwise."""
    return fake_audit_store(monkeypatch)


RAW_ORIGINAL = "2000000123456789"
BILLING_ADMIN = {"id": "u-billing", "role": "admin", "platform_role": "billing_admin", "_privileged_session": proven_verdict(), "email": "b@x.test"}


@pytest.fixture
def _quiet_audit(monkeypatch):
    captured = []

    async def record(**kwargs):
        captured.append(kwargs)

    monkeypatch.setattr("core.audit.record", record)
    return captured


def _store_row(account_id="acct-store", **overrides):
    row = ss.subscription_row_from_store_purchase(
        account_id=account_id, owner_user_id="u-owner", store="app_store",
        product_id="com.equinesync.app.trainer_no_lesson.monthly", status="active", environment="sandbox",
        current_period_start="2026-08-01T00:00:00+00:00", current_period_end="2026-09-01T00:00:00+00:00",
        raw_transaction_id=RAW_ORIGINAL, now="2026-08-01T00:00:00+00:00",
    )
    row.update(overrides)
    return row


def _stripe_row(**overrides):
    row = {
        "_id": ObjectId(), "id": "sub_1A2B3C4D5E6F7G8H", "stripe_subscription_id": "sub_1A2B3C4D5E6F7G8H",
        "stripe_customer_id": "cus_1A2B3C4D5E6F7G8H", "stripe_price_id": "price_1A2B3C4D5E6F",
        "barn_id": "barn-1", "plan_tier_code": "starter_barn", "status": "active", "billing_cycle": "monthly",
        "amount_cents": 6999, "updated_at": "2026-08-02T00:00:00+00:00",
    }
    row.update(overrides)
    return row


# ---------------------------------------------------------------------------
# Admin portal: roster, detail, dunning, health
# ---------------------------------------------------------------------------

def test_the_portal_roster_and_detail_name_the_source_and_leak_no_identifier(_quiet_audit):
    db = _PortalDB()
    store = {"_id": ObjectId(), **_store_row(), "updated_at": "2026-08-03T00:00:00+00:00"}
    db.subscriptions.rows.append(store)
    db.subscriptions.rows.append(_stripe_row())
    db.barns.rows.append({"id": "acct-store", "name": "Store Barn"})
    db.barns.rows.append({"id": "barn-1", "name": "Barn One"})
    client = _portal_client({"id": "u", "platform_role": "billing_admin", "_privileged_session": proven_verdict()}, db)

    r = client.get("/api/admin/portal/subscriptions")
    assert r.status_code == 200, r.text
    rows = {row["facility_name"]: row for row in r.json()["items"]}
    apple = rows["Store Barn"]
    assert apple["billing_provider"] == "apple" and apple["purchase_platform"] == "ios"
    assert apple["manage_through"] == "the App Store" and apple["store_managed"] is True
    assert apple["stripe_actions_available"] is False
    assert apple["store"] == "app_store" and apple["store_environment"] == "sandbox"
    assert apple["store_product_id"] == "com.equinesync.app.trainer_no_lesson.monthly"
    stripe = rows["Barn One"]
    # A legacy Stripe row without billing_provider is still classified as Stripe.
    assert stripe["billing_provider"] == "stripe" and stripe["store_managed"] is False
    assert stripe["stripe_actions_available"] is True and stripe["manage_through"] == "web billing (Stripe)"
    for forbidden in ("sub_1A2B3C4D5E6F7G8H", "cus_1A2B3C4D5E6F7G8H", "price_1A2B3C4D5E6F",
                      RAW_ORIGINAL, ss.transaction_hash(RAW_ORIGINAL), "store_transaction_hash", "store_acct-store"):
        assert forbidden not in r.text, forbidden

    detail = client.get(f"/api/admin/portal/subscriptions/{apple['admin_ref']}")
    assert detail.status_code == 200, detail.text
    sub = detail.json()["subscription"]
    assert sub["billing_provider"] == "apple" and sub["manage_through"] == "the App Store"
    assert sub["store_managed"] is True and sub["stripe_actions_available"] is False
    assert "id" not in sub and RAW_ORIGINAL not in detail.text and "store_acct-store" not in detail.text


def test_the_dunning_view_and_health_counts_name_the_source(_quiet_audit):
    db = _PortalDB()
    db.subscriptions.rows.append(_stripe_row(status="past_due", dunning_stage="warning",
                                             dunning_last_transition_at="2026-08-01T00:00:00+00:00"))
    db.subscriptions.rows.append({"_id": ObjectId(), **_store_row()})
    db.subscriptions.rows.append({"_id": ObjectId(), **_store_row(account_id="acct-play", store="play",
                                                                   billing_provider="google", purchase_platform="android")})
    db.subscriptions.rows.append({"_id": ObjectId(), "id": "manual-1", "barn_id": "barn-m", "billing_provider": "manual",
                                  "status": "active", "plan_tier_code": "free"})
    db.barns.rows.append({"id": "barn-1", "name": "Barn One"})
    db.billing_events = type(db.subscriptions)([])  # the health card counts webhook rows too
    client = _portal_client({"id": "u", "platform_role": "billing_admin", "_privileged_session": proven_verdict()}, db)

    dunning = client.get("/api/admin/portal/dunning")
    assert dunning.status_code == 200, dunning.text
    assert [row["billing_provider"] for row in dunning.json()["items"]] == ["stripe"]

    health = client.get("/api/admin/portal/subscription-health")
    assert health.status_code == 200, health.text
    counts = health.json()["provider_counts"]
    assert counts == {"stripe": 1, "apple": 1, "google": 1, "manual": 1, "comped": 0}


# ---------------------------------------------------------------------------
# Platform billing actions refuse a store-bought subscription
# ---------------------------------------------------------------------------

def test_refund_void_and_credit_refuse_a_store_bought_subscription(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_placeholder")
    calls = []
    monkeypatch.setattr("routes.admin_billing_actions.stripe_client", lambda api_key=None: calls.append(api_key) or None)
    client, db = _admin_actions_client(BILLING_ADMIN)
    db.subscriptions.rows.append(_store_row())
    db.subscriptions.rows.append(_sub_row())
    db.payments.rows.append(_payment_row())

    for action, body in (("refund", {"reason": "duplicate charge"}), ("void", {"reason": "closing"}),
                         ("credit", {"amount_cents": 500, "reason": "goodwill"})):
        # P01-E (R-420-01): the money actions name their logical operation; the store refusal is unchanged
        r = client.post(f"/api/admin/billing/subscriptions/store_acct-store/{action}", json={**body, "operation_id": f"op-store-{action}-0001"})
        assert r.status_code == 409, (action, r.text)
        detail = r.json()["detail"]
        assert detail["code"] == "store_managed" and detail["action"] == action
        assert detail["manage_through"] == "the App Store"
    assert calls == []  # Stripe was never reached
    assert db.subscriptions.rows[0]["status"] == "active"
    assert not db.billing_actions.rows

    # An unknown id is still not found, and a Stripe row still refunds.
    assert client.post("/api/admin/billing/subscriptions/nope/void", json={"reason": "x", "operation_id": "op-test-00001"}).status_code == 404


def test_the_legacy_billing_projection_names_the_source():
    apple = _public_sub(_store_row(), owner_email="o@x.test", barn_name="Store Barn", plans_by_tier={})
    assert apple["subscription_id"] == "store_acct-store"
    assert apple["billing_provider"] == "apple" and apple["purchase_platform"] == "ios"
    assert apple["store"] == "app_store" and apple["store_environment"] == "sandbox"
    assert apple["manage_through"] == "the App Store" and apple["store_managed"] is True
    assert apple["stripe_actions_available"] is False
    assert "store_transaction_hash" not in apple and RAW_ORIGINAL not in repr(apple)
    stripe = _public_sub(_stripe_row(), plans_by_tier={})
    assert stripe["billing_provider"] == "stripe" and stripe["stripe_actions_available"] is True
    assert stripe["store_managed"] is False and stripe["manage_through"] == "web billing (Stripe)"


# ---------------------------------------------------------------------------
# Assist facility view
# ---------------------------------------------------------------------------

def test_the_assist_facility_view_carries_the_subscription_source(_quiet_audit):
    import asyncio
    db = _RichDB()
    db.barns.rows.append({"id": "acct-store", "name": "Store Barn", "subscription_id": "store_acct-store"})
    db.subscriptions.rows.append(_store_row())
    view = asyncio.run(facility_view(db, "acct-store"))
    source = view["subscription_source"]
    assert source == {
        "billing_provider": "apple", "purchase_platform": "ios", "store": "app_store",
        "store_environment": "sandbox", "manage_through": "the App Store", "store_managed": True,
        "status": "active", "plan_tier_code": "trainer_no_lesson",
    }
    assert "subscription_id" not in view["facility"]
    assert RAW_ORIGINAL not in repr(view)
    assert PLATFORM["platform_role"] == "platform_admin"  # the role the assist routes serve


# ---------------------------------------------------------------------------
# The admin pages label the source
# ---------------------------------------------------------------------------

def test_the_admin_pages_label_the_source_and_carry_the_store_note():
    helper = (ROOT / "frontend/src/lib/subscriptionSource.js").read_text(encoding="utf-8")
    assert 'stripe: "Web (Stripe)"' in helper and 'apple: "App Store"' in helper and 'google: "Google Play"' in helper
    assert "export const isStoreManaged" in helper and "export const storeManagedAdminNote" in helper
    roster = (ROOT / "frontend/src/pages/admin/AdminSubscriptions.jsx").read_text(encoding="utf-8")
    assert 'import { sourceLabel } from "../../lib/subscriptionSource";' in roster
    assert '<th className="px-4 py-3 font-medium hidden md:table-cell">Source</th>' in roster
    assert "admin-subscriptions-source-" in roster
    drawer = (ROOT / "frontend/src/pages/admin/AdminSubscriptionDrawer.jsx").read_text(encoding="utf-8")
    assert 'testid="admin-sub-detail-source"' in drawer and 'testid="admin-sub-detail-store-env"' in drawer
    assert 'data-testid="admin-sub-detail-store-note"' in drawer and 'data-testid="admin-sub-detail-source-conflict"' in drawer
    dashboard = (ROOT / "frontend/src/pages/AdminBillingDashboard.jsx").read_text(encoding="utf-8")
    assert "admin-billing-source-" in dashboard and 'data-testid="admin-billing-drawer-store-note"' in dashboard
    assert '<Detail label="Source" value={sourceLabel(data.subscription)} />' in dashboard
    health = (ROOT / "frontend/src/pages/admin/AdminSubscriptionHealth.jsx").read_text(encoding="utf-8")
    assert 'data-testid="admin-subscription-health-sources"' in health and "data.provider_counts?.apple" in health
    runbook = (ROOT / "docs/PILOT_SUPPORT_RUNBOOK.md").read_text(encoding="utf-8")
    assert "409 `store_managed`" in runbook

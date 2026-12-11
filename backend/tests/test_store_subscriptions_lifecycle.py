"""FD-2026-09-11-03 slice 3 — store subscriptions are store-managed.

The dunning engine never touches a store row (no clock, no fee, no Stripe
invoice item, no restriction, no email); access follows the store's grace
period through the status the webhook keeps current; the admin dunning view
never lists one. The account export carries subscription history from both
sources, redacted, and deletion stamps the rows and says whether the
RevenueCat customer must be removed. Retention keeps both sources' rows
outside every purge list, on purpose. Fake DBs, no Stripe, no RevenueCat.
"""
from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for path in (BACKEND, BACKEND / "tests"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import dunning, retention  # noqa: E402
from core import store_subscription_events as ev  # noqa: E402
from core import store_subscriptions as ss  # noqa: E402
from core.account_lifecycle import (  # noqa: E402
    anonymize_and_deactivate_user,
    export_user_data,
    subscription_export_row,
)
from core.entitlements import is_entitlement_active_status  # noqa: E402
from test_account_lifecycle import _FakeDB as _LifecycleDB, _adult  # noqa: E402
from test_admin_portal_dunning import _FakeDB as _AdminDB, _client as _admin_client, _sub_row as _admin_sub_row  # noqa: E402
from test_dunning_engine import _FakeDB as _DunningDB, _FakeStripeClient, _sub_row as _stripe_sub_row  # noqa: E402
import pytest  # noqa: E402
from audit_test_support import fake_audit_store  # noqa: E402


@pytest.fixture(autouse=True)
def _acknowledging_audit_store(monkeypatch):
    """P01-E2 (D-08a): the admin dunning view is a fail-closed read (the
    autouse store in test_admin_portal_dunning does not travel with the import), so the fake app gets an in-memory
    acknowledging audit store; the row is refused with 503 otherwise."""
    return fake_audit_store(monkeypatch)


RAW_ORIGINAL = "2000000123456789"
T0 = 1_780_000_000_000


def _store_row(account_id: str = "barn-store-1", owner: str = "owner-store-1", status: str = "past_due", **overrides):
    row = ss.subscription_row_from_store_purchase(
        account_id=account_id, owner_user_id=owner, store="app_store",
        product_id="com.equinesync.app.trainer_no_lesson.monthly", status=status, environment="sandbox",
        current_period_start="2026-08-01T00:00:00+00:00", current_period_end="2026-09-01T00:00:00+00:00",
        raw_transaction_id=RAW_ORIGINAL, now="2026-08-01T00:00:00+00:00",
    )
    row.update(overrides)
    return row


# ---------------------------------------------------------------------------
# Dunning
# ---------------------------------------------------------------------------

def test_the_dunning_engine_never_touches_a_store_subscription(monkeypatch):
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("core.dunning.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_dunning_proof")
    db = _DunningDB()
    store = _store_row()
    db.subscriptions.rows.append(dict(store))
    db.barns.rows.append({"id": "barn-store-1", "status": "active", "subscription_id": store["id"]})
    start = datetime(2026, 8, 1, tzinfo=timezone.utc)

    async def _run():
        results = []
        for days in (0, 31, 45, 60):
            results.append(await dunning.sync_dunning_state(
                db, subscription_id=store["id"], status="past_due", now=start + timedelta(days=days)))
        return results

    results = asyncio.run(_run())
    assert all(r == {"changed": False, "old_stage": "none", "new_stage": "none", "store_managed": True} for r in results)
    row = db.subscriptions.rows[0]
    assert "dunning_stage" not in row and "dunning_started_at" not in row and "dunning_fee_cents" not in row
    assert row.get("pending_emails") == []
    assert calls == []
    barn = db.barns.rows[0]
    assert "dunning_restricted" not in barn and "dunning_stage" not in barn
    assert dunning.is_store_managed(row) is True
    assert dunning.is_store_managed(_stripe_sub_row()) is False
    assert dunning.is_dunning_access_blocked(barn.get("dunning_stage"), "trainer") is False


def test_the_tick_skips_store_rows_and_still_advances_stripe_rows(monkeypatch):
    monkeypatch.delenv("STRIPE_API_KEY", raising=False)
    db = _DunningDB()
    long_ago = (datetime.now(timezone.utc) - timedelta(days=61)).isoformat()
    db.subscriptions.rows.append(_stripe_sub_row(
        dunning_stage=dunning.STAGE_SUSPENDED, dunning_started_at=long_ago,
        dunning_fee_cents=dunning.REINSTATEMENT_FEE_CENTS,
    ))
    db.subscriptions.rows.append(_store_row())
    db.barns.rows.append({"id": "barn-dunning-1", "status": "active"})
    db.barns.rows.append({"id": "barn-store-1", "status": "active"})

    result = asyncio.run(dunning.run_dunning_tick(db))
    assert result["stats"] == {"scanned": 1, "advanced": 1}
    assert result["store_managed_skipped"] == 1
    assert [t["subscription_id"] for t in result["transitions"]] == ["sub_dunning_1"]
    store = db.subscriptions.rows[1]
    assert "dunning_stage" not in store and "dunning_started_at" not in store
    assert "dunning_stage" not in db.barns.rows[1]


def test_access_follows_the_stores_grace_period_through_the_webhook_states():
    # BILLING_ISSUE keeps the entitlement while the store retries; EXPIRATION ends it.
    billing_issue = ev.parse_revenuecat_webhook({"event": {
        "id": "e1", "type": "BILLING_ISSUE", "app_user_id": "u", "store": "APP_STORE", "environment": "SANDBOX",
        "product_id": "com.equinesync.app.trainer_no_lesson.monthly", "event_timestamp_ms": T0,
        "expiration_ms": T0 + 16 * 86_400_000}})
    expiration = ev.parse_revenuecat_webhook({"event": {
        "id": "e2", "type": "EXPIRATION", "app_user_id": "u", "store": "APP_STORE", "environment": "SANDBOX",
        "product_id": "com.equinesync.app.trainer_no_lesson.monthly", "event_timestamp_ms": T0 + 16 * 86_400_000,
        "expiration_reason": "BILLING_ERROR"}})
    grace = ev.subscription_state_for(billing_issue)
    ended = ev.subscription_state_for(expiration)
    assert grace.status == "past_due" and is_entitlement_active_status(grace.status)
    assert ended.status == "canceled" and not is_entitlement_active_status(ended.status)
    assert ss.is_active(_store_row(status=grace.status)) and not ss.is_active(_store_row(status=ended.status))


def test_the_admin_dunning_view_never_lists_a_store_row():
    db = _AdminDB()
    db.subscriptions.rows.append(_admin_sub_row())
    db.subscriptions.rows.append({"_id": "oid_store", **_store_row()})
    db.barns.rows.append({"id": "barn-1", "name": "Barn One"})
    db.barns.rows.append({"id": "barn-store-1", "name": "Store Barn"})
    client = _admin_client({"id": "u", "platform_role": "billing_admin", "_privileged_session": proven_verdict()}, db)
    r = client.get("/api/admin/portal/dunning")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 1
    assert {row["facility_name"] for row in body["items"]} == {"Barn One"}


# ---------------------------------------------------------------------------
# Account lifecycle
# ---------------------------------------------------------------------------

def _seed_history(db, uid: str):
    db.subscriptions.rows.append({
        "id": "sub_stripe_1", "barn_id": "barn-1", "owner_user_id": uid, "plan_tier_code": "starter_barn",
        "status": "active", "stripe_subscription_id": "sub_stripe_1", "stripe_customer_id": "cus_1",
        "stripe_price_id": "price_1", "billing_cycle": "monthly", "amount_cents": 6999, "currency": "usd",
        "created_at": "2026-07-01T00:00:00+00:00",
    })
    db.subscriptions.rows.append(_store_row(account_id="acct_owner_x", owner=uid, status="active"))
    db.subscriptions.rows.append(_store_row(account_id="acct_other", owner="someone-else", status="active"))
    db.store_billing_events.rows.append({
        "id": "ev-1", "event_id": "ev-1", "event_type": "INITIAL_PURCHASE", "store": "app_store",
        "environment": "sandbox", "event_at": "2026-08-01T00:00:00+00:00", "account_id": "acct_owner_x",
        "processing_status": "ok", "processed_at": "2026-08-01T00:00:01+00:00", "summary": "initial_purchase",
    })
    db.store_billing_events.rows.append({
        "id": "ev-2", "event_id": "ev-2", "event_type": "RENEWAL", "account_id": "acct_other",
        "processing_status": "ok",
    })


def test_the_export_carries_both_sources_redacted_and_deletion_marks_the_rows():
    db = _LifecycleDB()
    user = _adult()
    db.users.rows.append(dict(user))
    _seed_history(db, user["id"])

    export = asyncio.run(export_user_data(db, user))
    history = export["subscription_history"]
    assert [row["billing_provider"] for row in history["subscriptions"]] == ["stripe", "apple"]
    stripe_row, store_row = history["subscriptions"]
    assert stripe_row["manage_through"] == "web billing (Stripe)" and stripe_row["plan_tier_code"] == "starter_barn"
    assert store_row["manage_through"] == "the App Store" and store_row["purchase_platform"] == "ios"
    assert store_row["store_product_id"] == "com.equinesync.app.trainer_no_lesson.monthly"
    assert store_row["account_id"] == "acct_owner_x" and store_row["store_environment"] == "sandbox"
    assert [e["event_type"] for e in history["store_billing_events"]] == ["INITIAL_PURCHASE"]
    flat = repr(export)
    for forbidden in ("sub_stripe_1", "cus_1", "price_1", RAW_ORIGINAL, ss.transaction_hash(RAW_ORIGINAL),
                      "store_transaction_hash", "summary", "someone-else"):
        assert forbidden not in flat, forbidden

    result = asyncio.run(anonymize_and_deactivate_user(db, user, performed_by=user, reason="test"))
    assert result["subscription_rows_marked"] == 2
    assert result["store_subscription_rows"] == 1
    assert result["revenuecat_customer_deletion_required"] is True
    marked = [row for row in db.subscriptions.rows if row.get("owner_deleted_at")]
    assert {row["id"] for row in marked} == {"sub_stripe_1", "store_acct_owner_x"}
    untouched = next(row for row in db.subscriptions.rows if row["id"] == "store_acct_other")
    assert "owner_deleted_at" not in untouched
    # The rows themselves stay: status, plan, and provider fields are intact.
    kept = next(row for row in db.subscriptions.rows if row["id"] == "store_acct_owner_x")
    assert kept["status"] == "active" and kept["billing_provider"] == "apple" and kept["owner_user_id"] == user["id"]


def test_deleting_an_account_without_store_history_needs_no_revenuecat_step():
    db = _LifecycleDB()
    user = _adult()
    db.users.rows.append(dict(user))
    result = asyncio.run(anonymize_and_deactivate_user(db, user, performed_by=user, reason=None))
    assert result["subscription_rows_marked"] == 0
    assert result["store_subscription_rows"] == 0
    assert result["revenuecat_customer_deletion_required"] is False
    export = asyncio.run(export_user_data(db, user))
    assert export["subscription_history"] == {"subscriptions": [], "store_billing_events": []}


def test_the_export_row_shape_is_closed():
    row = subscription_export_row(_store_row())
    assert set(row) == {
        "plan_tier_code", "status", "purchase_platform", "billing_cycle", "amount_cents", "currency",
        "current_period_start", "current_period_end", "trial_end", "cancel_at_period_end", "canceled_at",
        "store", "store_product_id", "store_environment", "created_at", "updated_at", "last_event_at",
        "account_id", "billing_provider", "manage_through",
    }


# ---------------------------------------------------------------------------
# Retention: parity between the two sources, and the documents say so
# ---------------------------------------------------------------------------

def test_retention_keeps_both_sources_subscription_rows_outside_every_purge_list():
    every_list = (
        set(retention.SOFT_DELETE_COLLECTIONS) | set(retention.LEGAL_RECORD_COLLECTIONS)
        | set(retention.DELETED_ACCOUNT_COLLECTIONS)
    )
    for name in ("subscriptions", "billing_events", "store_billing_events", "account_subscriptions"):
        assert name not in every_list, name
    doc = (ROOT / "docs" / "DATA_RETENTION_JOB.md").read_text(encoding="utf-8")
    assert "`store_billing_events` holds the RevenueCat webhook claims beside Stripe's `billing_events`" in doc
    assert "revenuecat_customer_deletion_required" in doc
    support = (ROOT / "docs" / "PILOT_SUPPORT_RUNBOOK.md").read_text(encoding="utf-8")
    assert "A store subscription is never in dunning" in support
    assert "revenuecat_customer_deletion_required: true" in support

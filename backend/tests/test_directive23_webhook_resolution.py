"""Directive 23 (23 Sep 2026) webhook findings, in-process.

The founder's live proof left five of six events stuck: the subscription,
invoice and payment-intent events carried no tenant metadata (only the
Checkout Session did), the period fields were blank (the pinned Stripe API
version keeps the period on the subscription item), and payment_intent.succeeded
crashed on `last_payment_error: null`. These tests pin each fix.
"""
from __future__ import annotations

import asyncio

from bson import ObjectId

from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes.admin_billing_actions import build_router as build_admin_billing_actions_router
from routes.subscriptions_webhook_handlers import process_event
from tests.test_stripe_test_mode_activation_proof import _Collection, _FakeDB
from audit_test_support import fake_audit_store  # noqa: E402
from idempotency_test_support import auto_keyed  # noqa: E402
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)


def _event(event_type: str, obj: dict, event_id: str) -> dict:
    return {"id": event_id, "type": event_type, "created": 1790000100, "data": {"object": obj}}


def _seed_local_sub(db: _FakeDB, sub_id: str = "sub_d23", cus: str = "cus_d23") -> None:
    db.subscriptions.rows.append({
        "id": sub_id, "stripe_subscription_id": sub_id, "stripe_customer_id": cus,
        "stripe_price_id": "price_test_starter_monthly", "barn_id": "barn-stripe-proof",
        "owner_user_id": "admin-1", "plan_tier_code": "starter_barn", "status": "active",
        "pending_emails": [], "created_at": "x", "entitlements_snapshot": {},
    })


def test_subscription_created_resolves_from_its_own_metadata_and_item_period():
    """No local row yet (the event beat checkout.session.completed): the
    barn comes from the subscription's metadata, the period from the item."""
    db = _FakeDB()
    obj = {
        "id": "sub_d23_first", "customer": "cus_d23", "status": "active",
        "metadata": {"barn_id": "barn-stripe-proof", "plan_tier_code": "starter_barn",
                     "billing_cycle": "monthly", "owner_user_id": "admin-1"},
        "items": {"data": [{
            "price": {"id": "price_test_starter_monthly", "unit_amount": 7900},
            "current_period_start": 1790000000, "current_period_end": 1792592000,
        }]},
    }
    status, body = asyncio.run(process_event(db, _event("customer.subscription.created", obj, "evt_d23_sub")))
    assert status == 200, body
    assert body["handled"] is True
    row = db.subscriptions.rows[0]
    assert row["barn_id"] == "barn-stripe-proof"
    assert row["amount_cents"] == 7900
    assert row["current_period_end"] and row["current_period_end"].startswith("2026-10")
    assert row["current_period_start"] and row["current_period_start"].startswith("2026-09")


def test_invoice_paid_resolves_under_the_parent_shape():
    db = _FakeDB()
    _seed_local_sub(db)
    obj = {
        "id": "in_d23", "customer": "cus_d23", "status": "paid", "amount_paid": 1499, "currency": "usd",
        "parent": {"type": "subscription_details", "subscription_details": {"subscription": "sub_d23"}},
        "status_transitions": {"paid_at": 1790000050},
    }
    status, body = asyncio.run(process_event(db, _event("invoice.paid", obj, "evt_d23_inv")))
    assert status == 200, body
    inv = db.subscription_invoices.rows[0]
    assert inv["subscription_id"] == "sub_d23"
    assert inv["barn_id"] == "barn-stripe-proof"
    assert inv["paid_at"]


def test_invoice_created_before_any_local_row_resolves_from_subscription_metadata():
    db = _FakeDB()
    obj = {
        "id": "in_d23_early", "customer": "cus_unknown", "status": "draft", "amount_due": 1499, "currency": "usd",
        "parent": {"type": "subscription_details", "subscription_details": {
            "subscription": "sub_not_yet_local", "metadata": {"barn_id": "barn-stripe-proof"}}},
    }
    status, body = asyncio.run(process_event(db, _event("invoice.created", obj, "evt_d23_inv_early")))
    assert status == 200, body
    assert db.subscription_invoices.rows[0]["barn_id"] == "barn-stripe-proof"


def test_payment_intent_succeeded_with_null_last_payment_error_and_latest_charge():
    db = _FakeDB()
    _seed_local_sub(db)
    obj = {
        "id": "pi_d23", "customer": "cus_d23", "amount": 1499, "currency": "usd",
        "invoice": None, "last_payment_error": None,
        "latest_charge": {"id": "ch_d23", "payment_method_details": {"card": {"brand": "visa", "last4": "4242"}}},
    }
    status, body = asyncio.run(process_event(db, _event("payment_intent.succeeded", obj, "evt_d23_pi")))
    assert status == 200, body
    assert body["handled"] is True
    pay = db.payments.rows[0]
    assert pay["status"] == "succeeded"
    assert pay["failure_message"] is None
    assert pay["payment_method_last4"] == "4242"
    assert pay["barn_id"] == "barn-stripe-proof"
    assert db.billing_events.rows[0]["processing_status"] == "ok"


def test_subscription_updated_with_cancel_at_timestamp_reads_as_cancel_at_period_end():
    """A portal cancellation under the newer API shape: `cancel_at` set, the
    boolean absent. The row must say the subscription ends at period end."""
    db = _FakeDB()
    _seed_local_sub(db)
    obj = {
        "id": "sub_d23", "customer": "cus_d23", "status": "active",
        "cancel_at": 1792592000, "canceled_at": 1790010000,
        "items": {"data": [{"price": {"id": "price_test_starter_monthly", "unit_amount": 1499},
                             "current_period_start": 1790000000, "current_period_end": 1792592000}]},
    }
    status, body = asyncio.run(process_event(db, _event("customer.subscription.updated", obj, "evt_d23_cancel")))
    assert status == 200, body
    row = db.subscriptions.rows[0]
    assert row["cancel_at_period_end"] is True
    assert row["cancel_at"] and row["cancel_at"].startswith("2026-10")
    assert row["canceled_at"] and row["canceled_at"].startswith("2026-09")
    assert row["status"] == "active"


def test_subscription_updated_without_any_cancellation_reads_as_renewing():
    db = _FakeDB()
    _seed_local_sub(db)
    obj = {
        "id": "sub_d23", "customer": "cus_d23", "status": "active",
        "cancel_at": None, "cancel_at_period_end": False,
        "items": {"data": [{"price": {"id": "price_test_starter_monthly", "unit_amount": 1499}}]},
    }
    status, body = asyncio.run(process_event(db, _event("customer.subscription.updated", obj, "evt_d23_renew")))
    assert status == 200, body
    row = db.subscriptions.rows[0]
    assert row["cancel_at_period_end"] is False
    assert row["cancel_at"] is None


def _admin_client(db: _FakeDB, user: dict) -> TestClient:
    db.billing_actions = _Collection([])

    async def get_current_user():
        return dict(user)
    app = FastAPI()
    app.include_router(build_admin_billing_actions_router(db=db, get_current_user=get_current_user), prefix="/api")
    return auto_keyed(TestClient(app))


def test_operator_resync_rewrites_a_wrongly_mapped_row_from_stripe(monkeypatch):
    """The founder's case: the row says renewing, Stripe says cancels at
    period end, and Stripe's resend is answered as already handled. The
    resync reads Stripe and writes through the update handler."""
    fake_audit_store(monkeypatch)
    db = _FakeDB()
    _seed_local_sub(db)
    db.subscriptions.rows[0]["cancel_at_period_end"] = False
    stripe_obj = {
        "id": "sub_d23", "customer": "cus_d23", "status": "active",
        "cancel_at": 1792592000, "cancel_at_period_end": False, "canceled_at": 1790010000,
        "items": {"data": [{"price": {"id": "price_test_starter_monthly", "unit_amount": 1499},
                             "current_period_start": 1790000000, "current_period_end": 1792592000}]},
    }
    monkeypatch.setattr("routes.subscriptions_webhook_handlers._retrieve_stripe_subscription", lambda sid: stripe_obj)
    client = _admin_client(db, {"id": "founder-1", "role": "admin", "platform_role": "super_admin", "_privileged_session": proven_verdict(), "email": "f@x"})

    r = client.post("/api/admin/billing/subscriptions/sub_d23/resync")

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["subscription"]["cancel_at_period_end"] is True
    assert body["subscription"]["amount_cents"] == 1499
    assert db.subscriptions.rows[0]["cancel_at_period_end"] is True
    assert db.subscriptions.rows[0]["cancel_at"].startswith("2026-10")
    assert any(row["action"] == "resync" for row in db.billing_actions.rows)


def test_operator_resync_needs_platform_billing_authority(monkeypatch):
    db = _FakeDB()
    _seed_local_sub(db)
    monkeypatch.setattr("routes.subscriptions_webhook_handlers._retrieve_stripe_subscription",
                        lambda sid: (_ for _ in ()).throw(AssertionError("Stripe must not be called")))
    client = _admin_client(db, {"id": "mgr-1", "role": "barn_manager", "email": "m@x"})
    r = client.post("/api/admin/billing/subscriptions/sub_d23/resync")
    assert r.status_code == 403, r.text
    assert db.subscriptions.rows[0].get("cancel_at_period_end") is None


# ---------------------------------------------------------------------------
# FD-2026-09-24-33: the generic repair path and the operator note
# ---------------------------------------------------------------------------

def test_generic_resync_rewrites_a_paid_invoice_from_stripe(monkeypatch):
    fake_audit_store(monkeypatch)
    db = _FakeDB()
    _seed_local_sub(db)
    stripe_invoice = {
        "id": "in_d23_paid", "customer": "cus_d23", "status": "paid", "amount_paid": 1499, "currency": "usd",
        "parent": {"type": "subscription_details", "subscription_details": {"subscription": "sub_d23"}},
        "status_transitions": {"paid_at": 1790000050},
    }
    monkeypatch.setattr("routes.subscriptions_webhook_handlers._retrieve_stripe_invoice", lambda iid: stripe_invoice)
    client = _admin_client(db, {"id": "founder-1", "role": "admin", "platform_role": "super_admin", "_privileged_session": proven_verdict(), "email": "f@x"})
    r = client.post("/api/admin/billing/resync", json={"kind": "invoice", "stripe_id": "in_d23_paid"})
    assert r.status_code == 200, r.text
    body = r.json()["object"]
    assert body["kind"] == "invoice" and body["event_type"] == "invoice.paid" and body["paid_at"]
    assert db.subscription_invoices.rows[0]["barn_id"] == "barn-stripe-proof"
    assert any(row["action"] == "resync" and row["kind"] == "invoice" for row in db.billing_actions.rows)


def test_generic_resync_rewrites_a_succeeded_payment_intent_and_refuses_an_unsettled_one(monkeypatch):
    fake_audit_store(monkeypatch)
    db = _FakeDB()
    _seed_local_sub(db)
    intents = {
        "pi_d23_ok": {"id": "pi_d23_ok", "customer": "cus_d23", "status": "succeeded", "amount": 1499, "currency": "usd",
                      "invoice": None, "last_payment_error": None,
                      "latest_charge": {"id": "ch_x", "payment_method_details": {"card": {"brand": "visa", "last4": "4242"}}}},
        "pi_d23_pending": {"id": "pi_d23_pending", "customer": "cus_d23", "status": "processing", "amount": 1499, "currency": "usd"},
    }
    monkeypatch.setattr("routes.subscriptions_webhook_handlers._retrieve_stripe_payment_intent", lambda pid: intents[pid])
    client = _admin_client(db, {"id": "founder-1", "role": "admin", "platform_role": "super_admin", "_privileged_session": proven_verdict(), "email": "f@x"})
    ok = client.post("/api/admin/billing/resync", json={"kind": "payment_intent", "stripe_id": "pi_d23_ok"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["object"]["status"] == "succeeded"
    assert db.payments.rows[0]["payment_method_last4"] == "4242"
    pending = client.post("/api/admin/billing/resync", json={"kind": "payment_intent", "stripe_id": "pi_d23_pending"})
    assert pending.status_code == 409, pending.text
    assert client.post("/api/admin/billing/resync", json={"kind": "charge", "stripe_id": "ch_x"}).status_code == 422


def test_generic_resync_needs_platform_billing_authority(monkeypatch):
    db = _FakeDB()
    monkeypatch.setattr("routes.subscriptions_webhook_handlers._retrieve_stripe_invoice",
                        lambda iid: (_ for _ in ()).throw(AssertionError("Stripe must not be called")))
    client = _admin_client(db, {"id": "mgr-1", "role": "barn_manager", "email": "m@x"})
    assert client.post("/api/admin/billing/resync", json={"kind": "invoice", "stripe_id": "in_x"}).status_code == 403


def test_operator_note_on_a_webhook_event_row_is_stored_and_audited(monkeypatch):
    store = fake_audit_store(monkeypatch)
    db = _FakeDB()
    oid = ObjectId()
    db.billing_events.rows.append({"_id": oid, "id": "evt_aug", "stripe_event_id": "evt_aug", "event_type": "invoice.voided",
                                   "processing_status": "unknown_event", "retry_count": 0})
    client = _admin_client(db, {"id": "founder-1", "role": "admin", "platform_role": "super_admin", "_privileged_session": proven_verdict(), "email": "f@x"})
    ref = f"ae_{oid}"
    r = client.post(f"/api/admin/billing/webhook-events/{ref}/note", json={"note": "19 Aug: unknown event type at the time; no action."},
                    headers={"Idempotency-Key": "note-19-aug"})
    assert r.status_code == 200, r.text
    assert [a["action"] for a in store.rows] == ["admin.billing.webhook_event_note.intent", "admin.billing.webhook_event_note"]
    row = db.billing_events.rows[0]
    assert row["operator_note"].startswith("19 Aug") and row["operator_note_at"] and row["operator_note_by"] == "founder-1"
    assert row["processing_status"] == "unknown_event"  # annotated, never cleared
    assert client.post(f"/api/admin/billing/webhook-events/{ref}/note", json={"note": ""}).status_code == 422
    assert client.post("/api/admin/billing/webhook-events/ae_nothex/note", json={"note": "x"}).status_code == 404
    gone = client.post(f"/api/admin/billing/webhook-events/ae_{ObjectId()}/note", json={"note": "x"},
                       headers={"Idempotency-Key": "note-no-event"})
    assert gone.status_code == 404, gone.text
    denied = _admin_client(db, {"id": "mgr-1", "role": "barn_manager", "email": "m@x"})
    assert denied.post(f"/api/admin/billing/webhook-events/{ref}/note", json={"note": "x"}).status_code == 403

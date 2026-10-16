"""Real signature verification and Mongo state; no Stripe or mail provider calls."""
import asyncio
import hashlib
import hmac
import json
import secrets
import time
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI

from core import invoice_financial_commands as commands
from core import trainer_billing_authority as tba
from core import trainer_invoice_payments as payments
from routes.trainer_billing_packages import build_router
from tests.test_trainer_billing_authority import scenario
from tests.test_trainer_invoice_payments import setup


def signed_client(db, monkeypatch):
    secret = "whsec_" + secrets.token_hex(32)  # Ephemeral local test signer only.
    monkeypatch.setenv("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", secret)
    monkeypatch.delenv("STRIPE_TRAINER_PACKAGE_CONNECT_WEBHOOK_SECRET", raising=False)
    monkeypatch.setenv("ENVIRONMENT", "production")  # Exercise fail-closed route.
    async def no_authenticated_dependency():
        raise AssertionError("The signed callback must not require a user session")
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=no_authenticated_dependency), prefix="/api")
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test"), secret


def signature(payload, secret):
    timestamp = int(time.time())
    digest = hmac.new(secret.encode(), str(timestamp).encode() + b"." + payload, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


async def post_event(client, secret, event, *, tamper=False, omit_signature=False):
    payload = json.dumps(event, separators=(",", ":")).encode()
    headers = {"Content-Type": "application/json", "Stripe-Signature": signature(payload, secret)}
    if omit_signature:
        headers.pop("Stripe-Signature")
    return await client.post("/api/webhook/stripe-trainer-packages", content=payload + (b" " if tamper else b""), headers=headers)


async def checkout(c, db, actors, holder, monkeypatch, rail):
    binding, invoice_id = await setup(c, db, actors, holder, monkeypatch)
    create = Mock(return_value={"id": "cs_signed_agreement", "url": "https://checkout.stripe.com/test"})
    monkeypatch.setattr(payments, "stripe_client", lambda *_: SimpleNamespace(v1=SimpleNamespace(checkout=SimpleNamespace(sessions=SimpleNamespace(create=create)))))
    response = await c.post(f"/api/billing/trainer-invoices/{invoice_id}/checkout", json={"payment_rail": rail})
    assert response.status_code == 200, response.text
    params = create.call_args.kwargs["params"]
    assert params["payment_intent_data"]["transfer_data"]["destination"] == "acct_trainer"
    obj = {"id": "cs_signed_agreement", "object": "checkout.session", "payment_intent": "pi_signed_agreement",
           "amount_total": params["line_items"][0]["price_data"]["unit_amount"], "currency": "usd", "metadata": params["metadata"]}
    return binding, invoice_id, obj, create


def event(name, kind, obj, **values):
    return {"id": name, "object": "event", "livemode": False, "type": kind, "data": {"object": {**obj, **values}}}


async def no_package_effects(db):
    assert await db.trainer_package_purchases.count_documents({}) == 0
    assert await db.trainer_package_billing_events.count_documents({}) == 0


@pytest.mark.parametrize("rail", ["card", "bank_transfer"])
def test_signed_agreement_dispatch_settles_exact_invoice_once_without_package_credits(monkeypatch, rail):
    async def run(c, db, actors, holder):
        binding, invoice_id, obj, create = await checkout(c, db, actors, holder, monkeypatch, rail)
        webhook, secret = signed_client(db, monkeypatch)
        async with webhook:
            if rail == "bank_transfer":
                pending = event("evt_signed_pending", "checkout.session.completed", obj, payment_status="unpaid")
                assert (await post_event(webhook, secret, pending)).status_code == 200
                row = await db.invoices.find_one({"id": invoice_id})
                assert row["status"] == "open" and row["settlement_status"] == "processing"
                assert row["financial_command"] and row["financial_ledger"]["entries"] == []
            kind = "checkout.session.completed" if rail == "card" else "checkout.session.async_payment_succeeded"
            paid = event("evt_signed_settled", kind, obj, payment_status="paid")
            assert (await post_event(webhook, secret, paid)).json() == {"ok": True}
            assert (await post_event(webhook, secret, paid)).json() == {"ok": True, "duplicate": True}
        row = await db.invoices.find_one({"id": invoice_id})
        assert row["status"] == "paid" and row["settlement_status"] == "settled" and row["financial_command"] is None
        assert len(row["financial_ledger"]["entries"]) == 1
        entry = row["financial_ledger"]["entries"][0]
        assert entry["amount_cents"] == 30000 and entry["charged_cents"] == obj["amount_total"]
        assert entry["destination_account"] == "acct_trainer"
        receipt = await db[commands.COLLECTION].find_one({"_id": obj["metadata"]["financial_command_id"]})
        assert receipt["state"] == "settled"
        assert (await db[tba.PROGRAMS].find_one({"id": binding["program_id"]})).get("authority_command") is None
        observed = await db.trainer_agreement_billing_events.find_one({"id": paid["id"]})
        assert observed["processing_status"] == "ok" and observed["summary"] == "trainer_invoice_settled"
        assert observed["resource_id"] == invoice_id and observed["livemode"] is False
        assert create.call_count == 1
        await no_package_effects(db)
    asyncio.run(scenario(run, monkeypatch))


def test_signed_expiry_releases_exact_claim_and_allows_one_new_checkout(monkeypatch):
    async def run(c, db, actors, holder):
        binding, invoice_id, obj, create = await checkout(c, db, actors, holder, monkeypatch, "bank_transfer")
        webhook, secret = signed_client(db, monkeypatch)
        async with webhook:
            expired = event("evt_signed_expired", "checkout.session.expired", obj, status="expired", payment_status="unpaid")
            assert (await post_event(webhook, secret, expired)).json() == {"ok": True}
            assert (await post_event(webhook, secret, expired)).json() == {"ok": True, "duplicate": True}
        row = await db.invoices.find_one({"id": invoice_id})
        assert row["status"] == "open" and row["financial_ledger"]["entries"] == []
        assert row["stripe_checkout_session_id"] is None and row["last_expired_checkout_session_id"] == obj["id"]
        assert row["financial_command"] is None and row["payment_attempt_status"] == "expired"
        receipt = await db[commands.COLLECTION].find_one({"_id": obj["metadata"]["financial_command_id"]})
        assert receipt["state"] == "expired"
        assert (await db[tba.PROGRAMS].find_one({"id": binding["program_id"]})).get("authority_command") is None
        create.return_value = {"id": "cs_signed_replacement", "url": "https://checkout.stripe.com/test"}
        response = await c.post(f"/api/billing/trainer-invoices/{invoice_id}/checkout", json={"payment_rail": "card"})
        assert response.status_code == 200, response.text
        assert create.call_count == 2
        replacement = await db.invoices.find_one({"id": invoice_id})
        assert replacement["stripe_checkout_session_id"] == "cs_signed_replacement"
        assert (await c.post(f"/api/billing/trainer-invoices/{invoice_id}/checkout", json={"payment_rail": "card"})).status_code == 409
        assert create.call_count == 2
        webhook, secret = signed_client(db, monkeypatch)
        async with webhook:
            assert (await post_event(webhook, secret, expired)).json() == {"ok": True, "duplicate": True}
            stale = {**expired, "id": "evt_stale_expiry_after_replacement"}
            assert (await post_event(webhook, secret, stale)).status_code == 200
        assert replacement == await db.invoices.find_one({"id": invoice_id})
        assert (await db.trainer_agreement_billing_events.find_one({"id": stale["id"]}))["summary"] == "trainer_invoice_binding_mismatch"
        await no_package_effects(db)
    asyncio.run(scenario(run, monkeypatch))


@pytest.mark.parametrize("invalid", ["wrong_signer", "modified_payload", "missing_header"])
def test_unsigned_or_modified_agreement_callback_cannot_touch_invoice_or_ledgers(monkeypatch, invalid):
    async def run(c, db, actors, holder):
        _, invoice_id, obj, _ = await checkout(c, db, actors, holder, monkeypatch, "card")
        before = await db.invoices.find_one({"id": invoice_id})
        webhook, secret = signed_client(db, monkeypatch)
        async with webhook:
            paid = event("evt_signed_rejected", "checkout.session.completed", obj, payment_status="paid")
            response = await post_event(webhook, "different-local-signer" if invalid == "wrong_signer" else secret, paid, tamper=invalid == "modified_payload", omit_signature=invalid == "missing_header")
            assert response.status_code == 400
        assert before == await db.invoices.find_one({"id": invoice_id})
        assert await db.trainer_agreement_billing_events.count_documents({}) == 0
        await no_package_effects(db)
    asyncio.run(scenario(run, monkeypatch))


def test_signed_wrong_amount_is_recorded_failed_without_settlement(monkeypatch):
    async def run(c, db, actors, holder):
        _, invoice_id, obj, _ = await checkout(c, db, actors, holder, monkeypatch, "bank_transfer")
        before = await db.invoices.find_one({"id": invoice_id})
        webhook, secret = signed_client(db, monkeypatch)
        async with webhook:
            wrong = event("evt_signed_wrong_amount", "checkout.session.async_payment_succeeded", obj, payment_status="paid", amount_total=obj["amount_total"] + 1)
            assert (await post_event(webhook, secret, wrong)).status_code == 200
        assert before == await db.invoices.find_one({"id": invoice_id})
        observed = await db.trainer_agreement_billing_events.find_one({"id": wrong["id"]})
        assert observed["processing_status"] == "failed" and observed["summary"] == "trainer_invoice_amount_mismatch"
        await no_package_effects(db)
    asyncio.run(scenario(run, monkeypatch))


def test_signed_ach_return_retains_service_debt_and_records_fee_once(monkeypatch):
    async def run(c, db, actors, holder):
        _, invoice_id, obj, _ = await checkout(c, db, actors, holder, monkeypatch, "bank_transfer")
        webhook, secret = signed_client(db, monkeypatch)
        async with webhook:
            returned = event("evt_signed_return", "checkout.session.async_payment_failed", obj, payment_status="unpaid")
            assert (await post_event(webhook, secret, returned)).json() == {"ok": True}
            assert (await post_event(webhook, secret, returned)).json() == {"ok": True, "duplicate": True}
        row = await db.invoices.find_one({"id": invoice_id})
        assert row["status"] == "open" and row["settlement_status"] == "returned" and row["financial_command"] is None
        assert payments.position(row)["remaining_service_cents"] == 30000
        assert payments.position(row)["returned_fee_due_cents"] == 2500
        assert len(row["financial_ledger"]["entries"]) == 1
        assert not payments.project_invoice(row)["collectable"]
        await no_package_effects(db)
    asyncio.run(scenario(run, monkeypatch))


def test_signed_expiry_retry_finishes_claim_after_receipt_write_failure(monkeypatch):
    async def run(c, db, actors, holder):
        from motor.motor_asyncio import AsyncIOMotorCollection
        _, invoice_id, obj, _ = await checkout(c, db, actors, holder, monkeypatch, "bank_transfer")
        original_update = AsyncIOMotorCollection.update_one
        failed_once = False
        async def fail_receipt_once(collection, query, update, *args, **kwargs):
            nonlocal failed_once
            if collection.name == commands.COLLECTION and update.get("$set", {}).get("state") == "expired" and not failed_once:
                failed_once = True
                raise RuntimeError("Synthetic receipt-storage interruption")
            return await original_update(collection, query, update, *args, **kwargs)
        monkeypatch.setattr(AsyncIOMotorCollection, "update_one", fail_receipt_once)
        webhook, secret = signed_client(db, monkeypatch)
        async with webhook:
            expired = event("evt_signed_expired_retry", "checkout.session.expired", obj, status="expired", payment_status="unpaid")
            assert (await post_event(webhook, secret, expired)).status_code == 500
            interrupted = await db.invoices.find_one({"id": invoice_id})
            assert interrupted["stripe_checkout_session_id"] is None and interrupted["financial_command"]
            invalid_attempts = [
                ("different_session", "checkout.session.expired", {"id": "cs_different_attempt"}),
                ("different_claim", "checkout.session.expired", {"metadata": {**obj["metadata"], "financial_command_id": "different_claim"}}),
                ("different_program", "checkout.session.expired", {"metadata": {**obj["metadata"], "trainer_program_id": "different_program"}}),
                ("different_invoice", "checkout.session.expired", {"metadata": {**obj["metadata"], "trainer_agreement_invoice_id": "different_invoice"}}),
                ("different_trainer", "checkout.session.expired", {"metadata": {**obj["metadata"], "trainer_user_id": "different_trainer"}}),
                ("paid", "checkout.session.expired", {"payment_status": "paid"}),
                ("not_expired", "checkout.session.expired", {"status": "open"}),
                ("success_event", "checkout.session.async_payment_succeeded", {"payment_status": "paid"}),
            ]
            for name, kind, changes in invalid_attempts:
                invalid_event = event("evt_recovery_reject_" + name, kind, {**obj, "status": "expired", "payment_status": "unpaid", **changes})
                assert (await post_event(webhook, secret, invalid_event)).status_code == 200
                assert interrupted == await db.invoices.find_one({"id": invoice_id}), name
                assert (await db.trainer_agreement_billing_events.find_one({"id": invalid_event["id"]}))["processing_status"] == "failed", name
            assert (await post_event(webhook, secret, expired)).status_code == 200
        row = await db.invoices.find_one({"id": invoice_id})
        assert row["financial_command"] is None
        receipt = await db[commands.COLLECTION].find_one({"_id": obj["metadata"]["financial_command_id"]})
        assert receipt["state"] == "expired"
        observed = await db.trainer_agreement_billing_events.find_one({"id": expired["id"]})
        assert observed["processing_status"] == "ok" and observed["retry_count"] == 1
        assert row["status"] == "open" and row["financial_ledger"]["entries"] == []
        await no_package_effects(db)
    asyncio.run(scenario(run, monkeypatch))

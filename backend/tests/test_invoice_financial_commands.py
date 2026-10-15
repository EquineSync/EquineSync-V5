"""Real loopback Mongo serialization; the payment provider is always fake."""
import asyncio
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from routes.barn_invoice_payments import build_router as webhook_router
from test_designated_adult_payers import scenario, accept, invoice
from test_barn_invoice_payments import _FakeStripeClient


async def setup(c, db, actors, actor, monkeypatch):
    assignment = await accept(c, actors, actor, payer_user_id="mixed")
    actor["value"] = actors["mixed"]
    made = await c.post("/api/invoices", json=invoice(assignment))
    assert made.status_code == 200, made.text
    calls = []
    monkeypatch.setattr("routes.billing.stripe_client", lambda *_: _FakeStripeClient(calls))
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_no_provider")
    return made.json(), calls


async def checkout(c, row):
    return await c.post(f"/api/invoices/{row['id']}/checkout", json={"payer_assignment_version": 1})


def test_two_simultaneous_checkouts_make_exactly_one_provider_session(monkeypatch):
    async def check(c, db, actors, actor):
        row, calls = await setup(c, db, actors, actor, monkeypatch)
        collection_type = type(db.invoices)
        original = collection_type.update_one
        ready, count = asyncio.Event(), 0
        async def barrier(collection, scope, update, *args, **kwargs):
            nonlocal count
            if collection.name == "invoices" and update.get("$inc", {}).get("financial_revision"):
                count += 1
                if count == 2: ready.set()
                await asyncio.wait_for(ready.wait(), 5)
            return await original(collection, scope, update, *args, **kwargs)
        monkeypatch.setattr(collection_type, "update_one", barrier)
        results = await asyncio.gather(checkout(c, row), checkout(c, row))
        assert sorted(r.status_code for r in results) == [200, 409]
        assert len(calls) == 1
        assert await db.invoice_financial_commands.count_documents({}) == 1
        receipt = await db.invoice_financial_commands.find_one({})
        assert receipt["details"]["payer_id"] == "mixed" and receipt["details"]["destination_account_id"] == "acct_test"
        assert receipt["details"]["amount_cents"] == 5250 and receipt["details"]["currency"] == "USD"
        stored = await db.invoices.find_one({"id": row["id"]})
        assert stored["financial_command"]["state"] == "provider_pending"
        assert calls[0]["options"]["idempotency_key"] == f"invoice-checkout:{stored['financial_command']['id']}"
        assert (await checkout(c, row)).status_code == 409
        assert len(calls) == 1
    asyncio.run(scenario(check, monkeypatch))


def test_new_session_expiry_ignores_old_expired_attempt_state():
    from core.invoice_financial_commands import webhook_matches
    row = {"stripe_checkout_session_id": "cs_new", "payment_attempt_status": "expired", "last_expired_checkout_session_id": "cs_old",
           "financial_command": {"kind": "checkout", "session_id": "cs_new", "state": "provider_pending"}}
    assert webhook_matches(row, {"id": "cs_new", "status": "expired", "payment_status": "unpaid"}, expired=True)
    assert not webhook_matches(row, {"id": "cs_old", "status": "expired", "payment_status": "unpaid"}, expired=True)


@pytest.mark.parametrize("writer,body", [("credit", {"amount": 10, "reason": "Approved adjustment"}), ("pay", None), ("void", {"reason": "Canceled services"})])
def test_checkout_claim_blocks_concurrent_financial_writers(monkeypatch, writer, body):
    async def check(c, db, actors, actor):
        row, calls = await setup(c, db, actors, actor, monkeypatch)
        original = type(db.invoices).update_one
        reached, release = asyncio.Event(), asyncio.Event()
        async def pause_claim(collection, scope, update, *args, **kwargs):
            result = await original(collection, scope, update, *args, **kwargs)
            if collection.name == "invoices" and (update.get("$set", {}).get("financial_command") or {}).get("kind") == "checkout":
                reached.set(); await asyncio.wait_for(release.wait(), 5)
            return result
        monkeypatch.setattr(type(db.invoices), "update_one", pause_claim)
        pending = asyncio.create_task(checkout(c, row))
        await asyncio.wait_for(reached.wait(), 5)
        response = await c.post(f"/api/invoices/{row['id']}/{writer}", json=body)
        assert response.status_code == 409, response.text
        assert await db.invoices.count_documents({"credit_for_invoice_id": row["id"]}) == 0
        release.set()
        assert (await pending).status_code == 200
        assert len(calls) == 1
    asyncio.run(scenario(check, monkeypatch))


def test_credit_winning_before_checkout_claim_invalidates_stale_quote(monkeypatch):
    async def check(c, db, actors, actor):
        row, calls = await setup(c, db, actors, actor, monkeypatch)
        original = type(db.invoices).update_one
        reached, release = asyncio.Event(), asyncio.Event()
        async def pause_checkout(collection, scope, update, *args, **kwargs):
            if collection.name == "invoices" and (update.get("$set", {}).get("financial_command") or {}).get("kind") == "checkout":
                reached.set(); await asyncio.wait_for(release.wait(), 5)
            return await original(collection, scope, update, *args, **kwargs)
        monkeypatch.setattr(type(db.invoices), "update_one", pause_checkout)
        pending = asyncio.create_task(checkout(c, row))
        await asyncio.wait_for(reached.wait(), 5)
        response = await c.post(f"/api/invoices/{row['id']}/credit", json={"amount": 10, "reason": "Approved adjustment"})
        assert response.status_code == 200, response.text
        release.set()
        assert (await pending).status_code == 409
        assert calls == []
        listed = (await c.get("/api/billing/my-invoices")).json()
        original_row = next(r for r in listed if r["id"] == row["id"])
        assert "credit" in original_row["financial_projection"]["collection_hold"]
    asyncio.run(scenario(check, monkeypatch))


def test_lost_provider_response_is_durably_held_without_retry(monkeypatch):
    async def check(c, db, actors, actor):
        row, calls = await setup(c, db, actors, actor, monkeypatch)
        def lost(**kwargs):
            calls.append("possible_effect")
            raise RuntimeError("Lost provider response")
        monkeypatch.setattr("routes.billing.stripe_client", lambda *_: SimpleNamespace(v1=SimpleNamespace(checkout=SimpleNamespace(sessions=SimpleNamespace(create=lost)))))
        with pytest.raises(RuntimeError, match="Lost provider"):
            await checkout(c, row)
        assert (await checkout(c, row)).status_code == 409
        assert calls == ["possible_effect"]
        stored = await db.invoices.find_one({"id": row["id"]})
        assert stored["financial_command"]["state"] == "processing"
        assert await db.invoice_financial_commands.count_documents({"state": "processing"}) == 1
    asyncio.run(scenario(check, monkeypatch))


def test_responsibility_revoked_after_claim_is_rechecked_before_provider(monkeypatch):
    async def check(c, db, actors, actor):
        row, calls = await setup(c, db, actors, actor, monkeypatch)
        original = type(db.invoices).update_one
        async def revoke_after_claim(collection, scope, update, *args, **kwargs):
            result = await original(collection, scope, update, *args, **kwargs)
            if collection.name == "invoices" and update.get("$inc", {}).get("financial_revision"):
                await db.billing_responsibilities.update_one({"id": row["payer_assignment_id"]}, {"$set": {"status": "revoked"}, "$inc": {"version": 1}})
            return result
        monkeypatch.setattr(type(db.invoices), "update_one", revoke_after_claim)
        response = await checkout(c, row)
        assert response.status_code == 404, response.text
        assert calls == []
        assert (await db.invoices.find_one({"id": row["id"]}))["financial_command"] is None
        assert await db.invoice_financial_commands.count_documents({"state": "rejected"}) == 1
    asyncio.run(scenario(check, monkeypatch))


def test_only_exact_checkout_webhook_can_clear_claim_and_confirm_payment(monkeypatch):
    async def check(c, db, actors, actor):
        row, calls = await setup(c, db, actors, actor, monkeypatch)
        assert (await checkout(c, row)).status_code == 200
        app = FastAPI(); app.include_router(webhook_router(db=db), prefix="/api")
        monkeypatch.delenv("STRIPE_BARN_INVOICE_WEBHOOK_SECRET", raising=False)
        monkeypatch.delenv("STRIPE_BARN_INVOICE_CONNECT_WEBHOOK_SECRET", raising=False)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as hook:
            for session, expected in [("cs_unrelated", "open"), ("cs_test_barn_1", "paid")]:
                response = await hook.post("/api/webhook/stripe-barn-invoices", json={"id": f"evt_{session}", "type": "checkout.session.completed",
                    "data": {"object": {"id": session, "payment_intent": "pi_test", "payment_status": "paid", "amount_total": 5250, "currency": "usd",
                                        "metadata": {"equinesync_invoice_id": row["id"]}}}})
                assert response.status_code == 200, response.text
                current = await db.invoices.find_one({"id": row["id"]})
                assert current["status"] == expected
            assert current["financial_command"] is None
            assert await db.invoice_financial_commands.count_documents({"state": "settled"}) == 1
        assert len(calls) == 1
    asyncio.run(scenario(check, monkeypatch))


def test_early_callback_is_retryable_and_paid_cleanup_recovers_without_provider_replay(monkeypatch):
    async def check(c, db, actors, actor):
        from core import invoice_financial_commands as commands
        row, calls = await setup(c, db, actors, actor, monkeypatch)
        command = await commands.claim(db, row, actor_id="mixed", kind="checkout")
        app = FastAPI(); app.include_router(webhook_router(db=db), prefix="/api")
        monkeypatch.delenv("STRIPE_BARN_INVOICE_WEBHOOK_SECRET", raising=False)
        monkeypatch.delenv("STRIPE_BARN_INVOICE_CONNECT_WEBHOOK_SECRET", raising=False)
        event = {"id": "early_event", "type": "checkout.session.completed", "data": {"object": {
            "id": "cs_exact", "payment_intent": "pi_exact", "payment_status": "paid", "amount_total": 5250,
            "currency": "usd", "metadata": {"equinesync_invoice_id": row["id"]}}}}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as hook:
            assert (await hook.post("/api/webhook/stripe-barn-invoices", json=event)).status_code == 200
            assert (await db.invoices.find_one({"id": row["id"]}))["status"] == "open"
            assert (await db.barn_invoice_billing_events.find_one({"id": "early_event"}))["processing_status"] == "failed"
            await db.invoices.update_one({"id": row["id"]}, {"$set": {"stripe_checkout_session_id": "cs_exact", "amount_charged_cents": 5250}})
            await commands.finish(db, row, command, state="provider_pending", session_id="cs_exact", release=False)
            # A previous terminal delivery wrote paid but stopped before claim
            # cleanup. Its exact retry must finish the durable claim safely.
            await db.invoices.update_one({"id": row["id"]}, {"$set": {"status": "paid"}})
            assert (await hook.post("/api/webhook/stripe-barn-invoices", json=event)).status_code == 200
            assert (await db.invoices.find_one({"id": row["id"]}))["financial_command"] is None
        assert calls == []
    asyncio.run(scenario(check, monkeypatch))


def test_verified_unpaid_expiry_allows_a_new_explicit_attempt_without_replay(monkeypatch):
    async def check(c, db, actors, actor):
        row, calls = await setup(c, db, actors, actor, monkeypatch)
        assert (await checkout(c, row)).status_code == 200
        app = FastAPI(); app.include_router(webhook_router(db=db), prefix="/api")
        monkeypatch.delenv("STRIPE_BARN_INVOICE_WEBHOOK_SECRET", raising=False)
        monkeypatch.delenv("STRIPE_BARN_INVOICE_CONNECT_WEBHOOK_SECRET", raising=False)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as hook:
            response = await hook.post("/api/webhook/stripe-barn-invoices", json={"id": "expired_event", "type": "checkout.session.expired",
                "data": {"object": {"id": "cs_test_barn_1", "status": "expired", "payment_status": "unpaid",
                                    "metadata": {"equinesync_invoice_id": row["id"]}}}})
            assert response.status_code == 200
        stored = await db.invoices.find_one({"id": row["id"]})
        assert stored["financial_command"] is None and stored["status"] == "open"
        assert stored["last_expired_checkout_session_id"] == "cs_test_barn_1"
        assert len(calls) == 1  # webhook did not start a payment
        assert (await checkout(c, row)).status_code == 200
        assert len(calls) == 2  # separate explicit command after known failure
        assert await db.invoice_financial_commands.count_documents({"state": "expired"}) == 1
    asyncio.run(scenario(check, monkeypatch))


def test_expiry_cleanup_failure_retries_exact_receipt_and_rejects_late_old_payment(monkeypatch):
    async def check(c, db, actors, actor):
        from core import invoice_financial_commands as commands
        row, calls = await setup(c, db, actors, actor, monkeypatch)
        assert (await checkout(c, row)).status_code == 200
        original, failures = commands.finish_webhook, 0
        async def fail_cleanup_once(*args, **kwargs):
            nonlocal failures
            if kwargs.get("state") == "expired" and failures == 0:
                failures += 1
                raise RuntimeError("Interrupted after expiry write")
            return await original(*args, **kwargs)
        monkeypatch.setattr(commands, "finish_webhook", fail_cleanup_once)
        app = FastAPI(); app.include_router(webhook_router(db=db), prefix="/api")
        monkeypatch.delenv("STRIPE_BARN_INVOICE_WEBHOOK_SECRET", raising=False)
        monkeypatch.delenv("STRIPE_BARN_INVOICE_CONNECT_WEBHOOK_SECRET", raising=False)
        event = {"id": "interrupted_expiry", "type": "checkout.session.expired", "data": {"object": {
            "id": "cs_test_barn_1", "status": "expired", "payment_status": "unpaid", "metadata": {"equinesync_invoice_id": row["id"]}}}}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as hook:
            assert (await hook.post("/api/webhook/stripe-barn-invoices", json=event)).status_code == 500
            held = await db.invoices.find_one({"id": row["id"]})
            assert held["financial_command"] and held["stripe_checkout_session_id"] is None
            assert (await hook.post("/api/webhook/stripe-barn-invoices", json=event)).status_code == 200
            assert (await db.invoices.find_one({"id": row["id"]}))["financial_command"] is None
            late = {"id": "late_old_paid", "type": "checkout.session.completed", "data": {"object": {
                "id": "cs_test_barn_1", "payment_status": "paid", "amount_total": 5250, "currency": "usd",
                "metadata": {"equinesync_invoice_id": row["id"]}}}}
            assert (await hook.post("/api/webhook/stripe-barn-invoices", json=late)).status_code == 200
            assert (await db.invoices.find_one({"id": row["id"]}))["status"] == "open"
            assert (await db.barn_invoice_billing_events.find_one({"id": "late_old_paid"}))["processing_status"] == "failed"
        assert len(calls) == 1
    asyncio.run(scenario(check, monkeypatch))

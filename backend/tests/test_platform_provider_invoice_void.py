"""The platform may record a provider invoice void only when its own local effect is proven."""
import httpx
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.results import UpdateResult

from core import audit, operations
from routes import admin_billing_actions as billing
from test_onboarding_recovery_commands import run_db
from test_provider_payment_refund_void import _billing_admin


INVOICE = "provider-void-fixture"
OP = "op-provider-void-fixture"
OTHER = "op-different-void-fixture"
ACTION = "admin.billing.provider_invoice.void"
VOID = f"/api/admin/billing/provider-invoices/{INVOICE}/void"
OPERATION = f"/api/admin/billing/operations/{OP}"
BODY = {"operation_id": OP, "reason": "Duplicate synthetic invoice"}


@pytest.fixture
def run_void(monkeypatch, _require_mongo):
    def run(check):
        async def with_client(db):
            async def user():
                return _billing_admin()

            monkeypatch.setattr(audit, "db", db)
            app = FastAPI()
            app.include_router(billing.build_router(db=db, get_current_user=user), prefix="/api")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                await check(db, client)

        run_db(with_client)

    return run


@pytest.mark.parametrize("status", ["draft", "open", "overdue"])
def test_eligible_void_is_recorded_and_replayed_once(run_void, status):
    async def check(db, client):
        await db.provider_invoices.insert_one({"id": INVOICE, "status": status})
        response = await client.post(VOID, json=BODY)
        assert response.status_code == 200, response.text
        invoice = await db.provider_invoices.find_one({"id": INVOICE})
        assert invoice["status"] == "void" and OP in invoice["void_operations"]
        replay = await client.post(VOID, json=BODY)
        assert replay.json()["replayed"] is True
        [ledger] = await db.provider_billing_actions.find({}).to_list(2)
        assert ledger["operation_id"] == OP and ledger["id"] == response.json()["action"]["id"]
        assert response.json()["audit_outcome"] == "success"

    run_void(check)


def test_write_selector_matches_only_unvoided_eligible_invoice_states(run_void, monkeypatch):
    async def check(db, client):
        await db.provider_invoices.insert_one({"id": INVOICE, "status": "open"})
        update = AsyncIOMotorCollection.update_one
        selectors = []

        async def observe(collection, selector, change, *args, **kwargs):
            if collection.name == "provider_invoices":
                selectors.append(selector)
            return await update(collection, selector, change, *args, **kwargs)

        monkeypatch.setattr(AsyncIOMotorCollection, "update_one", observe)
        assert (await client.post(VOID, json=BODY)).status_code == 200
        [selector] = selectors
        states = ["open", "draft", "overdue", "paid", "partially_refunded", "refunded", "void"]
        examples = [{"_id": state, "id": INVOICE, "status": state} for state in states]
        examples.extend([
            {"_id": "prior marker", "id": INVOICE, "status": "open", "void_operations": {OP: {"at": "prior"}}},
            {"_id": "other invoice", "id": "another-invoice", "status": "open"},
        ])
        await db.selector_examples.insert_many(examples)
        # Evaluate the actual query against static examples without performing financial writes on any of them.
        matches = await db.selector_examples.distinct("_id", selector)
        assert set(matches) == {"open", "draft", "overdue"}

    run_void(check)


@pytest.mark.parametrize("status,marker,code", [
    ("paid", None, 409), ("partially_refunded", None, 409), ("refunded", None, 409),
    ("void", OTHER, 409), ("void", None, 409), (None, None, 404), ("void", OP, 200),
])
def test_confirmed_write_miss_uses_only_its_own_marker(run_void, monkeypatch, status, marker, code):
    async def check(db, client):
        if status is not None:
            await db.provider_invoices.insert_one({
                "id": INVOICE, "status": status, "stripe_payment_intent_id": "pi_fixture",
                "void_operations": {marker: {"at": "prior"}} if marker else {},
            })
        persisted = await db.provider_invoices.find_one({"id": INVOICE})
        read = AsyncIOMotorCollection.find_one
        write = AsyncIOMotorCollection.update_one
        started = []
        # The admission view and an acknowledged no-match are inputs to this result-handling contract.
        # The stored row is constant; this adapter never writes to an invoice.
        async def read_invoice(collection, *args, **kwargs):
            if collection.name == "provider_invoices" and not started:
                return {"id": INVOICE, "status": "open"}
            return await read(collection, *args, **kwargs)

        async def no_match(collection, *args, **kwargs):
            if collection.name == "provider_invoices":
                started.append(True)
                return UpdateResult({"n": 0, "nModified": 0}, acknowledged=True)
            return await write(collection, *args, **kwargs)

        with monkeypatch.context() as fixture:
            fixture.setattr(AsyncIOMotorCollection, "find_one", read_invoice)
            fixture.setattr(AsyncIOMotorCollection, "update_one", no_match)
            response = await client.post(VOID, json=BODY)
        assert response.status_code == code, response.text
        assert started == [True]
        assert await db.provider_invoices.find_one({"id": INVOICE}) == persisted
        operation = (await client.get(OPERATION)).json()
        [event] = await db.audit_log.find({"action": ACTION, "metadata.phase": "outcome"}).to_list(2)
        count = await db.provider_billing_actions.count_documents({"operation_id": OP})
        if marker == OP:
            assert operation["state"] == "succeeded" and operation["receipt"]["ok"] is True
            assert count == 1 and event["outcome"] == "success"
        else:
            assert operation["state"] in {"refused", "not_effected"}
            assert operation["receipt"] is None and count == 0
            assert event["outcome"] == "refused" and event["status_code"] == code

    run_void(check)


@pytest.mark.parametrize("status,marker,outcome", [
    ("void", OP, "succeeded"), ("void", OTHER, "not_effected"), ("void", None, "not_effected"),
    ("paid", None, "not_effected"), ("refunded", None, "not_effected"), (None, None, "insufficient_evidence"),
])
def test_reconciliation_credits_only_an_attributed_local_void(run_void, monkeypatch, status, marker, outcome):
    async def check(db, client):
        await db.admin_operations.insert_one({
            "_id": OP, "action": ACTION, "state": operations.STATE_UNCERTAIN, "attempt": 1, "lease_version": 1,
            "resource_type": "provider_invoice", "resource_id": INVOICE, "context": {"invoice_id": INVOICE},
        })
        if status is not None:
            await db.provider_invoices.insert_one({
                "id": INVOICE, "status": status, "void_operations": {marker: {"at": "prior"}} if marker else {},
            })
        before = await db.provider_invoices.find_one({"id": INVOICE})
        update = AsyncIOMotorCollection.update_one
        invoice_updates = []

        async def track_writes(collection, *args, **kwargs):
            if collection.name == "provider_invoices":
                invoice_updates.append(args[0])
            return await update(collection, *args, **kwargs)

        monkeypatch.setattr(AsyncIOMotorCollection, "update_one", track_writes)
        response = await client.post(OPERATION + "/reconcile")
        assert response.status_code == 200, response.text
        assert response.json()["reconciled"] == outcome
        assert invoice_updates == []
        assert await db.provider_invoices.find_one({"id": INVOICE}) == before
        operation = (await client.get(OPERATION)).json()
        success = outcome == "succeeded"
        assert await db.provider_billing_actions.count_documents({"operation_id": OP}) == int(success)
        assert bool(operation["receipt"]) is success
        [event] = await db.audit_log.find({"action": ACTION + ".reconcile", "metadata.phase": "outcome"}).to_list(2)
        assert event["metadata"]["result"] == ("insufficient" if status is None else outcome)
        if success:
            assert operation["provider_ref"]["attributed_by"] == "local_state"
            assert (await client.post(OPERATION + "/reconcile")).json()["reconciled"] == "already_succeeded"
            assert await db.provider_billing_actions.count_documents({"operation_id": OP}) == 1

    run_void(check)


@pytest.mark.parametrize("exists", [True, False], ids=["changed", "missing"])
def test_refusal_does_not_claim_an_unacknowledged_operation_state(run_void, monkeypatch, exists):
    async def check(db, client):
        if exists:
            await db.provider_invoices.insert_one({"id": INVOICE, "status": "open"})
        read = AsyncIOMotorCollection.find_one
        update = AsyncIOMotorCollection.update_one
        attempted = []
        terminal_saves = []

        async def admission(collection, *args, **kwargs):
            if collection.name == "provider_invoices" and not attempted:
                return {"id": INVOICE, "status": "open"}
            return await read(collection, *args, **kwargs)

        async def fenced(collection, selector, change, *args, **kwargs):
            if collection.name == "provider_invoices":
                attempted.append(selector)
                return UpdateResult({"n": 0, "nModified": 0}, acknowledged=True)
            if collection.name == operations.COLLECTION and change.get("$set", {}).get("state") == operations.STATE_NOT_EFFECTED:
                terminal_saves.append(selector)
                return UpdateResult({"n": 0, "nModified": 0}, acknowledged=True)
            return await update(collection, selector, change, *args, **kwargs)

        before = await db.provider_invoices.find_one({"id": INVOICE})
        with monkeypatch.context() as fixture:
            fixture.setattr(AsyncIOMotorCollection, "find_one", admission)
            fixture.setattr(AsyncIOMotorCollection, "update_one", fenced)
            response = await client.post(VOID, json=BODY)
        assert len(attempted) == 1 and len(terminal_saves) == 1
        assert response.status_code == (409 if exists else 404), response.text
        result = response.json()
        assert result["ok"] is False and result["audit_outcome"] == "refused"
        operation = (await client.get(OPERATION)).json()
        assert operation["state"] == "intent" and operation["receipt"] is None
        assert await db.provider_billing_actions.count_documents({}) == 0
        assert await db.provider_invoices.find_one({"id": INVOICE}) == before
        assert "state" not in result

    run_void(check)

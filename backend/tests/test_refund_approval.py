"""FF-34-R002 (founder, 2 Nov 2026): a barn-invoice refund returning more than $500 to the payer needs a
second person with the barn's billing authority, not the one who asked. Real loopback routes and Mongo.
"""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from core import financial_journal as journal, financial_processor_refunds as refunds, refund_approval as A
from tests.test_financial_allocation_and_disclosure import invoice
from tests.test_trainer_billing_authority import scenario

BASE = "/api/invoices/invoice"


def paid(total=1000):
    row = invoice(status="paid", settlement_status="settled", total=total)
    row["financial_ledger"] = {"version": journal.VERSION, "currency": "USD", "issued_cents": total * 100, "entries": [
        {"id": "p1", "kind": "processor_payment", "amount_cents": total * 100, "currency": "USD", "evidence_reference": "pi_big",
         "charged_cents": total * 105, "destination_account": "acct_barn", "payment_basis": "verified_processor_terminal_event"}]}
    return row


def body(amount, **changes):
    return {"request_id": f"refund-{amount}", "payment_entry_id": "p1", "amount_cents": amount,
            "reason": "Reviewed requested refund", "confirmed": True, **changes}


def provider(amount):
    create = Mock(return_value={"id": f"re_{amount}", "status": "succeeded", "currency": "usd", "payment_intent": "pi_big",
                                "amount": amount})
    return (lambda: SimpleNamespace(v1=SimpleNamespace(refunds=SimpleNamespace(create=create)))), create


def test_the_threshold_is_the_amount_the_payer_gets_back_over_500(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "refund_approval")
    row = paid()
    assert not A.needs_second(row, refunds.quote(row, "p1", 42000))   # $420.00 back ($400.00 service + fee)
    assert not A.needs_second(row, refunds.quote(row, "p1", 50000))   # exactly $500.00 back: not over
    assert A.needs_second(row, refunds.quote(row, "p1", 52500))       # $525.00 back ($500.00 service + fee): over
    assert not A.needs_second({**row, "trainer_program_id": "prog"}, refunds.quote(row, "p1", 99999))  # trainer: unchanged
    monkeypatch.setenv("FINANCE_FEATURES", "")
    assert not A.needs_second(row, refunds.quote(row, "p1", 99999))   # dormant


def test_a_large_refund_waits_for_a_second_person_then_runs_as_requested(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "refund_approval")
        row = paid()
        await db.invoices.insert_one(deepcopy(row))
        plan = refunds.quote(row, "p1", 63000)
        kept = await A.request(db, actors["facility"], row, body(63000), plan)
        assert (kept["state"], kept["payer_refund_cents"], kept["requested_by"]) == ("pending", 63000, "facility")
        assert (await A.request(db, actors["facility"], row, body(63000), plan))["id"] == kept["id"]  # same request, kept once
        client, create = provider(63000)

        async def execute(b, approval):
            current = await db.invoices.find_one({"id": "invoice"}, {"_id": 0})
            return await refunds.refund(db, holder["approver"], current, b, authorize=AsyncMock(), client=client, approval=approval)
        # The requester cannot approve their own refund.
        holder["approver"] = actors["facility"]
        with pytest.raises(HTTPException) as caught:
            await A.approve(db, actors["facility"], row, kept["id"], execute=execute)
        assert caught.value.status_code == 403 and create.call_count == 0
        holder["approver"] = {**actors["facility"], "id": "manager-2"}
        done = await A.approve(db, holder["approver"], row, kept["id"], execute=execute)
        assert done["state"] == "completed" and done["approval"]["state"] == "approved" and create.call_count == 1
        assert create.call_args.kwargs["params"]["amount"] == 63000
        entry = (await db.invoices.find_one({"id": "invoice"}))["financial_ledger"]["entries"][-1]
        assert (entry["kind"], entry["recorded_by"]) == ("processor_refund", "manager-2")
        assert entry["approval"] == {"approval_id": kept["id"], "requested_by": "facility", "approved_by": "manager-2"}
        with pytest.raises(HTTPException):  # decided once
            await A.approve(db, holder["approver"], row, kept["id"], execute=execute)
    asyncio.run(scenario(run, monkeypatch))


def test_a_refused_execution_returns_to_waiting_and_the_requester_may_withdraw(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "refund_approval")
        row = paid()
        await db.invoices.insert_one(deepcopy(row))
        kept = await A.request(db, actors["facility"], row, body(63000), refunds.quote(row, "p1", 63000))

        async def refused(b, approval):
            raise HTTPException(409, "The original payment changed")
        with pytest.raises(HTTPException):
            await A.approve(db, {**actors["facility"], "id": "manager-2"}, row, kept["id"], execute=refused)
        again = (await A.for_invoice(db, "invoice"))[0]
        assert (again["state"], again["decided_by"]) == ("pending", None)  # nothing reached the processor
        withdrawn = await A.close(db, actors["facility"], row, kept["id"], "Asked the payer first")
        assert (withdrawn["state"], withdrawn["note"]) == ("withdrawn", "Asked the payer first")
        other = await A.request(db, actors["facility"], row, body(64000), refunds.quote(row, "p1", 64000))
        declined = await A.close(db, {**actors["facility"], "id": "manager-2"}, row, other["id"], None)
        assert declined["state"] == "declined"
        assert await A.receipt(db, actors["facility"], "invoice", "refund-64000") == declined
    asyncio.run(scenario(run, monkeypatch))


def test_the_route_keeps_a_large_refund_and_sends_nothing_to_the_processor(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "refund_approval")
        await db.invoices.insert_one(paid())
        client, create = provider(63000)
        monkeypatch.setattr("routes.billing.stripe_client", client)
        holder["actor"] = actors["facility"]
        kept = await c.post(f"{BASE}/processor-ledger-refund", json=body(63000))
        assert kept.status_code == 200, kept.text
        assert kept.json()["state"] == "awaiting_second_approval" and create.call_count == 0
        listed = await c.get(f"{BASE}/refund-approvals")
        assert [r["state"] for r in listed.json()] == ["pending"]
        # Below the threshold the refund runs as before.
        small_client, small_create = provider(10500)
        monkeypatch.setattr("routes.billing.stripe_client", small_client)
        small = await c.post(f"{BASE}/processor-ledger-refund", json=body(10500))
        assert small.status_code == 200, small.text
        assert small.json()["state"] == "completed" and small_create.call_count == 1
    asyncio.run(scenario(run, monkeypatch))


def test_switched_off_the_routes_are_absent_and_refunds_run_as_before(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "")
        await db.invoices.insert_one(paid())
        client, create = provider(63000)
        monkeypatch.setattr("routes.billing.stripe_client", client)
        holder["actor"] = actors["facility"]
        assert (await c.get(f"{BASE}/refund-approvals")).status_code == 404
        done = await c.post(f"{BASE}/processor-ledger-refund", json=body(63000))
        assert done.status_code == 200 and done.json()["state"] == "completed" and create.call_count == 1
    asyncio.run(scenario(run, monkeypatch))


def test_a_second_billing_person_approves_through_the_route(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "refund_approval")
        await db.invoices.insert_one(paid())
        manager = {"id": "manager-2", "role": "barn_manager", "barn_id": "barn", "minor_status": "adult", "full_name": "Second manager"}
        await db.users.insert_one(dict(manager))
        client, create = provider(63000)
        monkeypatch.setattr("routes.billing.stripe_client", client)
        holder["actor"] = actors["facility"]
        kept = (await c.post(f"{BASE}/processor-ledger-refund", json=body(63000))).json()["approval"]
        assert (await c.post(f"{BASE}/refund-approvals/{kept['id']}/approve")).status_code == 403  # not their own
        holder["actor"] = manager
        approved = await c.post(f"{BASE}/refund-approvals/{kept['id']}/approve")
        assert approved.status_code == 200, approved.text
        assert approved.json()["approval"]["state"] == "approved" and create.call_count == 1
        entry = (await db.invoices.find_one({"id": "invoice"}))["financial_ledger"]["entries"][-1]
        assert entry["approval"]["requested_by"] == "facility" and entry["recorded_by"] == "manager-2"
    asyncio.run(scenario(run, monkeypatch))

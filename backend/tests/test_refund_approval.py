"""FF-34-R002 (founder, 2 Nov 2026; C32 07:50Z): a barn-invoice refund whose service amount is more than
$500 (the proportional fee refunded does not count) needs a second person with the barn's billing
authority, not the one who asked. Trainer-program invoices keep a single approval. Real loopback routes
and Mongo.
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


def test_the_threshold_is_the_service_amount_over_500(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "refund_approval")
    row = paid()
    exact = refunds.quote(row, "p1", 52500)
    assert (exact["service_refund_cents"], exact["payer_refund_cents"]) == (50000, 52500)
    assert not A.needs_second(row, exact)                              # exactly $500.00 of service: not over
    over = refunds.quote(row, "p1", 52605)
    assert over["service_refund_cents"] == 50100 and A.needs_second(row, over)  # $501.00 of service: over
    cent = refunds.quote(row, "p1", 52501)
    assert cent["service_refund_cents"] == 50001 and A.needs_second(row, cent)  # $500.01 of service: over
    assert not A.needs_second({**row, "trainer_program_id": "prog"}, refunds.quote(row, "p1", 99999))  # trainer: unchanged
    monkeypatch.setenv("FINANCE_FEATURES", "")
    assert not A.needs_second(row, refunds.quote(row, "p1", 99999))   # dormant


def test_a_large_refund_waits_for_a_second_person_then_runs_as_requested(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "refund_approval")
        row = paid()
        await db.invoices.insert_one(deepcopy(row))
        plan = refunds.quote(row, "p1", 63000)
        kept, created = await A.request(db, actors["facility"], row, body(63000), plan)
        assert (created, kept["state"], kept["payer_refund_cents"], kept["requested_by"]) == (True, "pending", 63000, "facility")
        again, created = await A.request(db, actors["facility"], row, body(63000), plan)
        assert (again["id"], created) == (kept["id"], False)  # the same request, kept once
        with pytest.raises(HTTPException) as caught:  # the same request id with other content
            await A.request(db, actors["facility"], row, body(63000, reason="Something else entirely"), plan)
        assert caught.value.status_code == 409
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
        kept, _ = await A.request(db, actors["facility"], row, body(63000), refunds.quote(row, "p1", 63000))

        async def refused(b, approval):
            raise HTTPException(409, "The original payment changed")
        with pytest.raises(HTTPException):
            await A.approve(db, {**actors["facility"], "id": "manager-2"}, row, kept["id"], execute=refused)
        again = (await A.for_invoice(db, "invoice"))[0]
        assert (again["state"], again["decided_by"]) == ("pending", None)  # nothing reached the processor
        withdrawn = await A.close(db, actors["facility"], row, kept["id"], "Asked the payer first")
        assert (withdrawn["state"], withdrawn["note"]) == ("withdrawn", "Asked the payer first")
        other, _ = await A.request(db, actors["facility"], row, body(64000), refunds.quote(row, "p1", 64000))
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


def test_a_run_left_unconfirmed_waits_for_reconcile_and_a_stale_or_expired_request_is_refused(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "refund_approval")
        row = paid()
        await db.invoices.insert_one(deepcopy(row))
        approver = {**actors["facility"], "id": "manager-2"}
        kept, _ = await A.request(db, actors["facility"], row, body(63000), refunds.quote(row, "p1", 63000))
        slow = {"id": "re_slow", "currency": "usd", "payment_intent": "pi_big", "amount": 63000}
        create, retrieve = Mock(return_value={**slow, "status": "pending"}), Mock(return_value={**slow, "status": "succeeded"})
        client = lambda: SimpleNamespace(v1=SimpleNamespace(refunds=SimpleNamespace(create=create, retrieve=retrieve)))  # noqa: E731

        async def execute(b, approval):
            current = await db.invoices.find_one({"id": "invoice"}, {"_id": 0})
            return await refunds.refund(db, approver, current, b, authorize=AsyncMock(), client=client, approval=approval)
        with pytest.raises(HTTPException):  # sent, but the processor has not confirmed it yet
            await A.approve(db, approver, row, kept["id"], execute=execute)
        assert (await A.for_invoice(db, "invoice"))[0]["state"] == "outcome_pending" and create.call_count == 1
        with pytest.raises(HTTPException):  # not approvable again while its outcome is open
            await A.approve(db, approver, row, kept["id"], execute=execute)
        settled = await A.reconcile(db, row, kept["id"], client=client)
        assert settled["state"] == "approved" and create.call_count == 1
        entry = (await db.invoices.find_one({"id": "invoice"}))["financial_ledger"]["entries"][-1]
        assert entry["approval"]["requested_by"] == "facility" and entry["recorded_by"] == "manager-2"
        # A request from someone who no longer holds the barn's billing authority is not approved.
        ghost, _ = await A.request(db, {**actors["facility"], "id": "former-manager"}, row, body(64000),
                                   refunds.quote(row, "p1", 64000))
        with pytest.raises(HTTPException) as caught:
            await A.approve(db, approver, row, ghost["id"], execute=execute)
        assert caught.value.status_code == 409 and "no longer holds" in caught.value.detail
        # One not decided within EXPIRY_DAYS expires.
        old, _ = await A.request(db, actors["facility"], row, body(65000), refunds.quote(row, "p1", 65000))
        await db[A.COLLECTION].update_one({"id": old["id"]}, {"$set": {"created_at": "2026-01-01T00:00:00+00:00"}})
        with pytest.raises(HTTPException) as caught:
            await A.approve(db, approver, row, old["id"], execute=execute)
        assert "expired" in caught.value.detail
        assert (await db[A.COLLECTION].find_one({"id": old["id"]}))["state"] == "expired"
    asyncio.run(scenario(run, monkeypatch))


def test_the_older_refund_route_never_sends_one_over_500_alone(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "refund_approval")
        await db.invoices.insert_one(invoice(status="paid", total=1000, stripe_payment_intent_id="pi_old", amount_charged_cents=103000))
        holder["actor"] = actors["facility"]
        # Rounded half-up like the ledger quote: $515.01 back is $500.0097 of service, $500.01, over.
        for amount in (630.0, 515.01):
            refused = await c.post(f"{BASE}/stripe-refund", json={"amount": amount})
            assert refused.status_code == 409 and "second approver" in refused.json()["detail"], amount
        create = Mock(return_value={"id": "re_old", "status": "succeeded", "currency": "usd", "payment_intent": "pi_old",
                                    "amount": 51500, "charge": "ch_old"})
        fake = SimpleNamespace(v1=SimpleNamespace(refunds=SimpleNamespace(create=create)))
        monkeypatch.setattr("routes.billing.stripe_client", lambda *a, **k: fake)
        allowed = await c.post(f"{BASE}/stripe-refund", json={"amount": 515.0})  # exactly $500.00 of service
        assert not (allowed.status_code == 409 and "second approver" in str(allowed.json().get("detail"))) and create.call_count == 1
    asyncio.run(scenario(run, monkeypatch))


def test_concurrent_approvals_run_once_and_a_running_approval_is_not_reconciled(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "refund_approval")
        row = paid()
        await db.invoices.insert_one(deepcopy(row))
        kept, _ = await A.request(db, actors["facility"], row, body(63000), refunds.quote(row, "p1", 63000))
        client, create = provider(63000)

        def execute_as(person):
            async def execute(b, approval):
                current = await db.invoices.find_one({"id": "invoice"}, {"_id": 0})
                return await refunds.refund(db, person, current, b, authorize=AsyncMock(), client=client, approval=approval)
            return execute
        first, second = {**actors["facility"], "id": "manager-2"}, {**actors["facility"], "id": "manager-3"}
        results = await asyncio.gather(A.approve(db, first, row, kept["id"], execute=execute_as(first)),
                                       A.approve(db, second, row, kept["id"], execute=execute_as(second)),
                                       return_exceptions=True)
        assert sum(1 for r in results if isinstance(r, dict)) == 1 and create.call_count == 1
        assert create.call_args.kwargs["options"]["idempotency_key"] == f"invoice-ledger-refund-approval:{kept['id']}"
        # A second request kept while one is mid-run: reconcile refuses to touch the running one.
        other, _ = await A.request(db, actors["facility"], row, body(10000), refunds.quote(row, "p1", 10000))
        await db[A.COLLECTION].update_one({"id": other["id"]}, {"$set": {"state": "executing", "decided_by": "manager-2",
                                                                         "decided_at": A._now()}})
        with pytest.raises(HTTPException) as caught:
            await A.reconcile(db, row, other["id"], client=client)
        assert "still being sent" in caught.value.detail
        # An approval id from another invoice is not found.
        with pytest.raises(HTTPException) as caught:
            await A.approve(db, first, {**row, "id": "another-invoice"}, kept["id"], execute=execute_as(first))
        assert caught.value.status_code == 404
    asyncio.run(scenario(run, monkeypatch))


def test_an_approval_already_in_the_ledger_never_refunds_again(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "refund_approval")
        row = paid(total=2000)  # room for the same refund twice, so only the approval guard can stop it
        await db.invoices.insert_one(deepcopy(row))
        kept, _ = await A.request(db, actors["facility"], row, body(63000), refunds.quote(row, "p1", 63000))
        client, create = provider(63000)
        first = {**actors["facility"], "id": "manager-2"}

        async def execute(b, approval):
            current = await db.invoices.find_one({"id": "invoice"}, {"_id": 0})
            return await refunds.refund(db, first, current, b, authorize=AsyncMock(), client=client, approval=approval)
        await A.approve(db, first, row, kept["id"], execute=execute)
        # The row is reset by hand as if a reconcile had raced it; a third person approves again.
        await db[A.COLLECTION].update_one({"id": kept["id"]}, {"$set": {"state": "pending", "decided_by": None}})
        third = {**actors["facility"], "id": "manager-3"}
        current = await db.invoices.find_one({"id": "invoice"}, {"_id": 0})
        again = await refunds.refund(db, third, current, body(63000), authorize=AsyncMock(), client=client,
                                     approval={"approval_id": kept["id"], "requested_by": "facility", "approved_by": "manager-3"})
        assert again["state"] == "completed" and create.call_count == 1  # the ledger already carries this approval
    asyncio.run(scenario(run, monkeypatch))


def test_a_processor_that_never_answered_is_released_and_the_retry_reuses_its_key(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "refund_approval")
        row = paid()
        await db.invoices.insert_one(deepcopy(row))
        kept, _ = await A.request(db, actors["facility"], row, body(63000), refunds.quote(row, "p1", 63000))
        first = {**actors["facility"], "id": "manager-2"}
        lost = Mock(side_effect=RuntimeError("connection reset before the processor answered"))
        nothing = Mock(return_value={"data": []})  # the processor holds no refund for this approval
        down = lambda: SimpleNamespace(v1=SimpleNamespace(refunds=SimpleNamespace(create=lost, list=nothing)))  # noqa: E731

        def execute_with(client, person):
            async def execute(b, approval):
                current = await db.invoices.find_one({"id": "invoice"}, {"_id": 0})
                return await refunds.refund(db, person, current, b, authorize=AsyncMock(), client=client, approval=approval)
            return execute
        with pytest.raises(RuntimeError):
            await A.approve(db, first, row, kept["id"], execute=execute_with(down, first))
        assert (await A.for_invoice(db, "invoice"))[0]["state"] == "outcome_pending"
        assert (await db.invoices.find_one({"id": "invoice"}))["financial_command"]  # held
        released = await A.reconcile(db, row, kept["id"], client=down)
        assert released["state"] == "pending" and not (await db.invoices.find_one({"id": "invoice"}))["financial_command"]
        client, create = provider(63000)
        second = {**actors["facility"], "id": "manager-3"}
        done = await A.approve(db, second, row, kept["id"], execute=execute_with(client, second))
        assert done["approval"]["state"] == "approved"
        key = f"invoice-ledger-refund-approval:{kept['id']}"
        assert lost.call_args.kwargs["options"]["idempotency_key"] == key == create.call_args.kwargs["options"]["idempotency_key"]
        # The same parameters on both attempts, as the processor requires for a reused key.
        assert lost.call_args.kwargs["params"] == create.call_args.kwargs["params"]
        assert create.call_args.kwargs["params"]["metadata"]["equinesync_refund_approval_id"] == kept["id"]
        assert nothing.call_args.kwargs["params"]["payment_intent"] == "pi_big"
    asyncio.run(scenario(run, monkeypatch))


def test_a_refund_the_processor_made_without_answering_is_recorded_not_repeated(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "refund_approval")
        row = paid()
        await db.invoices.insert_one(deepcopy(row))
        kept, _ = await A.request(db, actors["facility"], row, body(63000), refunds.quote(row, "p1", 63000))
        first = {**actors["facility"], "id": "manager-2"}
        lost = Mock(side_effect=RuntimeError("timed out after the processor made it"))
        made = {"id": "re_made", "status": "succeeded", "currency": "usd", "payment_intent": "pi_big", "amount": 63000,
                "metadata": {"equinesync_refund_approval_id": kept["id"]}}
        listed = Mock(return_value={"data": [{"id": "re_other", "metadata": {}}, made]})
        client = lambda: SimpleNamespace(v1=SimpleNamespace(refunds=SimpleNamespace(create=lost, list=listed)))  # noqa: E731

        async def execute(b, approval):
            current = await db.invoices.find_one({"id": "invoice"}, {"_id": 0})
            return await refunds.refund(db, first, current, b, authorize=AsyncMock(), client=client, approval=approval)
        with pytest.raises(RuntimeError):
            await A.approve(db, first, row, kept["id"], execute=execute)
        settled = await A.reconcile(db, row, kept["id"], client=client)
        assert settled["state"] == "approved" and lost.call_count == 1  # recorded from the processor, never sent again
        entry = (await db.invoices.find_one({"id": "invoice"}))["financial_ledger"]["entries"][-1]
        assert (entry["evidence_reference"], entry["approval"]["approval_id"]) == ("re_made", kept["id"])
        assert not (await db.invoices.find_one({"id": "invoice"}))["financial_command"]
    asyncio.run(scenario(run, monkeypatch))


def test_an_approval_running_past_its_lease_can_be_reconciled(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "refund_approval")
        row = paid()
        await db.invoices.insert_one(deepcopy(row))
        kept, _ = await A.request(db, actors["facility"], row, body(63000), refunds.quote(row, "p1", 63000))
        from datetime import datetime, timedelta, timezone
        stale = (datetime.now(timezone.utc) - timedelta(minutes=A.LEASE_MINUTES + 5)).isoformat()
        await db[A.COLLECTION].update_one({"id": kept["id"]}, {"$set": {"state": "executing", "decided_by": "manager-2",
                                                                        "decided_at": stale}})
        client, create = provider(63000)
        settled = await A.reconcile(db, row, kept["id"], client=client)
        assert settled["state"] == "pending" and create.call_count == 0  # nothing reached the processor
    asyncio.run(scenario(run, monkeypatch))


def test_reconcile_reads_the_newest_claim_after_a_release_and_reapproval(monkeypatch):
    """The same approver's earlier claim was released (rejected); the one holding the invoice now is newer."""
    async def run(c, db, actors, holder):
        row = {**paid(), "financial_command": {"id": "claim-new"}}
        await db.invoices.insert_one(dict(row))
        from core import invoice_financial_commands as commands
        base = {"invoice_id": "invoice", "barn_id": row["barn_id"], "actor_id": "facility", "kind": "ledger_processor_refund",
                "details": {"request_id": "refund-60000", "plan": {}}}
        await db[commands.COLLECTION].insert_many([
            {**base, "_id": "claim-old", "state": "rejected", "started_at": "2026-11-02T10:00:00+00:00"},
            {**base, "_id": "claim-new", "state": "processing", "started_at": "2026-11-02T11:00:00+00:00",
             "provider_refund_id": "re_new"}])
        retrieve = Mock(return_value={"id": "re_new"})
        client = lambda: SimpleNamespace(v1=SimpleNamespace(refunds=SimpleNamespace(retrieve=retrieve)))  # noqa: E731
        finalize = AsyncMock(return_value={"state": "completed"})
        monkeypatch.setattr(refunds, "finalize", finalize)
        result = await refunds.reconcile(db, {"id": "facility"}, row, "refund-60000", client=client)
        assert result == {"state": "completed"} and finalize.await_args.args[2]["_id"] == "claim-new"
        retrieve.assert_called_once_with("re_new")
    asyncio.run(scenario(run, monkeypatch))

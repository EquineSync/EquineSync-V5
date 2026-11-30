"""Operator results when a receipt advances, a claim is retried, or a request is cancelled."""
import asyncio
from copy import deepcopy

import pytest
from motor.motor_asyncio import AsyncIOMotorCollection

from audit_test_support import capture_audit
from checkout_settle_charge_support import charge
from core import invoice_checkout_lookup as lookup, invoice_financial_commands as commands
from core import provider_checkout_lookup
from routes import barn_invoice_payments, service_provider_payments
import test_invoice_checkout_settle as barn
import test_provider_checkout_settle as provider


@pytest.mark.parametrize("rail", ["barn", "provider"])
def test_legacy_lookup_describes_the_current_payment_condition(rail):
    row = {"lookup_id": "lk_legacy", "session_id": "cs_legacy"}
    module = lookup if rail == "barn" else provider_checkout_lookup
    message = module.already_bound(row, None)["next_step"]
    assert "If Stripe now shows it as paid" in message
    assert "returned" in message


@pytest.mark.parametrize("state", ["released", "original_held", "replacement", "open", "missing", "unread", "wrong_binding", "wrong_invoice"])
def test_known_advanced_receipt_reports_only_observed_invoice_and_claim(monkeypatch, state):
    async def check(c, db, actors, actor):
        fake = barn._Paid()
        row, _ = await barn._setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await barn._bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        before, _ = await barn._state(db, row)
        capture_audit(monkeypatch, [])
        assert (await barn._settle(db, row)).status_code == 200
        paid, receipts = await barn._state(db, row)
        assert paid["financial_command"] is None and paid["stripe_payment_intent_id"] == barn.INTENT
        assert receipts[0]["state"] == "settled"
        reads = []
        fake.reads.clear()
        find = AsyncIOMotorCollection.find_one

        async def observe(collection, *args, **kwargs):
            result = await find(collection, *args, **kwargs)
            if collection.name == commands.COLLECTION:
                if state == "wrong_binding":
                    return {**result, "bound_by_lookup": "lk_different"}
                if state == "wrong_invoice":
                    return {**result, "invoice_id": "different-fixture-invoice"}
            if collection.name != "invoices":
                return result
            reads.append(1)
            if len(reads) == 1:
                return deepcopy(before)  # The invoice that this request observed on admission.
            if state == "unread":
                raise RuntimeError("synthetic read unavailable")
            if state == "missing":
                return None
            if state == "open":
                return deepcopy(before)
            if state == "original_held":
                return {**result, "financial_command": before["financial_command"]}
            if state == "replacement":
                return {**result, "financial_command": {"id": "later", "state": "processing"}}
            return result

        with monkeypatch.context() as patch:
            patch.setattr(AsyncIOMotorCollection, "find_one", observe)
            response = await barn._settle(db, row)
        if state in {"wrong_binding", "wrong_invoice"}:
            assert response.status_code == 409 and "was not bound" in response.text and len(reads) == 1
        elif state in ("missing", "unread"):
            assert response.status_code == 500 and response.json()["detail"]["verdict"] == "unknown", response.text
        elif state == "open":
            assert response.status_code == 409 and "open" in response.text, response.text
            assert "original checkout claim is still held" in response.text
        else:
            assert response.status_code == 409 and barn.INTENT in response.text, response.text
            expected = "original checkout claim is still held" if state == "original_held" else "original checkout claim is no longer held"
            assert expected in response.text, response.text
        assert not fake.reads and await barn._state(db, row) == (paid, receipts)
        assert len(await barn._settle_rows(db)) == 1

    asyncio.run(barn.scenario(check, monkeypatch))


@pytest.mark.parametrize("condition", ["disputed", "refunded", "clean"])
def test_retry_keeps_a_claim_held_when_the_recorded_payment_is_disputed_or_refunded(monkeypatch, condition):
    async def check(c, db, actors, actor):
        fake = barn._Paid()
        row, _ = await barn._setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await barn._bound(c, db, row, fake, monkeypatch)
        intent = fake.pay(session)
        capture_audit(monkeypatch, [])

        async def unavailable(*args, **kwargs):
            raise RuntimeError("synthetic first release unacknowledged")

        with monkeypatch.context() as patch:
            patch.setattr(commands, "finish_webhook", unavailable)
            first = await barn._settle(db, row)
        assert first.status_code == 500
        held = await barn._state(db, row)
        rows = await barn._settle_rows(db)
        assert held[0]["stripe_payment_intent_id"] == barn.INTENT and len(rows) == 1
        if condition == "disputed":
            intent["latest_charge"] = charge(disputed=True)
        elif condition == "refunded":
            intent["latest_charge"] = charge(amount_refunded=1)
        result = await barn._settle(db, row)
        if condition == "clean":
            assert result.status_code == 200 and result.json()["verdict"] == "claim_released", result.text
            after, _ = await barn._state(db, row)
            assert after == {**held[0], "financial_command": None}
            assert [entry["verdict"] for entry in await barn._settle_rows(db)].count("settled") == 1
        else:
            assert result.status_code == 409 and result.json()["detail"]["differs"] == ["charge_"+condition], result.text
            assert await barn._state(db, row) == held and await barn._settle_rows(db) == rows
        assert "refunded or disputed" in first.text.lower(), first.text

    asyncio.run(barn.scenario(check, monkeypatch))


@pytest.mark.parametrize("rail", ["barn", "provider"])
@pytest.mark.parametrize("where", ["after_payment", "before_payment", "insert_acknowledgment", "cancelled_row_unavailable"])
def test_cancelled_settle_attempts_one_local_row_only_for_its_confirmed_payment(monkeypatch, rail, where):
    async def check(db, row, fake):
        module = barn if rail == "barn" else provider
        hooks = barn_invoice_payments if rail == "barn" else service_provider_payments
        writer_name = "mark_invoice_paid" if rail == "barn" else "mark_provider_invoice_paid"
        write_payment = getattr(hooks, writer_name)
        insert = lookup.insert_row
        find = AsyncIOMotorCollection.find_one
        cancel_after_payment = where in {"after_payment", "cancelled_row_unavailable"}
        stopped = asyncio.CancelledError("synthetic request cancelled")
        insertions = []
        after_payment = False
        cancelled_reads = []
        sink = []
        capture_audit(monkeypatch, sink)

        async def writer(*args, **kwargs):
            nonlocal after_payment
            if where == "before_payment":
                raise stopped
            result = await write_payment(*args, **kwargs)
            after_payment = kwargs["outcome"].get("wrote") is True
            return result

        async def cancel_release(*args, **kwargs):
            raise stopped

        async def cancel_read(collection, *args, **kwargs):
            if after_payment and collection.name == "provider_invoices" and cancel_after_payment:
                cancelled_reads.append(1)
                raise stopped
            return await find(collection, *args, **kwargs)

        async def insert_once(db_, entry):
            insertions.append(entry["settle_id"])
            if where == "cancelled_row_unavailable":
                raise RuntimeError("synthetic billing action insert unavailable")
            stored = await insert(db_, entry)
            if where == "insert_acknowledgment":
                raise stopped
            return stored

        with monkeypatch.context() as patch:
            patch.setattr(hooks, writer_name, writer)
            if rail == "barn" and cancel_after_payment:
                patch.setattr(commands, "finish_webhook", cancel_release)
            patch.setattr(AsyncIOMotorCollection, "find_one", cancel_read)
            patch.setattr(lookup, "insert_row", insert_once)
            with pytest.raises(asyncio.CancelledError) as thrown:
                await module._settle(db, row)
        assert thrown.value is stopped
        assert len(cancelled_reads) == int(rail == "provider" and cancel_after_payment)
        expected = int(where != "before_payment")
        assert len(insertions) == expected, insertions
        entries = await module._settle_rows(db)
        assert len(entries) == int(expected and where != "cancelled_row_unavailable")
        stored = await db["invoices" if rail == "barn" else "provider_invoices"].find_one({"id": row["id"]})
        assert stored["status"] == ("paid" if expected else "open")
        audit_action = "admin.billing.invoice.checkout_settle" if rail == "barn" else provider.AUDIT
        [event] = [item for item in sink if item["action"] == audit_action]
        assert event["outcome"] == "uncertain"
        if expected:
            assert event["metadata"].get("row_recorded") is (where == "after_payment"), event["metadata"]
        if entries:
            [entry] = entries
            assert entry["verdict"] == "settled" and entry["payment_intent_id"] == module.INTENT
            assert entry["settle_id"] == event["metadata"]["action_id"]
            if rail == "barn" and cancel_after_payment:
                assert stored["financial_command"] and "claim_released" not in entry
        assert fake.reads == ([("session", stored["stripe_checkout_session_id"])]
                              + [("payment_intent", module.INTENT)] * (1 + expected))

    if rail == "barn":
        async def run(c, db, actors, actor):
            fake = barn._Paid()
            row, _ = await barn._setup(c, actors, actor, monkeypatch, fake, db=db)
            session = await barn._bound(c, db, row, fake, monkeypatch)
            fake.pay(session)
            await check(db, row, fake)
        asyncio.run(barn.scenario(run, monkeypatch))
    else:
        async def run(c, world):
            row, session = await provider._bound(c, world, monkeypatch)
            world.fake.pay(session)
            await check(world.db, row, world.fake)
        provider.run(run, monkeypatch)


@pytest.mark.parametrize("terminal", ["expired", "returned"])
@pytest.mark.parametrize("observed_claim", ["pending", "released", "unread",
                                          "marked_pending", "marked_released", "marked_unread"])
def test_advanced_terminal_receipt_reports_its_event_and_observed_claim(monkeypatch, terminal, observed_claim):
    async def check(c, db, actors, actor):
        fake = barn._Paid()
        row, _ = await barn._setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await barn._bound(c, db, row, fake, monkeypatch, "card" if terminal == "expired" else "bank_transfer")
        admission, _ = await barn._state(db, row)
        if terminal == "expired":
            events = [("evt_fixture_expiry", "checkout.session.expired", {"status": "expired", "payment_status": "unpaid"})]
        else:
            events = [("evt_fixture_authorized", "checkout.session.completed", {"payment_intent": barn.INTENT}),
                      ("evt_fixture_return", "checkout.session.async_payment_failed", {"payment_intent": barn.INTENT})]
        async with barn._hooks(db) as hook:
            for eid, kind, fields in events:
                payload = barn._event(eid, kind, session, row, **{"payment_status": "unpaid", **fields})
                assert (await hook.post(barn.WEBHOOK, json=payload)).status_code == 200
        current, receipts = await barn._state(db, row)
        assert current["financial_command"] is None and any(r["state"] == terminal for r in receipts)
        held_after_event = {**current, "financial_command": admission["financial_command"]}
        marked, _, claim_state = observed_claim.partition("_")
        initial = held_after_event if marked == "marked" else admission
        claim_state = claim_state or observed_claim
        find = AsyncIOMotorCollection.find_one
        reads = []
        fake.reads.clear()

        async def invoice_snapshot(collection, *args, **kwargs):
            if collection.name != "invoices":
                return await find(collection, *args, **kwargs)
            reads.append(1)
            if len(reads) == 1:
                return deepcopy(initial)
            if claim_state == "unread":
                raise RuntimeError("synthetic invoice read unavailable")
            if claim_state == "pending":
                return deepcopy(held_after_event)
            return deepcopy(current)

        with monkeypatch.context() as patch:
            patch.setattr(AsyncIOMotorCollection, "find_one", invoice_snapshot)
            result = await barn._settle(db, row)
        assert len(reads) == 2, result.text
        assert terminal in result.text, result.text
        if claim_state == "unread":
            assert result.status_code == 500 and result.json()["detail"]["verdict"] == "unknown"
        else:
            claim = "still held" if claim_state == "pending" else "no longer held"
            assert result.status_code == 409 and "original checkout claim is " + claim in result.text, result.text
            assert "settle step again" not in result.text.lower()
            if claim_state == "released":
                assert "resend that event" not in result.text.lower()
        assert fake.reads == [] and await barn._state(db, row) == (current, receipts)
        assert await barn._settle_rows(db) == []

    asyncio.run(barn.scenario(check, monkeypatch))

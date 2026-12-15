"""Operator settlement invariants. Only synthetic local invoice states and in-process payment records are used."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest
from motor.motor_asyncio import AsyncIOMotorCollection

from audit_test_support import capture_audit
from core import invoice_financial_commands
from routes import barn_invoice_payments, service_provider_payments
import test_invoice_checkout_settle as barn
import test_provider_checkout_settle as provider


async def bound_barn(c, db, actors, actor, monkeypatch):
    fake = barn._Paid()
    invoice, _ = await barn._setup(c, actors, actor, monkeypatch, fake, db=db)
    session = await barn._bound(c, db, invoice, fake, monkeypatch, rail="bank_transfer")
    fake.pay(session)
    return invoice, session


@pytest.mark.parametrize("state", [
    "eligible", "returned_at_write", "expired_at_write", "released_before_writer", "replacement_before_writer",
])
def test_operator_paid_write_selector_matches_only_the_original_eligible_claim(monkeypatch, state):
    """Evaluate the proposed payment update as a read against a separate fixture. No proposed payment write is run."""
    async def check(c, db, actors, actor):
        row, session = await bound_barn(c, db, actors, actor, monkeypatch)
        original, receipts = await barn._state(db, row)
        reader = deepcopy(original)
        if state == "released_before_writer":
            reader["financial_command"] = None
        elif state == "replacement_before_writer":
            reader["financial_command"]["id"] = "fixture-replacement-checkout"
        candidate = deepcopy(reader)
        if state == "returned_at_write":
            candidate["settlement_status"] = "returned"
        elif state == "expired_at_write":
            candidate["last_expired_checkout_session_id"] = session["id"]
        await db.operator_selector_fixture.insert_one(candidate)
        selected = []
        writer = barn_invoice_payments.mark_invoice_paid
        real_find = AsyncIOMotorCollection.find_one
        real_update = AsyncIOMotorCollection.update_one

        async def find_snapshot(collection, *args, **kwargs):
            if collection.name == "invoices":
                return deepcopy(reader)
            return await real_find(collection, *args, **kwargs)

        async def evaluate_selector(collection, selector, update, *args, **kwargs):
            if collection.name == "invoices":
                assert update["$set"]["status"] == "paid"
                selected.append(await real_find(db.operator_selector_fixture, selector) is not None)
                return SimpleNamespace(matched_count=0)
            return await real_update(collection, selector, update, *args, **kwargs)

        async def inspect_operator_write(*args, **kwargs):
            with monkeypatch.context() as patch:
                patch.setattr(AsyncIOMotorCollection, "find_one", find_snapshot)
                patch.setattr(AsyncIOMotorCollection, "update_one", evaluate_selector)
                return await writer(*args, **kwargs)

        monkeypatch.setattr(barn_invoice_payments, "mark_invoice_paid", inspect_operator_write)
        capture_audit(monkeypatch, [])
        result = await barn._settle(db, row)
        assert result.status_code == 409, result.text
        assert any(selected) == (state == "eligible"), (state, selected)
        assert await barn._state(db, row) == (original, receipts)
        assert await barn._settle_rows(db) == []

    asyncio.run(barn.scenario(check, monkeypatch))


@pytest.mark.parametrize("stage", ["first_read", "after_unmatched_write"])
def test_recovery_does_not_release_a_different_held_claim(monkeypatch, stage):
    """Only observe the proposed release. The fixture with a different claim is a separate read-only snapshot."""
    async def check(c, db, actors, actor):
        row, _ = await bound_barn(c, db, actors, actor, monkeypatch)
        original, receipts = await barn._state(db, row)
        paid = deepcopy(original)
        paid.update(status="paid", stripe_payment_intent_id=barn.INTENT)
        paid["financial_command"]["id"] = "fixture-later-claim"
        writer = barn_invoice_payments.mark_invoice_paid
        find = AsyncIOMotorCollection.find_one
        reads, release_attempts = [], []

        async def read_snapshot(collection, *args, **kwargs):
            if collection.name != "invoices":
                return await find(collection, *args, **kwargs)
            reads.append(1)
            return deepcopy(original if stage == "after_unmatched_write" and len(reads) == 1 else paid)

        async def unmatched(collection, selector, update):
            assert collection.name == "invoices" and update["$set"]["status"] == "paid"
            return SimpleNamespace(matched_count=0)

        async def observe_release(db_, invoice, obj, *, state):
            release_attempts.append(invoice["financial_command"]["id"])
            return False

        async def inspect_recovery(*args, **kwargs):
            with monkeypatch.context() as patch:
                patch.setattr(AsyncIOMotorCollection, "find_one", read_snapshot)
                patch.setattr(AsyncIOMotorCollection, "update_one", unmatched)
                patch.setattr(invoice_financial_commands, "finish_webhook", observe_release)
                return await writer(*args, **kwargs)

        monkeypatch.setattr(barn_invoice_payments, "mark_invoice_paid", inspect_recovery)
        capture_audit(monkeypatch, [])
        result = await barn._settle(db, row)
        assert result.status_code == 409 and len(reads) == (1 if stage == "first_read" else 2), result.text
        assert release_attempts == []
        assert await barn._state(db, row) == (original, receipts)
        assert await barn._settle_rows(db) == []

    asyncio.run(barn.scenario(check, monkeypatch))


@pytest.mark.parametrize("status", ["partially_refunded", "refunded"])
def test_claim_only_release_records_the_observed_invoice_status(monkeypatch, status):
    async def check(c, db, actors, actor):
        row, _ = await bound_barn(c, db, actors, actor, monkeypatch)
        await db.invoices.update_one({"id": row["id"]}, {"$set": {
            "status": status, "stripe_payment_intent_id": barn.INTENT,
        }})
        before, _ = await barn._state(db, row)
        sink = []
        capture_audit(monkeypatch, sink)
        result = await barn._settle(db, row)
        assert result.status_code == 200 and result.json()["verdict"] == "claim_released", result.text
        after, _ = await barn._state(db, row)
        assert after == {**before, "financial_command": None}
        [entry] = await barn._settle_rows(db)
        assert entry["claim_released"] is True and entry["verdict"] == "claim_released"
        [audit] = [event["metadata"] for event in sink if event["action"] == "admin.billing.invoice.checkout_settle"]
        assert audit["before"] == {"status": status, "command_state": "provider_pending"}
        assert audit["after"] == {"status": status, "command_state": None}

    asyncio.run(barn.scenario(check, monkeypatch))


@pytest.mark.parametrize("claim_only", [False, True], ids=["payment_written", "claim_only"])
@pytest.mark.parametrize("readback", ["read_back", "other_claim", "still_held", "unread"])
def test_lost_release_acknowledgment_does_not_claim_a_known_release(monkeypatch, claim_only, readback):
    async def check(c, db, actors, actor):
        row, _ = await bound_barn(c, db, actors, actor, monkeypatch)
        if claim_only:
            await db.invoices.update_one({"id": row["id"]}, {"$set": {
                "status": "partially_refunded", "stripe_payment_intent_id": barn.INTENT,
            }})
        initial, _ = await barn._state(db, row)
        finish = invoice_financial_commands.finish_webhook
        find = AsyncIOMotorCollection.find_one
        post_release = False

        async def release_then_lose_reply(*args, **kwargs):
            nonlocal post_release
            if readback != "still_held":
                assert await finish(*args, **kwargs) is True
            post_release = True
            raise RuntimeError("synthetic release acknowledgment lost")

        async def read_after_release(collection, *args, **kwargs):
            if post_release and collection.name == "invoices":
                if readback == "unread":
                    raise RuntimeError("synthetic invoice read unavailable")
                if readback == "other_claim":
                    observed = await find(collection, *args, **kwargs)
                    return {**observed, "financial_command": {"id": "fixture-later-claim", "state": "processing"}}
            return await find(collection, *args, **kwargs)

        sink = []
        capture_audit(monkeypatch, sink)
        with monkeypatch.context() as patch:
            patch.setattr(invoice_financial_commands, "finish_webhook", release_then_lose_reply)
            patch.setattr(AsyncIOMotorCollection, "find_one", read_after_release)
            result = await barn._settle(db, row)
        assert result.status_code == 500 and post_release, result.text
        after, _ = await barn._state(db, row)
        assert bool(after["financial_command"]) == (readback == "still_held")
        [event] = [event for event in sink if event["action"] == "admin.billing.invoice.checkout_settle"]
        assert event["outcome"] == "uncertain"
        metadata = event["metadata"]
        assert metadata.get("before") == {"status": initial["status"], "command_state": "provider_pending"}
        expected_verdict = "unknown" if claim_only else "settled_claim_unreleased" if readback == "still_held" else "settled"
        assert metadata["verdict"] == expected_verdict
        assert "claim_released" in metadata and metadata["claim_released"] is (False if readback == "still_held" else None)
        if readback == "still_held":
            assert metadata["after"] == {"status": after["status"], "command_state": "provider_pending"}
            assert "claim is still held" in result.text and "Run the settle step again" in result.text
        elif readback == "unread":
            assert metadata.get("after") == {"status": "not_read", "command_state": "not_read"}
            assert "Check the invoice" in result.text and "if the original checkout claim is still held" in result.text
        else:
            assert metadata["after"] == {"status": after["status"], "command_state": "processing" if readback == "other_claim" else None}
            assert "original checkout claim is no longer held" in result.text
            assert "Run the settle step again" not in result.text
        entries = await barn._settle_rows(db)
        if claim_only:
            assert entries == []
        else:
            [entry] = entries
            assert entry["verdict"] == "settled"
            if readback == "still_held":
                assert entry["claim_released"] is False
            else:
                assert "claim_released" not in entry

    asyncio.run(barn.scenario(check, monkeypatch))


def test_provider_refusal_keeps_its_reason_and_marks_unread_after_state(monkeypatch):
    async def check(c, world):
        row, session = await provider._bound(c, world, monkeypatch, "bank_transfer")
        world.fake.pay(session)
        initial = await provider._state(world.db, row)
        code = "invoice_destination_requires_reconciliation"
        find = AsyncIOMotorCollection.find_one
        refused = False

        async def refuse(db, invoice_id, obj, **kwargs):
            nonlocal refused
            refused = True
            return service_provider_payments.ledger.STATUS_FAILED, f"{code} {invoice_id}", invoice_id

        async def fail_next_read(collection, *args, **kwargs):
            if refused and collection.name == "provider_invoices":
                raise RuntimeError("synthetic invoice read unavailable")
            return await find(collection, *args, **kwargs)

        sink = []
        capture_audit(monkeypatch, sink)
        with monkeypatch.context() as patch:
            patch.setattr(service_provider_payments, "mark_provider_invoice_paid", refuse)
            patch.setattr(AsyncIOMotorCollection, "find_one", fail_next_read)
            result = await provider._settle(world.db, row)
        assert result.status_code == 409 and result.json()["detail"]["differs"] == [code], result.text
        [event] = [event for event in sink if event["action"] == provider.AUDIT]
        assert event["outcome"] == "refused" and event["metadata"]["differs"] == [code]
        assert event["metadata"]["before"] == {key: initial.get(key) for key in ("status", "settlement_status")}
        assert event["metadata"]["after"] == {"status": "not_read", "settlement_status": "not_read"}
        assert await provider._state(world.db, row) == initial and await provider._settle_rows(world.db) == []

    provider.run(check, monkeypatch)


def test_unconfirmed_recovery_reports_the_payment_seen_before_releasing_its_claim(monkeypatch):
    async def check(c, db, actors, actor):
        fake = barn._Paid()
        row, _ = await barn._setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await barn._bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        releases = []

        async def release_unconfirmed(db_, invoice, obj, *, state):
            releases.append(invoice["financial_command"]["id"])
            raise RuntimeError("synthetic receipt acknowledgment unavailable")

        sink = []
        capture_audit(monkeypatch, sink)
        with monkeypatch.context() as patch:
            patch.setattr(invoice_financial_commands, "finish_webhook", release_unconfirmed)
            barn._deliver_at(fake, patch, db, "during_the_session_read", barn._late(session, row, "card"), code=500)
            result = await barn._settle(db, row)
        assert result.status_code == 500 and len(releases) == 2 and releases[0] == releases[1], result.text
        assert "its checkout claim could not be confirmed released" in result.text
        assert "could not confirm whether it settled" not in result.text
        [uncertain] = [event for event in sink if event["action"] == "admin.billing.invoice.checkout_settle"]
        assert uncertain["outcome"] == "uncertain"
        assert uncertain["metadata"]["before"] == {"status": "paid", "command_state": "provider_pending"}
        assert await barn._settle_rows(db) == []
        recovered = await barn._settle(db, row)
        assert recovered.status_code == 200 and recovered.json()["verdict"] == "claim_released", recovered.text
        [entry] = await barn._settle_rows(db)
        assert entry["verdict"] == "claim_released" and entry["claim_released"] is True

    asyncio.run(barn.scenario(check, monkeypatch))


@pytest.mark.parametrize("origin", ["operator", "webhook"])
def test_journal_keeps_processor_protection_and_records_how_payment_was_verified(monkeypatch, origin):
    from core import financial_journal

    async def check(c, db, actors, actor):
        fake = barn._Paid()
        row, _ = await barn._setup(c, actors, actor, monkeypatch, fake, db=db)
        issued = await db.invoices.find_one({"id": row["id"]})
        await db.invoices.update_one({"id": row["id"]}, {"$set": {"financial_ledger": financial_journal.initialize(issued)}})
        session = await barn._bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        capture_audit(monkeypatch, [])
        if origin == "operator":
            result = await barn._settle(db, row)
        else:
            async with barn._hooks(db) as hook:
                result = await hook.post(barn.WEBHOOK, json=barn._late(session, row, "card"))
        assert result.status_code == 200, result.text
        stored, _ = await barn._state(db, row)
        [entry] = [e for e in stored["financial_ledger"]["entries"] if e["kind"] == "processor_payment"]
        assert entry["payment_basis"] == financial_journal.PROCESSOR_BASIS
        assert entry["evidence_reference"] == barn.INTENT and entry["amount_cents"] > 0
        origin_evidence = entry["evidence"]["provider"]
        assert origin_evidence == stored["payment_evidence"]["provider"]
        if origin == "operator":
            assert origin_evidence["authenticity"] == "authenticated_provider_response"
            assert origin_evidence["event_id"] is None and origin_evidence["event_type"] == "operator.checkout_settle"
        else:
            assert origin_evidence["event_id"] == "evt_late" and origin_evidence["event_type"] == "checkout.session.completed"

    asyncio.run(barn.scenario(check, monkeypatch))


@pytest.mark.parametrize("origin", ["operator", "webhook"])
def test_confirmed_payment_attempts_its_financial_audit_once_across_release_recovery(monkeypatch, origin):
    async def check(c, db, actors, actor):
        fake = barn._Paid()
        row, _ = await barn._setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await barn._bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        sink = []
        capture_audit(monkeypatch, sink)
        with monkeypatch.context() as patch:
            barn._fail_release_once(patch)
            if origin == "operator":
                first = await barn._settle(db, row)
            else:
                async with barn._hooks(db) as hook:
                    first = await hook.post(barn.WEBHOOK, json=barn._late(session, row, "card"))
        assert first.status_code == 500, first.text
        paid, _ = await barn._state(db, row)
        assert paid["status"] == "paid" and paid["financial_command"]["state"] == "provider_pending"
        financial = [event for event in sink if event["action"] == "invoice.processor_settled"]
        assert len(financial) == 1
        assert financial[0]["resource_id"] == row["id"] and financial[0]["metadata"]["payment_intent_id"] == barn.INTENT
        if origin == "operator":
            [operator_audit] = [event for event in sink if event["action"] == "admin.billing.invoice.checkout_settle"]
            assert operator_audit["outcome"] == "uncertain"
        second = await barn._settle(db, row)
        assert second.status_code == 200 and second.json()["verdict"] == "claim_released", second.text
        assert [event for event in sink if event["action"] == "invoice.processor_settled"] == financial
        done, _ = await barn._state(db, row)
        assert done == {**paid, "financial_command": None}

    asyncio.run(barn.scenario(check, monkeypatch))


@pytest.mark.parametrize("acknowledged", [True, False], ids=["outcome_acknowledged", "outcome_unconfirmed"])
def test_original_payment_row_records_its_own_uncertain_audit_acknowledgment(monkeypatch, acknowledged):
    from core import audit

    async def check(c, db, actors, actor):
        row, _ = await bound_barn(c, db, actors, actor, monkeypatch)
        sink = []
        capture_audit(monkeypatch, sink)
        record = audit.record_required
        attempted = []

        async def record_outcome(**kwargs):
            if kwargs["action"] == "admin.billing.invoice.checkout_settle":
                attempted.append((kwargs["outcome"], kwargs["status_code"], kwargs["metadata"]["action_id"]))
                if not acknowledged:
                    raise audit.AuditUnavailable(kwargs["action"])
            return await record(**kwargs)

        with monkeypatch.context() as patch:
            barn._fail_release_once(patch)
            patch.setattr(audit, "record_required", record_outcome)
            response = await barn._settle(db, row)
        assert response.status_code == 500 and "original checkout claim is still held" in response.text, response.text
        [payment] = await barn._settle_rows(db)
        assert attempted == [("uncertain", 500, payment["settle_id"])]
        assert payment["verdict"] == "settled" and payment["claim_released"] is False
        assert payment.get("audit_outcome_recorded") is acknowledged
        recovered = await barn._settle(db, row)
        assert recovered.status_code == 200 and recovered.json()["verdict"] == "claim_released"
        entries = await barn._settle_rows(db)
        assert len(entries) == 2 and payment in entries
        [release] = [entry for entry in entries if entry["verdict"] == "claim_released"]
        assert release["settle_id"] != payment["settle_id"] and release["audit_outcome_recorded"] is True

    asyncio.run(barn.scenario(check, monkeypatch))


def test_refused_open_request_reports_the_original_claim_seen_on_the_paid_readback(monkeypatch):
    """Observe a writer refusal and its final paid snapshot without performing a payment or release."""
    async def check(c, db, actors, actor):
        row, _ = await bound_barn(c, db, actors, actor, monkeypatch)
        original, receipts = await barn._state(db, row)
        assert original["status"] == "open"
        paid = {**original, "status": "paid", "stripe_payment_intent_id": barn.INTENT}
        refusals = []
        real_find = AsyncIOMotorCollection.find_one

        async def refuse_writer(*args, operator_claim, **kwargs):
            refusals.append(operator_claim["id"])
            return barn_invoice_payments.ledger.STATUS_FAILED, "invoice_payment_evidence_mismatch", row["id"]

        async def read_after_refusal(collection, selector, *args, **kwargs):
            if refusals and collection.name == "invoices" and selector.get("id") == row["id"]:
                return deepcopy(paid)
            return await real_find(collection, selector, *args, **kwargs)

        sink = []
        capture_audit(monkeypatch, sink)
        with monkeypatch.context() as patch:
            patch.setattr(barn_invoice_payments, "mark_invoice_paid", refuse_writer)
            patch.setattr(AsyncIOMotorCollection, "find_one", read_after_refusal)
            result = await barn._settle(db, row)

        assert refusals == [original["financial_command"]["id"]]
        assert result.status_code == 409, result.text
        detail = result.json()["detail"]
        assert isinstance(detail, dict), detail
        assert detail["verdict"] == "held" and detail["differs"] == ["invoice_payment_evidence_mismatch"]
        assert "already recorded paid" in detail["next_step"]
        [event] = [entry for entry in sink if entry["action"] == "admin.billing.invoice.checkout_settle"]
        assert event["outcome"] == "refused" and event["metadata"]["differs"] == detail["differs"]
        assert event["metadata"]["after"] == {"status": "paid", "command_state": "provider_pending"}
        assert await barn._state(db, row) == (original, receipts)
        assert await barn._settle_rows(db) == []

    asyncio.run(barn.scenario(check, monkeypatch))


@pytest.mark.parametrize("stored_id,reason", [
    pytest.param(None, "invoice_payment_intent_unknown", id="missing"),
    pytest.param("pi_fixture_other", "invoice_paid_by_another_payment_intent", id="different"),
])
def test_bound_payment_event_records_only_known_payment_identity_on_refusal(monkeypatch, stored_id, reason):
    async def check(c, db, actors, actor):
        fake = barn._Paid()
        row, _ = await barn._setup(c, actors, actor, monkeypatch, fake, db=db)
        session = await barn._bound(c, db, row, fake, monkeypatch)
        fake.pay(session)
        update = {"$set": {"status": "paid"}}
        if stored_id is None:
            update["$unset"] = {"stripe_payment_intent_id": ""}
        else:
            update["$set"]["stripe_payment_intent_id"] = stored_id
        await db.invoices.update_one({"id": row["id"]}, update)
        baseline = await barn._state(db, row)
        reads_before = list(fake.reads)

        async with barn._hooks(db) as hook:
            response = await hook.post(barn.WEBHOOK, json=barn._late(session, row, "card"))

        assert response.status_code == 200, response.text
        delivery = await db.barn_invoice_billing_events.find_one({"id": "evt_late"})
        assert delivery["processing_status"] == "failed"
        assert delivery["summary"].split()[0] == reason, delivery["summary"]
        assert await barn._state(db, row) == baseline
        assert fake.reads == reads_before
        assert await barn._settle_rows(db) == []

    asyncio.run(barn.scenario(check, monkeypatch))

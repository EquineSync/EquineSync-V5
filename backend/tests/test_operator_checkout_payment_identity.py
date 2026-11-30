"""Operator payment identity with ordinary read-only provider doubles and disposable invoice fixtures."""
import asyncio
import hashlib
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from motor.motor_asyncio import AsyncIOMotorCollection

from audit_test_support import capture_audit
from core import invoice_financial_commands
from routes import barn_invoice_payments, service_provider_payments
import test_invoice_checkout_settle as barn
import test_provider_checkout_settle as provider


def payment_case(kind, rail, monkeypatch, check):
    """Give the same assertions the normal bound barn or provider checkout."""
    if kind == "barn":
        async def run_barn(c, db, actors, actor):
            fake = barn._Paid()
            row, _ = await barn._setup(c, actors, actor, monkeypatch, fake, db=db)
            session = await barn._bound(c, db, row, fake, monkeypatch, rail)
            fake.pay(session)
            await check(db, row, session, fake, db.invoices, barn, barn_invoice_payments, "mark_invoice_paid")
        asyncio.run(barn.scenario(run_barn, monkeypatch))
    else:
        async def run_provider(c, world):
            row, session = await provider._bound(c, world, monkeypatch, rail)
            world.fake.pay(session)
            await check(world.db, row, session, world.fake, world.db.provider_invoices, provider,
                        service_provider_payments, "mark_provider_invoice_paid")
        provider.run(run_provider, monkeypatch)


@pytest.mark.parametrize("kind", ["barn", "provider"])
@pytest.mark.parametrize("rail", ["card", "bank_transfer"])
def test_expanded_session_payment_reaches_the_shared_writer_as_its_verified_id(monkeypatch, kind, rail):
    async def check(db, row, session, fake, collection, routes, hooks, name):
        intent_id = session["payment_intent"]
        session["payment_intent"] = {"id": intent_id, "object": "payment_intent"}
        original_session = deepcopy(session)
        evidence = {"session": original_session, "payment_intent": fake.intents[intent_id]}
        digest = hashlib.sha256(json.dumps(evidence, sort_keys=True, default=str).encode()).hexdigest()
        real = getattr(hooks, name)
        proposed = []

        async def observe(db_, invoice_id, obj, **kwargs):
            proposed.append(obj["payment_intent"])
            return await real(db_, invoice_id, obj, **kwargs)

        monkeypatch.setattr(hooks, name, observe)
        capture_audit(monkeypatch, [])
        result = await routes._settle(db, row)
        assert proposed == [intent_id]
        assert result.status_code == 200 and result.json()["verdict"] == "settled", result.text
        after = await collection.find_one({"id": row["id"]})
        assert after["status"] == "paid" and after["stripe_payment_intent_id"] == intent_id
        if kind == "barn":
            assert after["payment_evidence"]["provider"]["raw_sha256"] == digest
        assert session == original_session
        [entry] = await routes._settle_rows(db)
        assert entry["payment_intent_id"] == intent_id

    payment_case(kind, rail, monkeypatch, check)


@pytest.mark.parametrize("kind,rail", [("barn", "bank_transfer"), ("provider", "card")])
@pytest.mark.parametrize("stage", ["before_writer", "after_refusal"])
def test_paid_invoice_without_a_stored_payment_id_has_unknown_identity(monkeypatch, kind, rail, stage):
    """Compare separate read-only snapshots without making a payment or modifying the recorded invoice."""
    async def check(db, row, session, fake, collection, routes, hooks, name):
        find = AsyncIOMotorCollection.find_one
        initial = await collection.find_one({"id": row["id"]})
        attempted = []
        refusal = "invoice_state_requires_reconciliation"

        async def observed_read(coll, query, *args, **kwargs):
            value = await find(coll, query, *args, **kwargs)
            if not value or coll.name != collection.name or query != {"id": row["id"]}:
                return value
            current_projection = args and args[0].get("status") == 1 and "stripe_payment_intent_id" in args[0]
            if (stage == "before_writer" and current_projection) or (stage == "after_refusal" and attempted):
                return {**value, "status": "paid", "stripe_payment_intent_id": None}
            return value

        async def observe_refusal(db_, invoice_id, obj, **kwargs):
            attempted.append(invoice_id)
            return hooks.ledger.STATUS_FAILED, f"{refusal} {invoice_id}", invoice_id

        sink = []
        capture_audit(monkeypatch, sink)
        with monkeypatch.context() as patch:
            patch.setattr(AsyncIOMotorCollection, "find_one", observed_read)
            patch.setattr(hooks, name, observe_refusal)
            result = await routes._settle(db, row)
        assert result.status_code == 409, result.text
        detail = result.json()["detail"]
        assert detail["verdict"] == "held" and detail["differs"] == ["invoice_payment_intent_unknown"]
        assert "no PaymentIntent" in detail["next_step"] and "another payment" not in detail["next_step"]
        [event] = [event for event in sink if event["action"].endswith(".checkout_settle")]
        assert event["outcome"] == "refused" and event["metadata"]["differs"] == detail["differs"]
        assert event["metadata"]["after"]["status"] == "paid"
        if stage == "after_refusal":
            assert attempted == [row["id"]] and event["metadata"].get("refusal") == refusal
        else:
            assert attempted == []
        assert await collection.find_one({"id": row["id"]}) == initial and await routes._settle_rows(db) == []

    payment_case(kind, rail, monkeypatch, check)


@pytest.mark.parametrize("stored", [None, "pi_fixture_other"], ids=["missing", "different"])
def test_original_barn_claim_is_not_released_without_the_verified_payment_id(monkeypatch, stored):
    async def check(db, row, session, fake, collection, routes, hooks, name):
        original, receipts = await barn._state(db, row)
        paid = {**original, "status": "paid", "stripe_payment_intent_id": stored}
        find = AsyncIOMotorCollection.find_one
        writer = getattr(hooks, name)
        releases = []

        async def read_paid_row(coll, *args, **kwargs):
            return deepcopy(paid) if coll.name == "invoices" else await find(coll, *args, **kwargs)

        async def binding_unconfirmed(*args):
            return False

        async def observe_release(db_, invoice, obj, *, state):
            releases.append(invoice["financial_command"]["id"])
            return False

        async def inspect_recovery(*args, **kwargs):
            with monkeypatch.context() as patch:
                patch.setattr(AsyncIOMotorCollection, "find_one", read_paid_row)
                patch.setattr(hooks, "_bound_by_lookup", binding_unconfirmed)
                patch.setattr(invoice_financial_commands, "finish_webhook", observe_release)
                return await writer(*args, **kwargs)

        monkeypatch.setattr(hooks, name, inspect_recovery)
        capture_audit(monkeypatch, [])
        result = await barn._settle(db, row)
        assert result.status_code == 409, result.text
        assert releases == []
        expected = "invoice_payment_intent_unknown" if stored is None else "invoice_paid_by_another_payment_intent"
        assert result.json()["detail"]["differs"] == [expected]
        assert await barn._state(db, row) == (original, receipts) and await barn._settle_rows(db) == []

    payment_case("barn", "card", monkeypatch, check)


@pytest.mark.parametrize("kind", ["barn", "provider"])
@pytest.mark.parametrize("latest,intent_changes,reasons", [
    pytest.param({"amount_refunded": 1}, {}, ["charge_refunded"], id="refund"),
    pytest.param({"disputed": True}, {}, ["charge_disputed"], id="dispute"),
    pytest.param({"amount_refunded": 1, "disputed": True}, {}, ["charge_refunded", "charge_disputed"], id="both"),
    pytest.param({"amount_refunded": 1}, {"transfer_data": {"destination": "other-account"}},
                 ["charge_refunded", "invoice_destination_requires_reconciliation"], id="refund_and_destination"),
    pytest.param(None, {}, None, id="unreadable"),
    pytest.param(None, {"status": "processing"}, ["payment_intent_not_succeeded"], id="pending"),
    pytest.param({}, {"id": "different-fixture-payment"}, ["payment_intent_not_the_sessions"], id="different_id"),
    pytest.param({}, {"metadata": {}}, ["payment_intent_names_another_invoice"], id="invoice_metadata"),
    pytest.param({}, {"amount": 7}, ["amount"], id="amount"),
    pytest.param({}, {"currency": "cad"}, ["currency"], id="currency"),
    pytest.param({"amount_refunded": 1, "disputed": True},
                 {"metadata": {}, "amount": 7, "currency": "cad", "transfer_data": {"destination": "other-account"}},
                 ["payment_intent_names_another_invoice", "charge_refunded", "charge_disputed", "amount", "currency",
                  "invoice_destination_requires_reconciliation"], id="all_differences"),
    pytest.param({}, {"description": "final observation"}, [], id="clean"),
])
def test_operator_uses_charge_on_the_existing_final_destination_read(monkeypatch, kind, latest, intent_changes, reasons):
    async def check(db, row, session, fake, collection, routes, hooks, name):
        intent_id = session["payment_intent"]
        first = await routes._state(db, row)
        original_evidence = {"session": deepcopy(session), "payment_intent": deepcopy(fake.intents[intent_id])}
        sink = []
        capture_audit(monkeypatch, sink)
        reads = []
        retrieve = fake.payment_intents.retrieve

        def next_record(intent, params=None, options=None):
            reads.append((intent, params))
            if len(reads) == 2:
                fake.intents[intent].update(intent_changes)
                fake.intents[intent]["latest_charge"] = None if latest is None else barn.charge(**latest)
            return retrieve(intent, params, options)

        monkeypatch.setattr(fake.payment_intents, "retrieve", next_record)
        result = await routes._settle(db, row)
        assert [intent for intent, _ in reads] == [intent_id, intent_id]
        expected_status = 502 if reasons is None else 409 if reasons else 200
        assert result.status_code == expected_status, result.text
        assert all((params or {}).get("expand") == ["latest_charge"] for _, params in reads)
        [event] = [e for e in sink if e["action"].endswith("checkout_settle")]
        if reasons == []:
            assert result.json()["verdict"] == "settled"
            stored = await collection.find_one({"id": row["id"]})
            assert stored["status"] == "paid"
            assert len(await routes._settle_rows(db)) == 1
            if kind == "barn":
                assert original_evidence["payment_intent"] != fake.intents[intent_id]
                raw = json.dumps(original_evidence, sort_keys=True, default=str).encode()
                assert stored["payment_evidence"]["provider"]["raw_sha256"] == hashlib.sha256(raw).hexdigest()
        else:
            if reasons is None:
                assert result.json()["detail"] == "Stripe could not be read; nothing was changed. Try again."
                assert event["metadata"]["verdict"] == "stripe_unreadable"
            else:
                detail = result.json()["detail"]
                assert detail["verdict"] == "held" and detail["differs"] == reasons
                assert event["metadata"]["differs"] == reasons
            assert event["outcome"] == "refused"
            assert await routes._state(db, row) == first
            assert await routes._settle_rows(db) == []

    payment_case(kind, "card", monkeypatch, check)


@pytest.mark.parametrize("kind", ["barn", "provider"])
def test_ordinary_bound_event_keeps_its_single_destination_only_read(monkeypatch, kind):
    async def check(db, row, session, fake, collection, routes, hooks, name):
        reads = []
        retrieve = fake.payment_intents.retrieve

        def record(intent, params=None, options=None):
            reads.append((intent, params))
            return retrieve(intent, params, options)

        monkeypatch.setattr(fake.payment_intents, "retrieve", record)
        status, _, _ = await getattr(hooks, name)(db, row["id"], session)
        assert status == hooks.ledger.STATUS_OK
        assert reads == [(session["payment_intent"], None)]
        assert (await collection.find_one({"id": row["id"]}))["status"] == "paid"

    payment_case(kind, "card", monkeypatch, check)


@pytest.mark.parametrize("kind", ["barn", "provider"])
@pytest.mark.parametrize("writer_sees", ["missing_marker", "other_session", "other_lookup"])
def test_operator_fresh_payment_requires_its_original_binding_on_the_writer_read(monkeypatch, kind, writer_sees):
    """A consistency check on local read projections. Observe proposed writes without executing one."""
    async def check(db, row, session, fake, invoices, routes, hooks, name):
        original = await routes._state(db, row)
        reads_before = len(fake.reads)
        proposed = []
        writer = getattr(hooks, name)
        read = AsyncIOMotorCollection.find_one
        update = AsyncIOMotorCollection.update_one

        async def read_binding(collection, *args, **kwargs):
            state = await read(collection, *args, **kwargs)
            if not state:
                return state
            if kind == "barn" and collection.name == invoice_financial_commands.COLLECTION:
                marker, id_field = state, "bound_by_lookup"
            elif kind == "provider" and collection.name == invoices.name:
                marker, id_field = state.get("checkout_lookup_bind", {}), "lookup_id"
            else:
                return state
            if writer_sees == "missing_marker":
                if kind == "barn":
                    marker.pop(id_field, None)
                else:
                    state.pop("checkout_lookup_bind", None)
            elif writer_sees == "other_session":
                marker["session_id"] = "cs_fixture_other"
            else:
                marker[id_field] = "lookup-fixture-other"
            return state

        async def observe_update(collection, selector, command, *args, **kwargs):
            if collection.name == invoices.name:
                proposed.append(command)
                return SimpleNamespace(matched_count=0)
            return await update(collection, selector, command, *args, **kwargs)

        async def inspect(*args, **kwargs):
            with monkeypatch.context() as patch:
                patch.setattr(AsyncIOMotorCollection, "find_one", read_binding)
                patch.setattr(AsyncIOMotorCollection, "update_one", observe_update)
                return await writer(*args, **kwargs)

        monkeypatch.setattr(hooks, name, inspect)
        sink = []
        capture_audit(monkeypatch, sink)
        result = await routes._settle(db, row)
        assert proposed == []
        assert result.status_code == 409, result.text
        detail = result.json()["detail"]
        assert detail["verdict"] == "held" and detail["differs"] == ["checkout_binding_not_confirmed"]
        assert fake.reads[reads_before:] == [("session", session["id"]), ("payment_intent", session["payment_intent"])]
        assert await routes._state(db, row) == original and await routes._settle_rows(db) == []
        [event] = [e for e in sink if e["action"].endswith("checkout_settle")]
        assert event["outcome"] == "refused" and event["metadata"]["differs"] == detail["differs"]

    payment_case(kind, "card", monkeypatch, check)


@pytest.mark.parametrize("snapshot", ["matching", "other_lookup", "other_payee"])
def test_provider_operator_payment_write_retains_the_binding_and_payee_it_read(monkeypatch, snapshot):
    """Evaluate the proposed selector on an independent local projection, without writing an invoice."""
    async def check(db, row, session, fake, invoices, routes, hooks, name):
        original = await routes._state(db, row)
        projection = deepcopy(original)
        if snapshot == "other_lookup":
            projection["checkout_lookup_bind"]["lookup_id"] = "lookup-fixture-other"
        elif snapshot == "other_payee":
            projection["payee_connect_account_id"] = "acct_fixture_other"
        await db.operator_provider_write_fixture.insert_one(projection)
        selected = []
        update = AsyncIOMotorCollection.update_one

        async def check_selector(collection, selector, command, *args, **kwargs):
            if collection.name == invoices.name:
                assert command["$set"]["status"] == "paid"
                selected.append(await db.operator_provider_write_fixture.find_one(selector) is not None)
                return SimpleNamespace(matched_count=0)
            return await update(collection, selector, command, *args, **kwargs)

        capture_audit(monkeypatch, [])
        with monkeypatch.context() as patch:
            patch.setattr(AsyncIOMotorCollection, "update_one", check_selector)
            result = await routes._settle(db, row)
        assert result.status_code == 409, result.text
        assert selected and all(value == (snapshot == "matching") for value in selected), selected
        assert await routes._state(db, row) == original and await routes._settle_rows(db) == []

    payment_case("provider", "card", monkeypatch, check)


@pytest.mark.parametrize("operator", [True, False], ids=["operator", "event"])
def test_provider_payment_retry_uses_the_supported_callers_write_limit(monkeypatch, operator):
    async def check(db, row, session, fake, invoices, routes, hooks, name):
        baseline = await routes._state(db, row)
        previous_reads = len(fake.reads)
        attempts = []
        update = AsyncIOMotorCollection.update_one

        async def conditional_reply(collection, selector, command, *args, **kwargs):
            if collection.name == invoices.name and command.get("$set", {}).get("status") == "paid":
                attempts.append(selector)
                if operator or len(attempts) == 1:
                    return SimpleNamespace(matched_count=0)
            return await update(collection, selector, command, *args, **kwargs)

        sink = []
        capture_audit(monkeypatch, sink)
        monkeypatch.setattr(AsyncIOMotorCollection, "update_one", conditional_reply)
        if operator:
            result = await routes._settle(db, row)
            assert len(attempts) == 1, len(attempts)
            assert result.status_code == 409 and result.json()["detail"]["differs"] == ["invoice_changed_during_settlement"]
            assert await routes._state(db, row) == baseline and await routes._settle_rows(db) == []
            [event] = [entry for entry in sink if entry["action"].endswith("checkout_settle")]
            assert event["outcome"] == "refused" and event["metadata"]["differs"] == ["invoice_changed_during_settlement"]
            assert fake.reads[previous_reads:] == [("session", session["id"]), ("payment_intent", session["payment_intent"]),
                                                   ("payment_intent", session["payment_intent"])]
        else:
            status, _, _ = await getattr(hooks, name)(db, row["id"], session, settled=True)
            assert len(attempts) == 2 and status == hooks.ledger.STATUS_OK
            assert (await routes._state(db, row))["settlement_status"] == "settled"
            assert fake.reads[previous_reads:] == [("payment_intent", session["payment_intent"])]

    payment_case("provider", "bank_transfer", monkeypatch, check)

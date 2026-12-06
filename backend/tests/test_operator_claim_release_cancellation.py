"""Cancellation may interrupt an operator retry after its only effect, releasing a paid invoice's claim."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from motor.motor_asyncio import AsyncIOMotorCollection

from core import audit, checkout_settle as settle, invoice_checkout_lookup as lookup, invoice_financial_commands as commands
import test_invoice_checkout_settle as barn


@pytest.mark.parametrize("interruption", [
    "final_invoice_read", "recovery_insert_lost_reply", "normal_insert_lost_reply",
    "release_lost_reply", "before_release",
])
def test_cancelled_barn_recovery_records_only_its_confirmed_claim_release(monkeypatch, interruption):
    async def check(client, db, actors, actor):
        fake = barn._Paid()
        row, _ = await barn._setup(client, actors, actor, monkeypatch, fake, db=db)

        async def release_unavailable(*args, **kwargs):
            raise RuntimeError("synthetic initial claim release unavailable")

        # The first payment really lands. Its failed release leaves the original claim for this retry.
        with monkeypatch.context() as setup:
            session = await barn._bound(client, db, row, fake, setup)
            fake.pay(session)
            setup.setattr(commands, "finish_webhook", release_unavailable)
            first = await barn._settle(db, row)
        assert first.status_code == 500
        paid, receipts = await barn._state(db, row)
        [initial_action] = await barn._settle_rows(db)
        assert paid["status"] == "paid" and paid["stripe_payment_intent_id"] == barn.INTENT
        assert paid["financial_command"]["state"] == "provider_pending"
        assert initial_action["verdict"] == "settled"

        fake.reads.clear()
        release = commands.finish_webhook
        find = AsyncIOMotorCollection.find_one
        insert = lookup.insert_row
        stopped = asyncio.CancelledError("original synthetic cancellation")
        release_attempts = []
        final_reads = []
        insertions = []

        async def finish(*args, **kwargs):
            release_attempts.append(kwargs["state"])
            if interruption == "before_release":
                raise stopped
            assert await release(*args, **kwargs) is True
            if interruption == "release_lost_reply":
                raise stopped
            return True

        async def read_back(collection, *args, **kwargs):
            if release_attempts and collection.name == "invoices":
                final_reads.append(args[0])
                if interruption in {"final_invoice_read", "recovery_insert_lost_reply"}:
                    raise stopped
            return await find(collection, *args, **kwargs)

        async def store_action(database, entry):
            insertions.append(entry["settle_id"])
            result = await insert(database, entry)
            if interruption == "recovery_insert_lost_reply":
                # The compensating insert landed. Its distinct lost reply must not mask the first cancellation.
                raise asyncio.CancelledError("synthetic billing row reply lost")
            if interruption == "normal_insert_lost_reply":
                raise stopped
            return result

        with monkeypatch.context() as patch:
            patch.setattr(audit, "db", db)
            patch.setattr(commands, "finish_webhook", finish)
            patch.setattr(AsyncIOMotorCollection, "find_one", read_back)
            patch.setattr(lookup, "insert_row", store_action)
            with pytest.raises(asyncio.CancelledError) as caught:
                await barn._settle(db, row)
        assert caught.value is stopped
        assert release_attempts == ["settled"]
        confirmed = interruption not in {"release_lost_reply", "before_release"}
        assert final_reads == ([{"id": row["id"]}] if confirmed else [])
        assert fake.reads == [("session", session["id"]), ("payment_intent", barn.INTENT)]

        after, after_receipts = await barn._state(db, row)
        assert after == (paid if interruption == "before_release" else {**paid, "financial_command": None})
        assert len(after_receipts) == len(receipts) == 1
        assert after_receipts[0]["state"] == (receipts[0]["state"] if interruption == "before_release" else "settled")
        [event] = await db.audit_log.find({"action": "admin.billing.invoice.checkout_settle",
                                            "resource_id": row["id"]}).to_list(2)
        assert event["outcome"] == "uncertain"
        meta = event["metadata"]
        actions = await barn._settle_rows(db)
        assert initial_action in actions
        new_rows = [entry for entry in actions if entry["id"] != initial_action["id"]]
        if not confirmed:
            assert not insertions and not new_rows
            assert "claim_released" not in meta and "verdict" not in meta
            return

        assert insertions == [meta["action_id"]]
        assert len(new_rows) == 1
        [entry] = new_rows
        assert entry["verdict"] == "claim_released" and entry["claim_released"] is True
        assert entry["payment_intent_id"] == barn.INTENT and entry["session_id"] == session["id"]
        assert entry["settle_id"] == meta["action_id"]
        assert meta.get("verdict") == "claim_released" and meta.get("claim_released") is True
        assert meta.get("payment_intent_id") == barn.INTENT
        acknowledged = interruption == "final_invoice_read"
        assert meta.get("row_recorded") is acknowledged
        assert "billing_action_id" in meta and meta["billing_action_id"] == (entry["id"] if acknowledged else None)

    asyncio.run(barn.scenario(check, monkeypatch))


@pytest.mark.parametrize("action, written, expected", [
    pytest.param("invoice.checkout_settle", {"wrote": True, "released": True}, "settled", id="payment_and_release"),
    pytest.param("provider_invoice.checkout_settle", {"released": True}, None, id="provider_release_only"),
])
def test_cancellation_row_uses_the_effect_confirmed_for_its_rail(monkeypatch, action, written, expected):
    # Only the barn has a claim-release action. A payment acknowledged by this call takes precedence.
    insert = AsyncMock(side_effect=lambda database, entry: entry)
    monkeypatch.setattr(lookup, "insert_row", insert)
    act = SimpleNamespace(action_id="test_settle", note=Mock())
    cancelled = asyncio.CancelledError("synthetic cancellation")

    async def run():
        async with settle.settlement_row(None, act, written, action=action, invoice={"id": "test_invoice"},
                                         session_id="test_session", payment_intent_id=barn.INTENT,
                                         reason="test reason", user={}, now="2026-01-01"):
            raise cancelled

    with pytest.raises(asyncio.CancelledError) as caught:
        asyncio.run(run())
    assert caught.value is cancelled
    if expected is None:
        assert insert.await_count == 0
        assert act.note.call_count == 0
    else:
        assert insert.await_count == 1
        entry = insert.await_args.args[1]
        assert entry["verdict"] == "settled" and entry["claim_released"] is True
        assert act.note.call_count == 1
        assert act.note.call_args.kwargs == {
            "verdict": "settled", "payment_intent_id": barn.INTENT, "billing_action_id": entry["id"],
            "row_recorded": True, "claim_released": True,
        }

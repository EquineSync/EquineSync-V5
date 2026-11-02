"""FF-34-R006 (founder, 2 Nov 2026): after a failed or returned barn-invoice payment the payer is
reminded on days 1, 4 and 10 while it is still owed; never while a new payment is pending; never
a burst after downtime. Real Mongo, one throwaway database per test.
"""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import motor.motor_asyncio

from core import financial_journal as journal
from core import payment_recovery as R
from tests.test_financial_allocation_and_disclosure import entry, invoice

FAILED = datetime(2026, 11, 1, 15, 30, tzinfo=timezone.utc)
FAILED_AT = FAILED.isoformat()


def _scenario(callback, monkeypatch, *, on=True):
    monkeypatch.setenv("FINANCE_FEATURES", "payment_recovery" if on else "")

    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_recovery_{uuid.uuid4().hex[:8]}"]
        try:
            await db.users.insert_one({"id": "payer", "role": "horse_owner", "minor_status": "adult"})
            await callback(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(run())


def _returned(**extra):
    """An older invoice (no allocation ledger) whose bank transfer came back: held until the barn reconciles."""
    return invoice(**{"settlement_status": "returned", "payment_returned_at": FAILED_AT,
                      "returned_payment_fee_due_cents": 2500, "invoice_number": "INV-7", **extra})


def _payable():
    """A ledger invoice whose recorded payment was returned and nothing else is outstanding: payable again."""
    row = invoice(payment_returned_at=FAILED_AT, invoice_number="INV-8")
    row["financial_ledger"] = journal.initialize(row)
    row["financial_ledger"]["entries"] = [entry("p1", "external_payment", 4000), entry("r1", "payment_returned", 4000, "p1")]
    return row


async def _notices(db):
    return await db.notifications.find({"event_type": "invoice.payment_recovery_reminder"}, {"_id": 0}).sort("created_at", 1).to_list(20)


def test_switched_off_nothing_is_sent(_require_mongo, monkeypatch):
    async def run(db):
        await db.invoices.insert_one(_returned())
        assert (await R.sweep(db, now=FAILED + timedelta(days=4)))["sent"] == 0
        assert await _notices(db) == []
    _scenario(run, monkeypatch, on=False)


def test_reminders_go_out_on_days_one_four_and_ten_and_then_stop(_require_mongo, monkeypatch):
    async def run(db):
        await db.invoices.insert_one(_returned())
        for days, sent in ((0, 0), (1, 1), (1, 0), (3, 0), (4, 1), (9, 0), (10, 1), (11, 0), (30, 0)):
            assert (await R.sweep(db, now=FAILED + timedelta(days=days, hours=1)))["sent"] == sent, days
        notes = await _notices(db)
        assert [n["id"].rsplit("-", 1)[1] for n in notes] == ["1", "4", "10"]
        assert {n["user_id"] for n in notes} == {"payer"} and notes[0]["link"] == "/billing/invoices/invoice"
        # Held for the barn's reconciliation: the payer is not told to pay where they cannot.
        assert notes[0]["summary"] == ("Your payment for barn invoice INV-7 was returned unpaid on 2026-11-01. "
                                       "$100.00 is still owed. A $25.00 returned-payment fee is also due. "
                                       "The barn will confirm how to pay it.")
        assert "fraud" not in " ".join(n["summary"].lower() for n in notes)
        state = (await db.invoices.find_one({"id": "invoice"}))[R.STATE]
        assert (state["failure_at"], state["sent"]) == (FAILED_AT, [1, 4, 10])
    _scenario(run, monkeypatch)


def test_after_downtime_only_the_latest_due_reminder_is_sent(_require_mongo, monkeypatch):
    async def run(db):
        await db.invoices.insert_one(_returned())
        assert (await R.sweep(db, now=FAILED + timedelta(days=6)))["sent"] == 1   # day 4's, not day 1's as well
        assert (await R.sweep(db, now=FAILED + timedelta(days=12)))["sent"] == 1  # day 10's
        assert [n["id"].rsplit("-", 1)[1] for n in await _notices(db)] == ["4", "10"]
    _scenario(run, monkeypatch)


def test_a_payable_invoice_points_to_billing(_require_mongo, monkeypatch):
    async def run(db):
        await db.invoices.insert_one(_payable())
        assert (await R.sweep(db, now=FAILED + timedelta(days=1, hours=1)))["sent"] == 1
        [note] = await _notices(db)
        assert note["summary"].endswith("$100.00 is still owed. You can pay it from Billing.")
    _scenario(run, monkeypatch)


def test_nothing_while_a_new_payment_is_pending_nor_once_nothing_is_owed(_require_mongo, monkeypatch):
    async def run(db):
        await db.invoices.insert_many([
            _returned(id="pending", settlement_status="processing"),               # a new bank transfer in flight
            _returned(id="paid", status="paid"),                                    # no longer open
            _returned(id="teen", owner_id="teen"),                                  # never a minor account,
            _returned(id="child", owner_id="child"),                                # whatever its minor status,
            _returned(id="unsure", owner_id="unsure"),                              # nor one whose age is unknown
        ])
        await db.users.insert_many([{"id": "teen", "role": "rider", "minor_status": "minor_13_to_17"},
                                    {"id": "child", "role": "rider", "minor_status": "under_13"},
                                    {"id": "unsure", "role": "rider", "minor_status": "unknown"}])
        counts = await R.sweep(db, now=FAILED + timedelta(days=1, hours=1))
        assert (counts["sent"], counts["skipped_pending"]) == (0, 1)
        assert await _notices(db) == []
    _scenario(run, monkeypatch)


def test_a_later_failure_starts_its_own_schedule(_require_mongo, monkeypatch):
    async def run(db):
        await db.invoices.insert_one(_returned())
        assert (await R.sweep(db, now=FAILED + timedelta(days=1, hours=1)))["sent"] == 1
        again = FAILED + timedelta(days=2)
        await db.invoices.update_one({"id": "invoice"}, {"$set": {"payment_returned_at": again.isoformat()}})
        assert (await R.sweep(db, now=again + timedelta(hours=2)))["not_due"] == 1
        assert (await R.sweep(db, now=again + timedelta(days=1, hours=1)))["sent"] == 1
        ids = [n["id"] for n in await _notices(db)]
        assert len(ids) == 2 and ids[0] != ids[1] and again.isoformat() in ids[1]
    _scenario(run, monkeypatch)


def test_a_failure_long_past_gets_no_late_reminder_when_the_switch_comes_on(_require_mongo, monkeypatch):
    async def run(db):
        await db.invoices.insert_one(_returned())
        counts = await R.sweep(db, now=FAILED + timedelta(days=60))
        assert (counts["sent"], counts["not_due"]) == (0, 1) and await _notices(db) == []
    _scenario(run, monkeypatch)


def test_the_steps_and_the_due_step_rule():
    assert R.STEPS == (1, 4, 10)
    assert R.due_step(FAILED, FAILED + timedelta(hours=23), []) is None
    assert R.due_step(FAILED, FAILED + timedelta(days=4), [1]) == 4
    assert R.due_step(FAILED, FAILED + timedelta(days=4), [1, 4]) is None
    assert R.due_step(FAILED, FAILED + timedelta(days=12), []) == 10
    assert R.due_step(FAILED, FAILED + timedelta(days=13), []) is None  # past its window
    assert R.due_step(FAILED, FAILED + timedelta(days=7), [1]) is None   # day 4's window closed, day 10's not open


def test_no_reminder_while_the_invoice_is_in_dispute(_require_mongo, monkeypatch):
    async def run(db):
        monkeypatch.setenv("FINANCE_FEATURES", "payment_recovery,invoice_disputes")
        await db.invoices.insert_one(_returned())
        await db.dispute_cases.insert_one({"id": "d1", "source": "barn_invoice", "barn_invoice_id": "invoice",
                                           "barn_invoice_hold": True, "claimed_amount_cents": 1000})
        counts = await R.sweep(db, now=FAILED + timedelta(days=1, hours=1))
        assert (counts["sent"], counts["not_due"]) == (0, 1) and await _notices(db) == []
    _scenario(run, monkeypatch)


def test_two_barns_sharing_an_invoice_id_each_get_their_own_reminder(_require_mongo, monkeypatch):
    async def run(db):
        await db.users.insert_one({"id": "payer2", "role": "horse_owner", "minor_status": "adult"})
        await db.invoices.insert_many([_returned(), _returned(barn_id="barn2", owner_id="payer2")])
        assert (await R.sweep(db, now=FAILED + timedelta(days=1, hours=1)))["sent"] == 2
        notes = await _notices(db)
        assert {n["user_id"] for n in notes} == {"payer", "payer2"} and len({n["id"] for n in notes}) == 2
        for barn in ("barn", "barn2"):
            assert (await db.invoices.find_one({"barn_id": barn}))[R.STATE]["sent"] == [1], barn
    _scenario(run, monkeypatch)


def test_a_replay_after_the_state_was_lost_still_sends_once(_require_mongo, monkeypatch):
    async def run(db):
        await db.invoices.insert_one(_returned())
        now = FAILED + timedelta(days=1, hours=1)
        assert (await R.sweep(db, now=now))["sent"] == 1
        await db.invoices.update_one({"id": "invoice"}, {"$unset": {R.STATE: ""}})  # as if the state write was lost
        await R.sweep(db, now=now)
        assert len(await _notices(db)) == 1
    _scenario(run, monkeypatch)


def test_a_partly_paid_invoice_names_what_is_still_owed(_require_mongo, monkeypatch):
    async def run(db):
        row = invoice(payment_returned_at=FAILED_AT, invoice_number="INV-9")
        row["financial_ledger"] = journal.initialize(row)
        row["financial_ledger"]["entries"] = [entry("p1", "external_payment", 3000), entry("p2", "external_payment", 4000),
                                              entry("r2", "payment_returned", 4000, "p2")]
        await db.invoices.insert_one(row)
        assert (await R.sweep(db, now=FAILED + timedelta(days=1, hours=1)))["sent"] == 1
        [note] = await _notices(db)
        assert "$70.00 is still owed." in note["summary"]
    _scenario(run, monkeypatch)


def test_only_someone_who_may_read_the_bill_now_is_reminded(_require_mongo, monkeypatch):
    async def run(db):
        await db.users.insert_many([{"id": "away", "role": "horse_owner", "minor_status": "adult", "status": "suspended"},
                                    {"id": "former", "role": "horse_owner", "minor_status": "adult"}])
        await db.invoices.insert_many([_returned(id="suspended", owner_id="away"),
                                       _returned(id="reassigned", owner_id="former", payer_assignment_id="assignment-gone")])
        counts = await R.sweep(db, now=FAILED + timedelta(days=1, hours=1))
        assert counts["sent"] == 0 and await _notices(db) == []
    _scenario(run, monkeypatch)


def test_the_date_shown_is_the_barns_local_date(_require_mongo, monkeypatch):
    async def run(db):
        late = datetime(2026, 11, 2, 3, 30, tzinfo=timezone.utc)  # still 1 November in Los Angeles
        await db.barns.insert_one({"id": "barn", "name": "West barn", "timezone": "America/Los_Angeles"})
        await db.invoices.insert_one(_returned(payment_returned_at=late.isoformat()))
        assert (await R.sweep(db, now=late + timedelta(days=1, hours=1)))["sent"] == 1
        [note] = await _notices(db)
        assert "returned unpaid on 2026-11-01." in note["summary"]
    _scenario(run, monkeypatch)


def test_an_adult_linked_to_a_minor_profile_gets_no_reminder(_require_mongo, monkeypatch):
    from unittest.mock import AsyncMock
    monkeypatch.setattr("core.billing_age.age_conflict", AsyncMock(return_value=True))

    async def run(db):
        await db.invoices.insert_one(_returned())
        counts = await R.sweep(db, now=FAILED + timedelta(days=1, hours=1))
        assert counts["sent"] == 0 and await _notices(db) == []
    _scenario(run, monkeypatch)


def test_a_payment_started_or_a_payer_changed_after_the_checks_sends_nothing(_require_mongo, monkeypatch):
    """The checks and the write are not one step: the invoice is re-read just before the notice."""
    real = R._may_be_reminded

    async def run(db):
        await db.users.insert_one({"id": "new-payer", "role": "horse_owner", "minor_status": "adult"})
        await db.invoices.insert_many([_returned(id="paying"), _returned(id="reassigned")])

        async def then_changed(db_, invoice):
            allowed = await real(db_, invoice)
            change = ({"settlement_status": "processing"} if invoice["id"] == "paying" else {"owner_id": "new-payer"})
            await db_.invoices.update_one({"id": invoice["id"]}, {"$set": change})
            return allowed
        monkeypatch.setattr(R, "_may_be_reminded", then_changed)
        counts = await R.sweep(db, now=FAILED + timedelta(days=1, hours=1))
        assert counts["sent"] == 0 and counts["skipped_pending"] == 1 and await _notices(db) == []
    _scenario(run, monkeypatch)

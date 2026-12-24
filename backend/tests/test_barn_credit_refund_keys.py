"""FF-34-R004 PR 3 (item 6 on #1670): the issuer's barn credit read says, for each lot of credit, what a refund of it
can still take (remaining_cents) and whether a stopped return holds it (held).

The lead's answer (8026924272, option a): offer only what the route can do, so the panel shows Refund up to what is
left and Release only on a held lot. One source of truth: both keys come from the functions the routes check
(barn_credit_ledger.refundable_cents and is_held). The issuer's read only; the payer's My Bills answer stays as it is.

Real loopback routes and Mongo, the harness of test_barn_credit.py.
"""
import asyncio

from core import barn_credit_ledger as credit
from tests.test_barn_credit import _apply, _overpay
from tests.test_financial_allocation_and_disclosure import invoice
from tests.test_trainer_billing_authority import scenario

READ = "/api/invoices/invoice/barn-credit"
KEYS = {"remaining_cents", "held"}


async def _lot(c, db, actors, holder):
    """An overpayment of $150 on a $100 invoice: a $50 lot of credit from it, named by its payment."""
    await db.invoices.insert_many([invoice(total=100), invoice(id="second", total=30)])
    holder["actor"] = actors["facility"]
    done = await c.post("/api/invoices/invoice/overpayment", json=_overpay())
    assert done.status_code == 200, done.text
    return done.json()


def _surplus(read):
    return next(e for e in read.json()["entries"] if e["kind"] == "surplus")


def test_a_whole_lot_offers_all_of_it_and_is_not_held(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await _lot(c, db, actors, holder)
        lot = _surplus(await c.get(READ))
        assert (lot["remaining_cents"], lot["held"]) == (5000, False)
    asyncio.run(scenario(run, monkeypatch))


def test_a_partly_spent_lot_offers_what_is_left_and_a_spent_one_nothing(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await _lot(c, db, actors, holder)
        applied = await c.post("/api/invoices/second/apply-barn-credit", json=_apply())   # $30 of the $50
        assert applied.status_code == 200, applied.text
        assert _surplus(await c.get(READ))["remaining_cents"] == 2000
        await db[credit.ENTRIES].update_one({"kind": "surplus"}, {"$set": {"remaining_cents": 0}})
        assert _surplus(await c.get(READ))["remaining_cents"] == 0
    asyncio.run(scenario(run, monkeypatch))


def test_a_held_lot_is_held_and_offers_no_refund_and_a_taken_one_is_not_held(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        done = await _lot(c, db, actors, holder)
        hold = {"payment_entry_id": done["entry_id"], "at": "2026-12-01T00:00:00+00:00",
                "attempt_at": "2026-12-01T00:00:00+00:00"}
        await db[credit.ENTRIES].update_one({"kind": "surplus"}, {"$set": {"claw_back": hold}})
        lot = _surplus(await c.get(READ))
        assert (lot["held"], lot["remaining_cents"]) == (True, 0)   # nothing spends a held lot but its clawback
        await db[credit.ENTRIES].update_one({"kind": "surplus"}, {"$set": {"claw_back.taken_at": "2026-12-02T00:00:00+00:00"}})
        assert _surplus(await c.get(READ))["held"] is False   # taken: there is nothing left to release
    asyncio.run(scenario(run, monkeypatch))


def test_the_keys_come_from_the_functions_the_routes_check(monkeypatch):
    """The read and the routes can only disagree in a race: both ask the same two functions."""
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await _lot(c, db, actors, holder)
        monkeypatch.setattr(credit, "refundable_cents", lambda lot: 1234)
        monkeypatch.setattr(credit, "is_held", lambda lot: True)
        lot = _surplus(await c.get(READ))
        assert (lot["remaining_cents"], lot["held"]) == (1234, True)
    asyncio.run(scenario(run, monkeypatch))


def test_the_payers_own_view_has_neither_key(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await _lot(c, db, actors, holder)
        holder["actor"] = actors["payer"]
        mine = await c.get("/api/billing/my-barn-credit")
        assert mine.status_code == 200, mine.text
        assert mine.json()["entries"] and not any(KEYS & set(entry) for entry in mine.json()["entries"])
    asyncio.run(scenario(run, monkeypatch))


def test_entries_that_are_not_lots_carry_neither_key(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await _lot(c, db, actors, holder)
        assert (await c.post("/api/invoices/second/apply-barn-credit", json=_apply())).status_code == 200
        applied = next(e for e in (await c.get(READ)).json()["entries"] if e["kind"] == "applied")
        assert not KEYS & set(applied)
    asyncio.run(scenario(run, monkeypatch))

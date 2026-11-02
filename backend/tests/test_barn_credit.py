"""FF-34-R004 slice A (founder, 2 Nov 2026): an overpayment stays the payer's credit with that barn, even if
the horse is sold or moved; it pays down that payer's other invoices there. Real loopback routes and Mongo.
"""
import asyncio

import pytest
from fastapi import HTTPException

from core import barn_credit_ledger as credit
from core import financial_journal as journal
from tests.test_financial_allocation_and_disclosure import invoice
from tests.test_trainer_billing_authority import scenario


def _overpay(**changes):
    return {"request_id": "overpay-0001", "amount_received_cents": 15000, "payment_method": "check",
            "received_date": "2026-11-01", "reason": "Check for more than the invoice", "evidence_reference": "check-881",
            "confirmed": True, **changes}


def _apply(**changes):
    return {"request_id": "apply-00001", "amount_cents": 3000, "reason": "Paid from the payer's barn credit",
            "confirmed": True, **changes}


def test_switched_off_nothing_is_offered(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "")
        await db.invoices.insert_one(invoice(total=100))
        holder["actor"] = actors["facility"]
        assert (await c.post("/api/invoices/invoice/overpayment", json=_overpay())).status_code == 404
        assert (await c.get("/api/invoices/invoice/barn-credit")).status_code == 404
    asyncio.run(scenario(run, monkeypatch))


def test_an_overpayment_settles_the_invoice_and_the_rest_is_the_payers_credit(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await db.invoices.insert_one(invoice(total=100))
        holder["actor"] = actors["facility"]
        url = "/api/invoices/invoice/overpayment"
        assert (await c.post(url, json=_overpay(request_id="overpay-short", amount_received_cents=10000))).status_code == 422
        done = await c.post(url, json=_overpay())
        assert done.status_code == 200, done.text
        assert (done.json()["credit"]["kind"], done.json()["credit"]["amount_cents"]) == ("surplus", 5000)
        saved = await db.invoices.find_one({"id": "invoice"}, {"_id": 0})
        assert saved["status"] == "paid" and journal.position(saved)["paid_cents"] == 10000  # only what was owed
        again = await c.post(url, json=_overpay())  # the same request: nothing moves again
        assert again.status_code == 200 and again.json()["credit"]["id"] == done.json()["credit"]["id"]
        shown = (await c.get("/api/invoices/invoice/barn-credit")).json()
        assert (shown["payer_user_id"], shown["balance_cents"]) == ("payer", 5000)
        entry = await db[credit.ENTRIES].find_one({"kind": "surplus"})
        assert (entry["payment_method"], entry["payment_entry_id"]) == ("check", done.json()["entry_id"])
    asyncio.run(scenario(run, monkeypatch))


def test_credit_pays_down_the_payers_other_invoice_and_survives_a_horse_sale(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await db.invoices.insert_many([invoice(total=100, horse_id="horse-1"),
                                       invoice(id="second", total=30, horse_id="horse-1"),
                                       invoice(id="theirs", total=30, owner_id="guardian")])
        holder["actor"] = actors["facility"]
        assert (await c.post("/api/invoices/invoice/overpayment", json=_overpay())).status_code == 200
        # The horse is sold: the credit stays with the person who paid, not the horse's new owner.
        await db.horses.insert_one({"id": "horse-1", "barn_id": "barn", "owner_id": "guardian"})
        applied = await c.post("/api/invoices/second/apply-barn-credit", json=_apply())
        assert applied.status_code == 200, applied.text
        assert (await db.invoices.find_one({"id": "second"}))["status"] == "paid"
        assert (await c.post("/api/invoices/second/apply-barn-credit", json=_apply())).status_code == 200  # replay
        assert (await c.get("/api/invoices/invoice/barn-credit")).json()["balance_cents"] == 2000
        # Another payer's invoice draws on that payer's own credit, which is none.
        assert (await c.post("/api/invoices/theirs/apply-barn-credit", json=_apply(request_id="apply-theirs"))).status_code == 409
        holder["actor"] = actors["payer"]
        mine = (await c.get("/api/billing/my-barn-credit")).json()
        assert mine["balance_cents"] == 2000 and [e["kind"] for e in mine["entries"]] == ["applied", "surplus"]
        holder["actor"] = actors["guardian"]
        assert (await c.get("/api/billing/my-barn-credit")).json()["balance_cents"] == 0
    asyncio.run(scenario(run, monkeypatch))


def test_a_refused_application_gives_the_credit_back_once(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        row = invoice(id="second", total=30)
        await db.invoices.insert_one(dict(row))
        user = actors["facility"]
        await credit._write(db, barn_id="barn", payer_user_id="payer", kind="surplus", delta=5000, source_ref="seed",
                            at="2026-11-01T00:00:00+00:00", actor_id="facility")

        async def refuse(entry):
            raise HTTPException(409, "The invoice changed")

        async def current():
            return await db.invoices.find_one({"id": "second"}, {"_id": 0})
        with pytest.raises(HTTPException):
            await credit.apply_credit(db, user, row, _apply(), remaining_cents=lambda r: 3000, record=refuse, current=current)
        assert (await credit.wallets(db, barn_id="barn", payer_user_id="payer"))[0]["balance_cents"] == 5000
        with pytest.raises(HTTPException) as caught:  # the same request is not applied again after the give-back
            await credit.apply_credit(db, user, row, _apply(), remaining_cents=lambda r: 3000, record=refuse, current=current)
        assert "given back" in caught.value.detail
        with pytest.raises(HTTPException) as caught:  # never below zero
            await credit.apply_credit(db, user, row, _apply(request_id="apply-big", amount_cents=6000),
                                      remaining_cents=lambda r: 9000, record=refuse, current=current)
        assert caught.value.status_code == 409 and "less than" in caught.value.detail
    asyncio.run(scenario(run, monkeypatch))


def test_a_trainers_invoice_is_not_covered(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        row = invoice(total=100, trainer_program_id="prog")
        with pytest.raises(HTTPException) as caught:
            await credit.record_overpayment(db, actors["facility"], row, _overpay(), remaining_cents=lambda r: 10000,
                                            record=None, current=None)
        assert "trainer" in caught.value.detail
    asyncio.run(scenario(run, monkeypatch))

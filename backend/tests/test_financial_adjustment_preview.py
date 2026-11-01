"""FF-34-R001: an adjustment's monetary and nonmonetary effect is shown before it is confirmed.

journal.preview projects the invoice's exact position after one entry under the same allocation
rules the write enforces, and writes nothing. Real loopback routes for authority.
"""
import asyncio
from copy import deepcopy

import pytest
from fastapi import HTTPException

from core import financial_journal as journal
from tests.test_financial_allocation_and_disclosure import entry, invoice, with_entries
from tests.test_trainer_billing_authority import scenario


def test_every_supported_kind_says_what_it_records_and_that_no_money_moves():
    assert set(journal.EFFECTS) == journal.KINDS
    for kind, (effect, money) in journal.EFFECTS.items():
        assert effect and money.startswith("EquineSync moves no money."), kind


def test_a_payment_preview_shows_the_balance_before_and_after_and_the_status_change():
    plan = journal.preview(invoice(total=100), {"kind": "external_payment", "amount_cents": 10000,
                                                "evidence_reference": "check-100"})
    assert (plan["before"]["remaining_service_cents"], plan["after"]["remaining_service_cents"]) == (10000, 0)
    assert (plan["status_before"], plan["status_after"]) == ("open", "paid")
    assert plan["moves_money"] is False and "outside EquineSync" in plan["effect"]
    partial = journal.preview(invoice(total=100), {"kind": "credit", "amount_cents": 2500})
    assert (partial["after"]["remaining_service_cents"], partial["after"]["credited_cents"], partial["status_after"]) == (7500, 2500, "open")
    assert "not cash received" in partial["effect"]


def test_a_refund_preview_reopens_the_balance_against_its_payment():
    row = with_entries(entry("pay-1", "external_payment", 10000))
    row["status"] = "paid"
    plan = journal.preview(row, {"kind": "external_refund", "amount_cents": 4000, "related_entry_id": "pay-1"})
    assert (plan["before"]["refunded_cents"], plan["after"]["refunded_cents"]) == (0, 4000)
    assert (plan["status_before"], plan["status_after"]) == ("paid", "paid")  # a refund leaves the service amount settled
    returned = journal.preview(row, {"kind": "payment_returned", "amount_cents": 10000, "related_entry_id": "pay-1"})
    assert (returned["after"]["remaining_service_cents"], returned["status_after"]) == (10000, "open")


@pytest.mark.parametrize("body, code", [
    ({"kind": "waiver", "amount_cents": 100}, 409),                       # refused until FF-34-R002 (slice B)
    ({"kind": "credit", "amount_cents": 0}, 422),
    ({"kind": "credit", "amount_cents": True}, 422),
    ({"kind": "credit", "amount_cents": 10001}, 409),                     # more than the obligation
    ({"kind": "external_refund", "amount_cents": 100}, 409),              # no payment to refund
    ({"kind": "external_payment", "amount_cents": 100, "evidence_reference": "pay-1"}, 409),  # duplicate evidence
    ({"kind": "returned_fee", "amount_cents": 100}, 422),                 # not the governed fee
    ({"kind": "external_payment", "amount_cents": 100, "evidence_reference": "x-1", "credit_note_id": "cn"}, 422),  # a note is for a credit
])
def test_a_preview_refuses_what_the_write_would_refuse(body, code):
    row = with_entries(entry("pay-1", "external_payment", 1000))
    with pytest.raises(HTTPException) as caught:
        journal.preview(row, body)
    assert caught.value.status_code == code


def test_a_preview_writes_nothing_and_needs_issuer_authority(monkeypatch):
    async def run(c, db, actors, holder):
        row = invoice(total=695)
        await db.invoices.insert_one(deepcopy(row))
        holder["actor"] = actors["facility"]
        url = "/api/invoices/invoice/financial-adjustment-preview"
        r = await c.get(url, params={"kind": "external_payment", "amount_cents": 10000, "evidence_reference": "check-1"})
        assert r.status_code == 200, r.text
        assert r.json()["after"]["remaining_service_cents"] == 59500 and r.headers["cache-control"] == "no-store"
        assert (await c.get(url, params={"kind": "nonsense", "amount_cents": 1})).status_code == 422
        saved = await db.invoices.find_one({"id": "invoice"}, {"_id": 0})
        assert not saved.get("financial_ledger") and not saved.get("financial_command")
        assert await db.invoice_financial_commands.count_documents({}) == 0
        holder["actor"] = actors["payer"]
        assert (await c.get(url, params={"kind": "credit", "amount_cents": 100})).status_code == 403
    asyncio.run(scenario(run, monkeypatch))


def test_a_confirmation_is_bound_to_the_invoice_it_previewed(monkeypatch):
    """The lead, 1 Nov: a changed invoice gets 409, not a different effect. A completed request
    replayed after its own entry changed the invoice is still recognised as completed."""
    from tests.test_financial_allocation_and_disclosure import body

    async def run(c, db, actors, holder):
        await db.invoices.insert_one(invoice(total=695))
        holder["actor"] = actors["facility"]
        params = {"kind": "credit", "amount_cents": 2500}
        token = (await c.get("/api/invoices/invoice/financial-adjustment-preview", params=params)).json()["preview_token"]
        # Another entry lands after the preview: the confirmation of the old preview is refused.
        other = await c.post("/api/invoices/invoice/financial-adjustments", json=body(request_id="other-entry-1", amount_cents=1000))
        assert other.status_code == 200, other.text
        stale = await c.post("/api/invoices/invoice/financial-adjustments",
                             json=body(request_id="credit-entry-1", kind="credit", amount_cents=2500, preview_token=token))
        assert stale.status_code == 409 and "previewed" in stale.json()["detail"]
        # Previewed again on the current invoice, the same confirmation is recorded, once.
        fresh = (await c.get("/api/invoices/invoice/financial-adjustment-preview", params=params)).json()["preview_token"]
        assert fresh != token
        command = body(request_id="credit-entry-1", kind="credit", amount_cents=2500, preview_token=fresh)
        assert (await c.post("/api/invoices/invoice/financial-adjustments", json=command)).status_code == 200
        assert (await c.post("/api/invoices/invoice/financial-adjustments", json=command)).json()["state"] == "completed"
        # A different amount than the one previewed is not the previewed effect.
        changed = await c.post("/api/invoices/invoice/financial-adjustments",
                               json=body(request_id="credit-entry-2", kind="credit", amount_cents=2600,
                                         preview_token=(await c.get("/api/invoices/invoice/financial-adjustment-preview",
                                                                    params=params)).json()["preview_token"]))
        assert changed.status_code == 409
        kinds = [e["kind"] for e in (await db.invoices.find_one({"id": "invoice"}))["financial_ledger"]["entries"]]
        assert kinds == ["external_payment", "credit"]
    asyncio.run(scenario(run, monkeypatch))


def test_a_payment_confirmation_is_bound_to_its_evidence_reference(monkeypatch):
    """For a payment the evidence reference is part of the previewed entry: the same token with
    another reference is a different entry. The raw value is sent to both sides and normalised
    once, on the server."""
    from tests.test_financial_allocation_and_disclosure import body

    async def run(c, db, actors, holder):
        await db.invoices.insert_one(invoice(total=695))
        holder["actor"] = actors["facility"]
        params = {"kind": "external_payment", "amount_cents": 3000, "evidence_reference": "  external-bank-receipt-1 "}
        token = (await c.get("/api/invoices/invoice/financial-adjustment-preview", params=params)).json()["preview_token"]
        other = await c.post("/api/invoices/invoice/financial-adjustments",
                             json=body(evidence_reference="external-bank-receipt-2", preview_token=token))
        assert other.status_code == 409
        same = await c.post("/api/invoices/invoice/financial-adjustments", json=body(preview_token=token))
        assert same.status_code == 200, same.text
    asyncio.run(scenario(run, monkeypatch))

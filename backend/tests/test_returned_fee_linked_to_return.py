"""FU-FIN-03 (lead, 1 Nov 2026): a manual returned-payment fee names the return it was charged for.

Reversing that return then needs the fee reversed first, as a refund or return already pins its
payment (FF-34-R001 slice B). One fee per return. A fee recorded before fees named their return
stays unlinked and is tolerated, so existing invoices keep their position.
"""
import asyncio

import pytest
from fastapi import HTTPException

from core import financial_journal as journal
from core.platform_service_fee import RETURNED_PAYMENT_FEE_CENTS as FEE
from tests.test_financial_adjustment_slice_b import ledger_row, reversal
from tests.test_financial_allocation_and_disclosure import body, entry, invoice
from tests.test_trainer_billing_authority import scenario

RETURNED = [entry("p1", "external_payment", 4000), entry("r1", "payment_returned", 4000, "p1")]


def fee(key, related=None):
    """A fee recorded from now on through the adjustment route: it names its return and carries links_return."""
    return {**entry(key, "returned_fee", FEE, related), "payment_basis": "issuer_reviewed_external_evidence",
            **({"links_return": True} if related else {})}


def test_a_return_its_fee_names_is_reversed_only_after_the_fee():
    charged = RETURNED + [fee("f1", "r1")]
    assert journal.position(ledger_row(*charged))["returned_fee_due_cents"] == FEE
    with pytest.raises(ValueError, match="reverse the fee first"):
        journal.position(ledger_row(*charged, reversal("x1", "r1", 4000)))
    both = journal.position(ledger_row(*charged, reversal("x1", "f1", FEE), reversal("x2", "r1", 4000)))
    assert (both["returned_cents"], both["returned_fee_due_cents"], both["remaining_service_cents"]) == (0, 0, 6000)


def test_one_fee_per_return():
    with pytest.raises(ValueError, match="already has its returned-payment fee"):
        journal.position(ledger_row(*RETURNED, fee("f1", "r1"), fee("f2", "r1")))
    # Once the first fee is reversed, the return may carry one again.
    again = journal.position(ledger_row(*RETURNED, fee("f1", "r1"), reversal("x1", "f1", FEE),
                                        fee("f2", "r1")))
    assert again["returned_fee_due_cents"] == FEE


def test_an_unlinked_or_stray_linked_fee_from_before_is_tolerated():
    legacy = journal.position(ledger_row(*RETURNED, entry("f1", "returned_fee", FEE), reversal("x1", "r1", 4000)))
    assert (legacy["returned_cents"], legacy["returned_fee_due_cents"]) == (0, FEE)  # stays due, as documented
    stray = journal.position(ledger_row(*RETURNED, entry("f1", "returned_fee", FEE, "p1")))  # a stale form value
    assert stray["returned_fee_due_cents"] == FEE
    # Even a stale link to the return itself, from before links_return: never pins it, never counts twice.
    old = [entry("f1", "returned_fee", FEE, "r1"), entry("f2", "returned_fee", FEE, "r1")]
    kept = journal.position(ledger_row(*RETURNED, *old, reversal("x1", "r1", 4000)))
    assert (kept["returned_cents"], kept["returned_fee_due_cents"]) == (0, 2 * FEE)


def test_a_waived_linked_fee_is_reversed_after_its_waiver_then_the_return():
    waived = RETURNED + [fee("f1", "r1"), entry("w1", "waive_returned_fee", FEE)]
    assert journal.position(ledger_row(*waived))["returned_fee_due_cents"] == 0
    with pytest.raises(ValueError, match="reverse the fee first"):
        journal.position(ledger_row(*waived, reversal("x1", "r1", 4000)))
    with pytest.raises(ValueError, match="available fee"):  # the waiver still stands against the fee
        journal.position(ledger_row(*waived, reversal("x1", "f1", FEE)))
    undone = journal.position(ledger_row(*waived, reversal("x1", "w1", FEE), reversal("x2", "f1", FEE),
                                         reversal("x3", "r1", 4000)))
    assert (undone["returned_cents"], undone["returned_fee_due_cents"]) == (0, 0)


def _preview(row, related=None):
    return journal.preview(row, {"kind": "returned_fee", "amount_cents": FEE, "related_entry_id": related})


def test_a_new_fee_must_name_an_open_return_when_there_is_one():
    row = ledger_row(*RETURNED)
    for related, detail in ((None, "Choose the returned payment"), ("p1", "no fee recorded yet"), ("nope", "no fee recorded yet")):
        with pytest.raises(HTTPException) as caught:
            _preview(row, related)
        assert caught.value.status_code == 422 and detail in caught.value.detail
    assert _preview(row, "r1")["after"]["returned_fee_due_cents"] == FEE
    # A return that already has its fee takes no second one, linked or not.
    charged = ledger_row(*RETURNED, fee("f1", "r1"))
    for related in ("r1", None):
        with pytest.raises(HTTPException):
            _preview(charged, related)


def test_no_new_manual_fee_once_manual_fees_equal_returns():
    """Lead, 2 Nov: a legacy unlinked fee leaves its return looking open; the count stops a second charge."""
    manual = {"payment_basis": "issuer_reviewed_external_evidence"}
    legacy = ledger_row(*RETURNED, {**entry("f0", "returned_fee", FEE), **manual})  # charged before fees named their return
    for related in ("r1", None):
        with pytest.raises(HTTPException) as caught:
            _preview(legacy, related)
        assert caught.value.status_code == 422 and "already has its fee" in caught.value.detail
    # No returned payment recorded: a fee is not recorded alone.
    with pytest.raises(HTTPException) as caught:
        _preview(ledger_row(entry("p1", "external_payment", 4000)))
    assert "Record the returned payment first" in caught.value.detail
    # A second return opens room for its own fee; a processor-recorded fee is not counted as manual.
    two = ledger_row(*RETURNED, {**entry("f0", "returned_fee", FEE), **manual}, entry("p2", "external_payment", 2000),
                     entry("r2", "payment_returned", 2000, "p2"))
    assert _preview(two, "r2")["after"]["returned_fee_due_cents"] == 2 * FEE
    processor = {**entry("pf", "returned_fee", FEE), "payment_basis": journal.PROCESSOR_BASIS}
    assert _preview(ledger_row(*RETURNED, processor), "r1")["after"]["returned_fee_due_cents"] == 2 * FEE
    # A historical return with its historical fee (the reconciliation) is counted on the same basis: refused.
    old = {"payment_basis": "issuer_reviewed_historical_evidence"}
    reconciled = ledger_row({**entry("hp", "external_payment", 4000), **old},
                            {**entry("hr", "payment_returned", 4000, "hp"), **old}, {**entry("hf", "returned_fee", FEE), **old})
    for related in ("hr", None):
        with pytest.raises(HTTPException) as caught:
            _preview(reconciled, related)
        assert "already has its fee" in caught.value.detail


def test_the_server_stamps_the_link_when_a_fee_is_recorded_and_a_replay_completes(monkeypatch):
    """Lead review of #916: through the real adjustment route, not a hand-built ledger."""
    from unittest.mock import AsyncMock
    monkeypatch.setattr("core.audit.record", AsyncMock())

    async def run(c, db, actors, holder):
        await db.invoices.insert_one(invoice(total=100))
        holder["actor"] = actors["facility"]
        url = "/api/invoices/invoice/financial-adjustments"

        async def record(**fields):
            response = await c.post(url, json=body(**fields))
            assert response.status_code == 200, response.text
            return response.json()["entry_id"]
        paid = await record(request_id="payment-001", amount_cents=4000)
        returned = await record(request_id="return-0001", kind="payment_returned", amount_cents=4000,
                                related_entry_id=paid, evidence_reference="bank-return-1", reason="Bank returned it")
        fee_request = body(request_id="fee-000001", kind="returned_fee", amount_cents=FEE, related_entry_id=returned,
                           evidence_reference="bank-return-1-fee", reason="Returned-payment fee")
        first = await c.post(url, json=fee_request)
        assert first.status_code == 200, first.text
        stored = next(e for e in (await db.invoices.find_one({"id": "invoice"}))["financial_ledger"]["entries"]
                      if e["id"] == first.json()["entry_id"])
        assert (stored["kind"], stored["related_entry_id"], stored.get("links_return")) == ("returned_fee", returned, True)
        # The same request again completes, and is not refused because its return now has a fee.
        replay = await c.post(url, json=fee_request)
        assert replay.status_code == 200 and replay.json() == first.json()
        # The return cannot be reversed while its fee stands; once the fee is reversed it takes a new one.
        blocked = await c.post(url, json=body(request_id="undo-return1", kind="reversal", amount_cents=4000,
                                              related_entry_id=returned, reason="Recorded in error"))
        assert blocked.status_code == 409 and "reverse the fee first" in blocked.json()["detail"]
        await record(request_id="undo-fee-001", kind="reversal", amount_cents=FEE, related_entry_id=stored["id"],
                     reason="Fee recorded in error")
        again = await record(request_id="fee-000002", kind="returned_fee", amount_cents=FEE, related_entry_id=returned,
                             evidence_reference="bank-return-1-fee-2", reason="Returned-payment fee")
        saved = await db.invoices.find_one({"id": "invoice"}, {"_id": 0})
        assert next(e for e in saved["financial_ledger"]["entries"] if e["id"] == again)["links_return"] is True
        assert journal.position(saved)["returned_fee_due_cents"] == FEE
    asyncio.run(scenario(run, monkeypatch))

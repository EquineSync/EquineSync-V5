"""FF-34-R001 slice B (lead, 1 Nov 2026): discount and reversal are adjustment types; a waiver
and a write-off are refused until FF-34-R002 brings thresholds and a second approver.

Every kind records no external funds. A discount never settles the whole balance and never
exceeds DISCOUNT_MAX_SHARE_BPS of the issued amount in total. A reversal undoes one earlier
recorded entry, for its exact amount, once, and never one another entry relies on.
"""
import asyncio
from copy import deepcopy

import pytest
from fastapi import HTTPException

from core import financial_journal as journal
from tests.test_financial_allocation_and_disclosure import body, entry, invoice, with_entries
from tests.test_trainer_billing_authority import scenario


def ledger_row(*entries, total=100):
    row = with_entries(*entries)
    row["total"] = total
    row["financial_ledger"]["issued_cents"] = total * 100
    return row


def reversal(key, target, amount):
    return {**entry(key, "reversal", amount, target), "evidence_reference": key}


def test_new_kinds_say_no_money_moves_and_waiver_and_write_off_are_not_recordable():
    assert {"discount", "reversal"} <= journal.KINDS and not (journal.AWAITING_SECOND_APPROVER & journal.KINDS)
    for kind in ("discount", "reversal"):
        assert journal.EFFECTS[kind][1].startswith("EquineSync moves no money.")
    for kind in journal.AWAITING_SECOND_APPROVER:
        with pytest.raises(HTTPException) as caught:
            journal.preview(invoice(), {"kind": kind, "amount_cents": 100})
        assert caught.value.status_code == 409 and "second approver" in caught.value.detail


def test_a_discount_reduces_what_is_owed_but_never_all_of_it_or_past_its_share():
    assert journal.position(ledger_row(entry("d1", "discount", 2500)))["remaining_service_cents"] == 7500
    assert journal.position(ledger_row(entry("d1", "discount", 5000)))["discounted_cents"] == 5000  # exactly half: allowed
    for entries in ([entry("d1", "discount", 5001)],                                  # past half of the issued amount
                    [entry("d1", "discount", 3000), entry("d2", "discount", 2500)],    # past half in total
                    [entry("c1", "credit", 6000), entry("d1", "discount", 4000)]):     # settles the whole balance
        with pytest.raises(ValueError, match="write-off"):
            journal.position(ledger_row(*entries))
    # A payment after a discount may settle the rest: the limit is on the discount itself.
    settled = journal.position(ledger_row(entry("d1", "discount", 2500), entry("p1", "external_payment", 7500)))
    assert settled["remaining_service_cents"] == 0


def test_a_reversal_undoes_one_earlier_entry_for_its_exact_amount_once():
    paid = [entry("p1", "external_payment", 4000)]
    undone = journal.position(ledger_row(*paid, reversal("r1", "p1", 4000)))
    assert (undone["paid_cents"], undone["remaining_service_cents"], undone["reversed_count"]) == (0, 10000, 1)
    # The original stays in the history: the entry is kept, only its effect is undone.
    assert [e["kind"] for e in ledger_row(*paid, reversal("r1", "p1", 4000))["financial_ledger"]["entries"]] == ["external_payment", "reversal"]
    for entries in (paid + [reversal("r1", "p1", 3999)],                                  # not its exact amount
                    paid + [reversal("r1", "p1", 4000), reversal("r2", "p1", 4000)],      # twice
                    [reversal("r1", "p1", 4000)] + paid,                                  # not an earlier entry
                    paid + [reversal("r1", "p1", 4000), reversal("r2", "r1", 4000)],      # a reversal of a reversal
                    [{**entry("p1", "processor_payment", 4000), "payment_basis": journal.PROCESSOR_BASIS},
                     reversal("r1", "p1", 4000)]):                                         # real money: through the processor
        with pytest.raises(ValueError, match="reversal must undo"):
            journal.position(ledger_row(*entries))


def test_an_entry_others_rely_on_is_reversed_only_after_them():
    refunded = [entry("p1", "external_payment", 4000), entry("f1", "external_refund", 1000, "p1")]
    with pytest.raises(ValueError, match="reverse that first"):
        journal.position(ledger_row(*refunded, reversal("r1", "p1", 4000)))
    both = journal.position(ledger_row(*refunded, reversal("r1", "f1", 1000), reversal("r2", "p1", 4000)))
    assert (both["paid_cents"], both["refunded_cents"], both["remaining_service_cents"]) == (0, 0, 10000)


def test_previews_show_a_discount_and_a_reversal_before_they_are_confirmed():
    row = ledger_row(entry("p1", "external_payment", 10000))
    row["status"] = "paid"
    undo = journal.preview(row, {"kind": "reversal", "amount_cents": 10000, "related_entry_id": "p1"})
    assert (undo["after"]["remaining_service_cents"], undo["status_before"], undo["status_after"]) == (10000, "paid", "open")
    assert undo["moves_money"] is False and "recorded in error" in undo["effect"]
    discount = journal.preview(invoice(total=100), {"kind": "discount", "amount_cents": 1000})
    assert discount["after"]["remaining_service_cents"] == 9000 and "not cash received" in discount["effect"]
    with pytest.raises(HTTPException) as caught:
        journal.preview(invoice(total=100), {"kind": "discount", "amount_cents": 10000})
    assert caught.value.status_code == 409 and "write-off" in caught.value.detail


def test_routes_record_a_discount_and_an_audited_reversal_and_refuse_a_write_off(monkeypatch):
    from unittest.mock import AsyncMock
    recorded = AsyncMock()

    async def run(c, db, actors, holder):
        monkeypatch.setattr("core.audit.record", recorded)  # the harness replaces audit; observe it instead
        await db.invoices.insert_one(invoice(total=100))
        holder["actor"] = actors["facility"]
        url = "/api/invoices/invoice/financial-adjustments"
        refused = await c.post(url, json=body(request_id="write-off-1", kind="write_off", amount_cents=10000))
        assert refused.status_code == 409 and "second approver" in refused.json()["detail"]
        assert not (await db.invoices.find_one({"id": "invoice"})).get("financial_ledger")
        paid = await c.post(url, json=body(request_id="payment-001", amount_cents=10000))
        assert paid.status_code == 200, paid.text
        assert (await db.invoices.find_one({"id": "invoice"}))["status"] == "paid"
        payment_id = paid.json()["entry_id"]
        undo = await c.post(url, json=body(request_id="reversal-01", kind="reversal", amount_cents=10000,
                                           related_entry_id=payment_id, reason="Recorded against the wrong invoice"))
        assert undo.status_code == 200, undo.text
        saved = await db.invoices.find_one({"id": "invoice"}, {"_id": 0})
        assert saved["status"] == "open" and journal.position(saved)["remaining_service_cents"] == 10000
        [audit] = [call.kwargs for call in recorded.await_args_list if call.kwargs.get("action") == "invoice.reversal"]
        assert audit["metadata"]["reverses_entry_id"] == payment_id
        assert audit["metadata"]["reason"] == "Recorded against the wrong invoice"
        again = await c.post(url, json=body(request_id="reversal-02", kind="reversal", amount_cents=10000,
                                            related_entry_id=payment_id))
        assert again.status_code == 409  # once
        discount = await c.post(url, json=body(request_id="discount-01", kind="discount", amount_cents=2000))
        assert discount.status_code == 200, discount.text
        assert journal.position(await db.invoices.find_one({"id": "invoice"}, {"_id": 0}))["remaining_service_cents"] == 8000
    asyncio.run(scenario(run, monkeypatch))


# ---- Review of #881 ----

def test_a_discount_is_carried_through_the_projection_so_the_balance_still_adds_up():
    """A discount reduces the remaining balance; the projection carries it, so the owner's
    balance identity (issued - credit - discount - payment + return) still holds and the
    invoice stays payable (frontend/src/lib/invoiceFinancialProjection.js)."""
    from core.billing_projection import project_invoice
    row = ledger_row(entry("d1", "discount", 2000), entry("c1", "credit", 1000))
    p = project_invoice(row)
    assert (p["recorded_discount_cents"], p["recorded_credit_cents"], p["remaining_service_amount_cents"]) == (2000, 1000, 7000)
    assert (p["issued_amount_cents"] - p["recorded_credit_cents"] - p["recorded_discount_cents"]
            - p["recorded_payment_cents"] + p["recorded_return_cents"]) == p["remaining_service_amount_cents"]
    assert p["state"] == "payable" and p["collectable"] is True


def test_a_credit_applied_from_a_credit_note_is_not_reversed():
    noted = {**entry("c1", "credit", 1000), "credit_note_id": "note-1"}
    with pytest.raises(ValueError, match="reversal must undo"):
        journal.position(ledger_row(noted, reversal("r1", "c1", 1000)))


def test_only_a_refund_or_return_keeps_its_payment_from_being_reversed():
    pinned_by_mistake = {**entry("c1", "credit", 500), "related_entry_id": "p1"}  # a credit naming a payment
    undone = journal.position(ledger_row(entry("p1", "external_payment", 4000), pinned_by_mistake, reversal("r1", "p1", 4000)))
    assert (undone["paid_cents"], undone["credited_cents"]) == (0, 500)


def test_a_reversed_payments_evidence_can_be_recorded_again_on_every_path():
    row = ledger_row(entry("p1", "external_payment", 4000), reversal("r1", "p1", 4000))
    journal.reject_duplicate_payment_reference(row, "p1")  # the editor preflight agrees with position()
    corrected = journal.position(ledger_row(entry("p1", "external_payment", 4000), reversal("r1", "p1", 4000),
                                            {**entry("p2", "external_payment", 5000), "evidence_reference": "p1"}))
    assert corrected["paid_cents"] == 5000
    with pytest.raises(HTTPException):
        journal.reject_duplicate_payment_reference(ledger_row(entry("p1", "external_payment", 4000)), "p1")


def test_a_reversed_external_refund_no_longer_blocks_a_processor_refund():
    from core import financial_processor_refunds as refunds
    processor = {**entry("pp1", "processor_payment", 10000), "charged_cents": 10700, "payment_basis": journal.PROCESSOR_BASIS,
                 "evidence_reference": "pi_1"}
    mistaken = entry("f1", "external_refund", 1000, "pp1")
    row = ledger_row(processor, mistaken)
    row["status"] = "paid"
    with pytest.raises(HTTPException) as caught:
        refunds.quote(row, "pp1", 1070)
    assert "external refund or return evidence" in caught.value.detail
    row = ledger_row(processor, mistaken, reversal("r1", "f1", 1000))
    row["status"] = "paid"
    assert refunds.quote(row, "pp1", 1070)["service_refund_cents"] == 1000

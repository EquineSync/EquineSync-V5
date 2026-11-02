"""FU-FIN-03 (lead, 1 Nov 2026): a manual returned-payment fee names the return it was charged for.

Reversing that return then needs the fee reversed first, as a refund or return already pins its
payment (FF-34-R001 slice B). One fee per return. A fee recorded before fees named their return
stays unlinked and is tolerated, so existing invoices keep their position.
"""
import pytest
from fastapi import HTTPException

from core import financial_journal as journal
from core.platform_service_fee import RETURNED_PAYMENT_FEE_CENTS as FEE
from tests.test_financial_adjustment_slice_b import ledger_row, reversal
from tests.test_financial_allocation_and_disclosure import entry

RETURNED = [entry("p1", "external_payment", 4000), entry("r1", "payment_returned", 4000, "p1")]


def fee(key, related=None):
    """A fee recorded from now on: it names its return and carries links_return."""
    return {**entry(key, "returned_fee", FEE, related), **({"links_return": True} if related else {})}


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
    # A return that already has its fee takes no second one; with no open return a fee stays unlinked.
    charged = ledger_row(*RETURNED, fee("f1", "r1"))
    with pytest.raises(HTTPException):
        _preview(charged, "r1")
    assert _preview(charged)["after"]["returned_fee_due_cents"] == 2 * FEE
    assert _preview(ledger_row(entry("p1", "external_payment", 4000)))["after"]["returned_fee_due_cents"] == FEE

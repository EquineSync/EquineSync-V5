from core.trainer_billing_authority import pricing_disclosure
"""BIL-R035/039/062/068: same scoped financial truth before any collection."""
from copy import deepcopy
from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.billing_projection import project_invoice, project_rows
from routes.billing_summary import build_router as summary_router, summarize_invoices
from test_barn_invoice_payments import _FakeDB, _billing_client, _owner


def invoice(**changes):
    return {"id": "invoice", "barn_id": "barn-1", "owner_id": "owner-1", "status": "open",
            "total": 100, "due_date": "2026-10-14", **changes}


def test_whole_obligation_has_one_quote_without_mutating_issued_amount():
    row = invoice(total="800.00")
    original = deepcopy(row)
    result = project_invoice(row)
    assert row == original
    assert result["remaining_service_amount_cents"] == 80000
    assert result["quote"]["buyer_price_cents"] == 84000
    assert result["quote"]["ach_price_cents"] == 82320
    assert result["issuer_kind"] == "facility" and result["issuer_id"] == "barn-1"


@pytest.mark.parametrize("change,state", [
    ({"amount_remaining": 70, "amount_paid": 30}, "review_required"),
    ({"credit_applied": 30}, "review_required"),
    ({"allocations": [{"amount": 30}]}, "review_required"),
    ({"settlement_status": "processing"}, "pending_settlement"),
    ({"settlement_status": "awaiting_authorization"}, "pending_settlement"),
    ({"stripe_checkout_session_id": "cs_pending"}, "pending_confirmation"),
    ({"settlement_status": "returned", "returned_payment_fee_due_cents": 2500}, "returned_payment"),
    ({"status": "paid", "payment_pending": True}, "pending_settlement"),
    ({"currency": "EUR"}, "review_required"),
    ({"total": "1.001"}, "review_required"),
    ({"total": True}, "review_required"),
    ({"total": "Infinity"}, "review_required"),
    ({"total": "90071992547409.92"}, "review_required"),
])
def test_unknown_allocation_or_settlement_never_becomes_whole_amount_quote(change, state):
    result = project_invoice(invoice(**change))
    assert result["state"] == state
    assert result["collection_hold"]
    assert not result["collectable"]
    assert result["remaining_service_amount_cents"] is None
    assert result["quote"] is None


def test_refund_is_a_reversal_of_history_not_a_new_obligation():
    result = project_invoice(invoice(status="partially_refunded", refunded_amount=30,
        refunds=[{"id": "re_1", "amount": 30, "currency": "usd", "status": "succeeded"}]))
    assert result["state"] == "history"
    assert result["remaining_service_amount_cents"] == 0
    assert result["confirmed_refund_cents"] == 3000
    assert not result["collectable"] and result["quote"] is None


def test_processor_refund_uses_recorded_charge_ceiling_including_original_fee():
    result = project_invoice(invoice(status="refunded", paid_via="stripe_connect", amount_charged_cents=10500,
        refunded_amount=105, refunds=[{"id": "re_full", "amount": 105, "currency": "usd", "status": "succeeded"}]))
    assert result["state"] == "history" and result["confirmed_refund_cents"] == 10500
    assert result["issued_amount_cents"] == 10000 and result["remaining_service_amount_cents"] == 0


@pytest.mark.parametrize("refunds,recorded", [
    ([{"id": "r", "amount": 30, "currency": "usd", "status": "pending"}], 30),
    ([{"id": "r", "amount": 30, "currency": "usd", "status": "failed"}], 30),
    ([{"id": "r", "amount": 30, "currency": "eur", "status": "succeeded"}], 30),
    ([{"id": "r", "amount": 30, "currency": "usd", "status": "succeeded"}], 60),
    ([{"id": "r", "amount": 30, "currency": "usd", "status": "succeeded"}] * 2, 60),
])
def test_pending_conflicting_duplicate_refunds_cannot_claim_confirmed_success(refunds, recorded):
    result = project_invoice(invoice(status="partially_refunded", refunded_amount=recorded, refunds=refunds))
    assert result["collection_hold"] and result["confirmed_refund_cents"] is None
    assert result["remaining_service_amount_cents"] is None


def test_duplicate_invoice_identity_never_doubles_the_balance():
    rows = [invoice(), invoice()]
    result = summarize_invoices(rows, barn_id="barn-1", as_of=date(2026, 10, 14))
    assert result["status"] == "review_required" and result["groups"] == []
    assert all("Duplicate" in r["reason"] for r in result["reconciliation"])
    assert all(r["financial_projection"]["quote"] is None for r in project_rows(rows))


def test_distinct_issuers_and_currencies_are_never_merged():
    rows = [invoice(), invoice(id="training", created_by_role="trainer", created_by_user_id="trainer-1", issuer_kind="trainer_program", accepted_pricing_disclosure=pricing_disclosure(10000,"USD"), trainer_program_id="trainer-1", financial_ledger={"version":"invoice-allocation-ledger-v1","currency":"USD","issued_cents":10000,"entries":[]})]
    summary = summarize_invoices(rows, barn_id="barn-1", as_of=date(2026, 10, 14))
    assert [g["issuer_kind"] for g in summary["groups"]] == ["facility", "trainer_program"]
    assert [g["amount_due_cents"] for g in summary["groups"]] == [10500, 10700]
    summary = summarize_invoices([*rows, invoice(id="euro", currency="EUR")], barn_id="barn-1", as_of=date(2026, 10, 14))
    assert summary["groups"] == [] and summary["status"] == "review_required"


@pytest.mark.parametrize("change", [
    {"amount_remaining": 70}, {"settlement_status": "processing"},
    {"settlement_status": "returned", "returned_payment_fee_due_cents": 2500},
    {"stripe_checkout_session_id": "cs_unconfirmed"}, {"currency": "EUR"},
    # The service amount is safe, but adding the fee exceeds the exact
    # JavaScript cent range. Every collection surface must hold it.
    {"total": "90071992547409.91"},
])
def test_list_fee_preview_summary_and_checkout_agree_without_provider_call(monkeypatch, change):
    db = _FakeDB()
    row = invoice(**change)
    db.invoices.rows.append(row)
    user = _owner()
    user["id"] = row["owner_id"]
    user["barn_id"] = row["barn_id"]
    def unexpected(*args, **kwargs):
        raise AssertionError("A held invoice must not reach the payment provider")
    monkeypatch.setattr("routes.billing.stripe_client", unexpected)
    client, _ = _billing_client(user, db)
    listing = client.get("/api/billing/my-invoices")
    assert listing.status_code == 200, listing.text
    projection = listing.json()[0]["financial_projection"]
    preview = client.get("/api/invoices/invoice/fee-preview")
    assert preview.status_code == 200, preview.text
    assert preview.json()["financial_projection"] == projection
    assert preview.json()["amount_cents"] is None and preview.json()["buyer_price_cents"] is None
    checkout = client.post("/api/invoices/invoice/checkout")
    assert checkout.status_code == 409, checkout.text
    assert checkout.json()["detail"] == projection["collection_hold"]
    app = FastAPI()
    app.include_router(summary_router(db=db, get_current_user=lambda: user), prefix="/api")
    summary = TestClient(app).get("/api/billing/my-summary").json()
    assert summary["groups"] == []
    assert summary["reconciliation"][0]["reason"] == projection["collection_hold"]


def _leaves(value, key=""):
    """(key, scalar) for every leaf; lets a check skip ids, hashes and
    timestamps, whose random digits can contain any short number."""
    if isinstance(value, dict):
        for k, inner in value.items():
            yield from _leaves(inner, str(k))
    elif isinstance(value, (list, tuple)):
        for inner in value:
            yield from _leaves(inner, key)
    else:
        yield key, value


def _discloses_amount(rows, cents):
    """The amount in cents or in dollars, as a number or in text."""
    dollars = cents / 100
    texts = (str(cents), f"{dollars:.2f}", f"${dollars:,.2f}")
    for key, value in _leaves(rows):
        if isinstance(value, (int, float)) and not isinstance(value, bool) and abs(value) in (cents, dollars):
            return True
        machine = key == "id" or key.endswith(("_id", "_hash", "_version", "_at")) or key in {"version", "hash"}
        if isinstance(value, str) and not machine and any(t in value for t in texts):
            return True
    return False


def test_linked_credit_blocks_all_projections_without_disclosing_other_party(monkeypatch):
    db = _FakeDB()
    db.invoices.rows += [invoice(), invoice(id="credit", owner_id="undisclosed-other", status="credit",
                                          total=-30, credit_for_invoice_id="invoice")]
    user = {**_owner(), "id": "owner-1", "barn_id": "barn-1"}
    client, _ = _billing_client(user, db)
    rows = client.get("/api/billing/my-invoices").json()
    assert len(rows) == 1 and rows[0]["id"] == "invoice"
    assert "credit" in rows[0]["financial_projection"]["collection_hold"]
    assert "undisclosed-other" not in str(rows) and not _discloses_amount(rows, 3000)
    assert client.post("/api/invoices/invoice/checkout").status_code == 409
    # Another tenant's linked ID cannot hold an otherwise eligible bill.
    db.invoices.rows[-1]["barn_id"] = "elsewhere"
    assert client.get("/api/billing/my-invoices").json()[0]["financial_projection"]["collectable"]


def test_denied_payer_receives_no_projection_or_totals():
    db = _FakeDB()
    db.invoices.rows.append(invoice(owner_id="different"))
    user = {**_owner(), "id": "owner-1", "barn_id": "barn-1"}
    client, _ = _billing_client(user, db)
    assert client.get("/api/billing/my-invoices").json() == []
    assert client.get("/api/invoices/invoice/fee-preview").status_code == 404
    assert client.post("/api/invoices/invoice/checkout").status_code == 404


def test_exact_cents_are_not_reparsed_through_float_between_list_quote_and_checkout(monkeypatch):
    from test_barn_invoice_payments import _FakeStripeClient, _onboarded_barn
    db = _FakeDB(); calls = []
    db.invoices.rows.append(invoice(total="12345678901234.57"))
    db.barns.rows.append(_onboarded_barn())
    monkeypatch.setattr("routes.billing.stripe_client", lambda *_: _FakeStripeClient(calls))
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_no_provider")
    client, _ = _billing_client({**_owner(), "id": "owner-1", "barn_id": "barn-1"}, db)
    projected = client.get("/api/billing/my-invoices").json()[0]["financial_projection"]
    preview = client.get("/api/invoices/invoice/fee-preview").json()
    checkout = client.post("/api/invoices/invoice/checkout")
    assert checkout.status_code == 200, checkout.text
    assert preview["amount_cents"] == projected["remaining_service_amount_cents"] == 1234567890123457
    assert checkout.json()["amount_cents"] == preview["buyer_price_cents"] == projected["quote"]["buyer_price_cents"]
    assert calls[0]["params"]["line_items"][0]["price_data"]["unit_amount"] == preview["buyer_price_cents"]


@pytest.mark.parametrize("field", ["proceeds_cents", "platform_service_fee_cents", "buyer_price_cents", "ach_price_cents", "ach_discount_cents"])
def test_every_quote_cent_amount_must_stay_a_safe_integer(monkeypatch, field):
    from core import billing_projection
    quote = project_invoice(invoice())["quote"]
    quote[field] = billing_projection.MAX_CENTS + 1
    monkeypatch.setattr(billing_projection.psf, "pricing", lambda *_: quote)
    result = project_invoice(invoice())
    assert result["state"] == "review_required"
    assert result["collection_hold"]
    assert result["quote"] is None and not result["collectable"]
    assert result["remaining_service_amount_cents"] is None


def test_individually_safe_quotes_cannot_produce_an_unsafe_summary_total():
    rows = [invoice(id="first", total="50000000000000.00"), invoice(id="second", total="50000000000000.00")]
    assert all(project_invoice(row)["collectable"] for row in rows)
    summary = summarize_invoices(rows, barn_id="barn-1", as_of=date(2026, 10, 14))
    assert summary["has_invoices"] and summary["status"] == "review_required"
    assert summary["groups"] == []  # no rounded, zero or partial total
    assert "combined invoice balance" in summary["reconciliation"][0]["reason"]
    # Separate issuers remain separate safe balances, never a grand total.
    rows[1].update(created_by_role="trainer", created_by_user_id="trainer-1", issuer_kind="trainer_program", accepted_pricing_disclosure=pricing_disclosure(5000000000000000,"USD"), trainer_program_id="trainer-1", financial_ledger={"version":"invoice-allocation-ledger-v1","currency":"USD","issued_cents":5000000000000000,"entries":[]})
    separate = summarize_invoices(rows, barn_id="barn-1", as_of=date(2026, 10, 14))
    assert separate["status"] == "ready" and len(separate["groups"]) == 2
    assert [group["amount_due_cents"] for group in separate["groups"]] == [5250000000000000, 5350000000000000]


def test_reviewed_partial_allocation_exposes_distinct_safe_payer_totals():
    row = invoice(total=695, financial_ledger={"version": "invoice-allocation-ledger-v1", "currency": "USD",
        "issued_cents": 69500, "entries": [{"id": "payment-1", "kind": "external_payment", "currency": "USD",
            "amount_cents": 10000, "evidence_reference": "private-source-reference", "reason": "private review note"}]})
    original = deepcopy(row)
    projected = project_invoice(row)
    assert projected["issued_amount_cents"] == 69500
    assert projected["recorded_payment_cents"] == 10000
    assert projected["recorded_credit_cents"] == projected["recorded_return_cents"] == 0
    assert projected["remaining_service_amount_cents"] == 59500
    assert projected["quote"]["buyer_price_cents"] == 62475
    assert projected["quote"]["platform_service_fee_cents"] == 2975
    assert "private-source-reference" not in str(projected) and "private review note" not in str(projected)
    assert row == original


def test_credit_return_and_refund_projection_does_not_infer_paid_from_remaining():
    row = invoice(total=695, financial_ledger={"version": "invoice-allocation-ledger-v1", "currency": "USD",
        "issued_cents": 69500, "entries": [
            {"id": "pay", "kind": "external_payment", "currency": "USD", "amount_cents": 10000, "evidence_reference": "ref"},
            {"id": "credit", "kind": "credit", "currency": "USD", "amount_cents": 2000},
            {"id": "return", "kind": "payment_returned", "currency": "USD", "amount_cents": 4000, "related_entry_id": "pay"},
            {"id": "refund", "kind": "external_refund", "currency": "USD", "amount_cents": 1000, "related_entry_id": "pay"},
            {"id": "fee", "kind": "returned_fee", "currency": "USD", "amount_cents": 2500}]})
    result = project_invoice(row)
    assert result["recorded_payment_cents"] == 10000 and result["recorded_credit_cents"] == 2000
    assert result["recorded_return_cents"] == 4000 and result["recorded_refund_cents"] == 1000
    assert result["remaining_service_amount_cents"] == 61500
    assert result["state"] == "returned_payment" and result["collectable"] is False and result["quote"] is None
    assert project_invoice(invoice(amount_paid=100))["recorded_payment_cents"] is None
